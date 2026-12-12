"""Explicit pruning of old verification attempts (Phase E2.2, decision U6). SQLite only.

Never runs automatically: no scheduler, no startup hook, no background job. The only entry point is
`python -m app.db_admin prune-verification`.

What may be deleted: only rows of `verification_attempts` that are ALL of
* unchanged: outcome is not `applied` and the attempt made no state transition (an attempt that
  changed state is kept for the life of the database);
* finished more than 90 days ago, or, if it never finished, superseded more than 90 days ago (a
  running attempt is never selected);
* for an intent whose verification state is final (`confirmed` or `expired`) and that has no
  attempt in flight;
* not referenced by the intent's record (`last_attempt_id`, `last_result_attempt_id`,
  `in_flight_attempt_id`): those rows are what restart recovery and the record's last result are
  rebuilt from.

Never deleted: `verification_events` (permanent history), `verification_operator_requests`
(operator idempotency records), `donation_verifications`, and every table outside verification.
NOTE: plan section 6 proposed deleting operator requests after 30 days; the Step 5 instruction
("never delete operator idempotency records") overrides that, so they are kept.

Procedure: a dry run prints the exact selection (attempt ids, sorted) and its digest. `--confirm
--digest <digest>` then (1) recomputes the selection and refuses if its digest differs, (2) makes a
verified backup, (3) in ONE `BEGIN IMMEDIATE` transaction recomputes the selection again and aborts
if it differs, deletes exactly those rows, checks that events, operator requests and every record's
references are intact, and commits. Any failure rolls the whole deletion back.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.exc import OperationalError

from ... import migrations as m
from ...db import create_verification_engine
from ...models import DonationVerification, VerificationAttempt, VerificationEvent, VerificationOperatorRequest

POLICY = "veilcare-prune-verification/v1"
RETENTION = timedelta(days=90)
FINAL_STATES = ("confirmed", "expired")
UNCHANGED_OUTCOMES = frozenset({"no_change", "stale_discarded", "reader_error", "result_invalid", "not_attempted"})
_DIGEST = re.compile(r"[0-9a-f]{64}")
_CHUNK = 500

DV = DonationVerification.__table__
VA = VerificationAttempt.__table__
VE = VerificationEvent.__table__
VOR = VerificationOperatorRequest.__table__


@dataclass(frozen=True)
class PruneSelection:
    name: str
    cutoff: datetime
    total_attempts: int
    attempt_ids: tuple[str, ...]
    digest: str


@dataclass(frozen=True)
class PruneResult:
    selection: PruneSelection
    performed: bool
    deleted: int = 0
    backup: m.BackupRecord | None = None
    events_kept: int = 0
    operator_requests_kept: int = 0


def selection_digest(attempt_ids) -> str:
    body = POLICY + "\n" + "".join(f"{i}\n" for i in sorted(attempt_ids))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _when(value, what: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise m.SchemaError("prune_unsafe", f"An attempt has an unreadable {what}; nothing was deleted.",
                            "Investigate the database before pruning.")
    return value


def _select(conn: Connection, cutoff: datetime) -> tuple[int, list[str]]:
    """(number of attempts, ids eligible for deletion), deterministic. Fails closed on odd data."""
    query = (
        sa.select(VA.c.attempt_id, VA.c.outcome, VA.c.transition_from, VA.c.finished_at, VA.c.superseded_at,
                  DV.c.state, DV.c.in_flight_attempt_id, DV.c.last_attempt_id, DV.c.last_result_attempt_id)
        .select_from(VA.join(DV, DV.c.intent_id == VA.c.intent_id))
        .order_by(VA.c.attempt_id)
    )
    try:
        found = conn.execute(query).fetchall()
    except (ValueError, TypeError):
        raise m.SchemaError("prune_unsafe", "A stored timestamp could not be read; nothing was deleted.",
                            "Investigate the database before pruning.") from None
    total = conn.execute(sa.select(sa.func.count()).select_from(VA)).scalar_one()
    if total != len(found):
        raise m.SchemaError("prune_unsafe", "Some attempts have no verification record; nothing was deleted.",
                            "Investigate the database before pruning.")
    ids = []
    for r in found:
        if r.outcome not in UNCHANGED_OUTCOMES and r.outcome is not None:
            continue  # applied (changed state), or an unknown outcome: keep
        if r.transition_from is not None or r.state not in FINAL_STATES or r.in_flight_attempt_id is not None:
            continue
        if r.attempt_id in (r.last_attempt_id, r.last_result_attempt_id):
            continue
        if r.finished_at is not None:
            if r.outcome is None:
                continue
            at = _when(r.finished_at, "finish time")
        elif r.superseded_at is not None and r.outcome is None:
            at = _when(r.superseded_at, "supersede time")
        else:
            continue  # still running
        if at < cutoff:
            ids.append(r.attempt_id)
    return total, ids


def _require_current(database_url: str) -> str:
    state = m.inspect_state(database_url)
    if state.kind != "current":
        raise m.refusal_for(state) or m.SchemaError(
            "nothing_to_prune", f"Database '{state.name}' does not exist or has no tables.", "Nothing to do.")
    return state.name


def _read_only_engine(database_url: str) -> sa.Engine:
    path = m.sqlite_path(database_url)
    return sa.create_engine("sqlite://", creator=lambda: m.read_only_connection(path), poolclass=sa.NullPool)


def select_prunable(database_url: str, *, now: datetime | None = None) -> PruneSelection:
    """Read-only (the database is opened `mode=ro`, `query_only`)."""
    name = _require_current(database_url)
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    cutoff = now - RETENTION
    engine = _read_only_engine(database_url)
    try:
        with engine.connect() as conn:
            total, ids = _select(conn, cutoff)
    finally:
        engine.dispose()
    return PruneSelection(name, cutoff, total, tuple(ids), selection_digest(ids))


def _counts(conn: Connection) -> tuple[int, int]:
    return (conn.execute(sa.select(sa.func.count()).select_from(VE)).scalar_one(),
            conn.execute(sa.select(sa.func.count()).select_from(VOR)).scalar_one())


def _references_intact(conn: Connection) -> bool:
    for column in (DV.c.last_attempt_id, DV.c.last_result_attempt_id, DV.c.in_flight_attempt_id):
        dangling = conn.execute(
            sa.select(sa.func.count()).select_from(DV)
            .where(column.is_not(None), ~sa.exists().where(VA.c.attempt_id == column))
        ).scalar_one()
        if dangling:
            return False
    return not conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall()


def _delete(conn: Connection, ids: tuple[str, ...]) -> int:
    deleted = 0
    for i in range(0, len(ids), _CHUNK):
        chunk = ids[i:i + _CHUNK]
        deleted += conn.execute(
            sa.delete(VA).where(VA.c.attempt_id.in_(chunk),
                                sa.or_(VA.c.outcome.is_(None), VA.c.outcome != "applied"),
                                VA.c.transition_from.is_(None))
        ).rowcount
    return deleted


def prune_verification(database_url: str, *, confirm: bool, digest: str | None = None,
                       now: datetime | None = None, busy_timeout_ms: int = m.BUSY_TIMEOUT_MS) -> PruneResult:
    selection = select_prunable(database_url, now=now)
    if not confirm:
        return PruneResult(selection, False)
    if digest is None:
        raise m.SchemaError("prune_digest_required", "--confirm needs the --digest printed by the dry run. "
                            "Nothing was deleted.", "Run the dry run, check the selection, then pass its digest.")
    if not _DIGEST.fullmatch(digest):
        raise m.SchemaError("prune_digest_invalid", "The digest must be 64 lowercase hex characters. Nothing was deleted.",
                            "Copy the digest exactly as the dry run printed it.")
    if not selection.attempt_ids:
        return PruneResult(selection, False)  # nothing eligible: nothing to delete, no backup needed
    if digest != selection.digest:
        raise m.SchemaError("prune_selection_changed",
                            "The digest does not match the current selection (it is wrong, or the data changed "
                            "since the dry run). Nothing was deleted.", "Run the dry run again and review it.")

    backup = m.backup_database(database_url, label="pre-prune")
    engine = create_verification_engine(database_url, busy_timeout_ms=busy_timeout_ms)
    try:
        with engine.connect() as conn:
            conn.begin()  # BEGIN IMMEDIATE: no other writer until commit or rollback
            try:
                events, requests = _counts(conn)
                _total, again = _select(conn, selection.cutoff)
                if selection_digest(again) != digest:
                    raise m.SchemaError("prune_selection_changed",
                                        "The data changed between the check and the deletion. Nothing was deleted.",
                                        f"Run the dry run again. The backup {backup.file_name} was kept.")
                deleted = _delete(conn, tuple(again))
                if deleted != len(again):
                    raise m.SchemaError("prune_failed", "Not every selected attempt could be deleted. Nothing was deleted.",
                                        f"Investigate. The backup {backup.file_name} was kept.")
                _verify_preserved(conn, events, requests)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
    except OperationalError as exc:
        text = str(exc.orig if exc.orig is not None else exc).lower()
        if "locked" in text or "busy" in text:
            raise m.SchemaError("database_locked", f"Database '{selection.name}' is in use. Nothing was deleted.",
                                "Stop the backend (and any other program using the database), then retry.") from None
        raise m.SchemaError("prune_failed", f"Pruning failed ({type(exc.orig or exc).__name__}); nothing was deleted.",
                            f"The backup {backup.file_name} was kept.") from None
    finally:
        engine.dispose()
    return PruneResult(selection, True, deleted, backup, events, requests)


def _verify_preserved(conn: Connection, events: int, requests: int) -> None:
    """Inside the deleting transaction, before COMMIT."""
    if _counts(conn) != (events, requests) or not _references_intact(conn):
        raise m.SchemaError("prune_failed", "A protected record would have been affected. Nothing was deleted.",
                            "Report the problem; do not retry.")


__all__ = ["PruneResult", "PruneSelection", "prune_verification", "select_prunable", "selection_digest",
           "RETENTION", "POLICY"]
