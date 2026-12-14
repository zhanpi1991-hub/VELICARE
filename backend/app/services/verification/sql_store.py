"""SQL-backed verification store (Phase E2.2). SQLite only.

Persists what `InMemoryVerificationStore` keeps in memory, in the tables created by
`migrations/versions/0002_verification_state.py`:

    VerificationRecord -> donation_verifications
    Attempt            -> verification_attempts
    AuditEntry         -> verification_events      (internal; not the public audit chain)
    idempotency        -> verification_operator_requests (SHA-256 of the key only)

`transaction()` yields a unit of work with the same attribute surface the service already uses
(`records`, `attempts`, `audit.append`, `idempotency`, `claim`, `claimed_by_other`), so the
verification rules in `service.py` / `state.py` run unchanged. Guarantees:

* Every transaction starts with `BEGIN IMMEDIATE` (`db.create_verification_engine`): the write
  lock is held from the first read, so read-check-write is atomic across threads and processes.
* Every UPDATE of a record is a compare-and-set on `row_revision`; a lost race raises
  `StoreConflict` and rolls the whole transaction back.
* A locked or busy database raises `VerificationBusy` (503 through the router's default mapping).
  Nothing is written.
* Every value is validated against the contract and the service's code registries BEFORE any
  SQL is sent; free text cannot reach the database.
* Output claims live only in the database (revision 0003, Phase E2.3.1): a verifier confirmation
  writes its claim to `verification_output_claims` in the same transaction, and `claim` /
  `claimed_by_other` read that table under the write lock, so neither a restart nor a second store
  instance (another worker or process) can forget a claim. There is no in-memory claim registry
  (removed in E2.3.2); the only memory is a per-transaction staging set, discarded with the
  transaction.
* Database constraints and triggers refuse any second claim, provenance mismatch or claim/record
  disagreement. Such a failure rolls the whole transaction back and is raised as a typed
  `VerificationIntegrityViolation` (`integrity.classify`), never as the driver error: no SQL,
  parameters, identities or paths, and no reference to the driver error (`_raise_translated`). It
  is never retried automatically.
* An operator still cannot move an intent from `review` to `confirmed` on this store
  (`OperatorAcceptanceUnavailable`); the acceptance write path is Phase E2.3.3.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import NoReturn

import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DatabaseError as DBAPIDatabaseError
from sqlalchemy.exc import IntegrityError, OperationalError

from ...db import create_verification_engine
from ...models import (
    DonationVerification,
    VerificationAttempt,
    VerificationEvent,
    VerificationOperatorRequest,
    VerificationOutputClaim,
)
from . import state as _state
from .contract import (
    MAX_BLOCK_HEIGHT,
    MAX_OUTPUT_INDEX,
    POOL_IRONWOOD,
    REASON_CODES,
    OutputIdentity,
    Retry,
    VerificationResult,
    VerifierStatus,
)
from .idempotency import idempotency_key_problem
from .integrity import classify, sqlite_code
from .service import (
    SERVICE_CODES,
    Outcome,
    OutputClaimsUnavailable,
    VerificationBusy,
    VerificationError,
    VerificationStateInvalid,
    VerificationStoreUnavailable,
)
from .state import VState
from .store import Attempt, AuditEntry, VerificationRecord

DV = DonationVerification.__table__
VA = VerificationAttempt.__table__
VE = VerificationEvent.__table__
VOR = VerificationOperatorRequest.__table__
VOC = VerificationOutputClaim.__table__


# --- errors ---------------------------------------------------------------------------------------


class StoreConflict(VerificationBusy):
    """A compare-and-set on `row_revision` (or on an unfinished attempt) matched no row."""

    code = "verification_busy"


# The service refuses operator acceptance itself (`OutputClaimsUnavailable`) before touching the
# store. The flush check below is a second, independent line of defence that raises the same error.
OperatorAcceptanceUnavailable = OutputClaimsUnavailable


class InvalidStoreValue(VerificationStateInvalid, ValueError):
    """A value failed validation before being written. Indicates a bug; nothing was written.
    Typed (E2.3.2) as invalid persistence state, so it reaches API callers as the stable
    `verification_state_invalid` code; `constraint` names the check (`pre_write.<what>`, a fixed
    literal), never the value."""

    def __init__(self, what: str):
        super().__init__(f"pre_write.{what}")


log = logging.getLogger("veilcare.verification.store")


# --- validation -----------------------------------------------------------------------------------

_TXID = re.compile(r"[0-9a-f]{64}")
_SCHEMA = re.compile(r"sha256:[0-9a-f]{64}")
_ID = re.compile(r"[A-Za-z0-9_-]{1,36}")
_REVIEW_CODES = frozenset(v for k, v in vars(_state).items() if k.startswith("REVIEW_") and isinstance(v, str))
_REJECTED_CODES = frozenset(c for c, (s, _) in REASON_CODES.items() if s is VerifierStatus.REJECTED)
REVIEW_REASONS = _REVIEW_CODES | _REJECTED_CODES
EVENT_REASONS = REVIEW_REASONS | frozenset(REASON_CODES) | {"intent_expired"}
OUTCOMES = frozenset({"applied", "no_change", "stale_discarded", "reader_error", "result_invalid", "not_attempted"})
TRIGGERS = frozenset({"donor", "operator", "sweep"})
METHODS = frozenset({"wallet_verified", "operator_reviewed"})


def pre_write_label(what: str) -> str:
    """The fixed diagnostic label for a pre-write check: lower case, every run of characters
    outside [a-z0-9] becomes one `_` (so "in-flight pair" -> "in_flight_pair"). `what` is always a
    literal or a field name, never a value (audit L2)."""
    return re.sub(r"[^a-z0-9]+", "_", what.lower()).strip("_")


def _fail(what: str) -> None:
    raise InvalidStoreValue(pre_write_label(what))


def _check_id(value: str | None, what: str, *, required: bool = True) -> None:
    if value is None:
        if required:
            _fail(what)
        return
    if type(value) is not str or not _ID.fullmatch(value):
        _fail(what)


def _check_aware(value: datetime | None, what: str, *, required: bool = False) -> None:
    if value is None:
        if required:
            _fail(what)
        return
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        _fail(what)


def _check_int(value: int | None, lo: int, hi: int, what: str) -> None:
    if value is not None and (type(value) is not int or not lo <= value <= hi):
        _fail(what)


def _check_identity(identity: OutputIdentity | None, what: str) -> None:
    if identity is None:
        return
    if not (isinstance(identity, tuple) and len(identity) == 3):
        _fail(what)
    txid, pool, index = identity
    if type(txid) is not str or not _TXID.fullmatch(txid) or pool != POOL_IRONWOOD:
        _fail(what)
    _check_int(index, 0, MAX_OUTPUT_INDEX, what)


def _check_result(r: VerificationResult) -> None:
    """Second line of defence: the parser already enforced contract v1 shape rules."""
    if not isinstance(r.status, VerifierStatus) or r.reason not in REASON_CODES:
        _fail("verifier result code")
    status, retry = REASON_CODES[r.reason]
    if r.status is not status or r.retry is not retry:
        _fail("verifier result status/retry")
    _check_aware(r.verified_at, "result verified_at", required=True)
    if r.schema_version is not None and not _SCHEMA.fullmatch(r.schema_version):
        _fail("schema fingerprint")
    if r.txid is not None and not _TXID.fullmatch(r.txid):
        _fail("result txid")
    if (r.output_pool is None) != (r.output_index is None) or (r.output_pool is not None and r.txid is None):
        _fail("result output identity")
    if r.output_pool is not None:
        _check_identity((r.txid, r.output_pool, r.output_index), "result output identity")
    _check_int(r.mined_height, 1, MAX_BLOCK_HEIGHT, "mined height")
    _check_int(r.confirmations, 0, MAX_BLOCK_HEIGHT, "confirmations")


def _check_record(rec: VerificationRecord) -> None:
    _check_id(rec.intent_id, "intent id")
    if not isinstance(rec.state, VState):
        _fail("state")
    _check_int(rec.version, 0, 2**62, "version")
    _check_identity(rec.seen_identity, "seen identity")
    _check_identity(rec.claimed_identity, "claimed identity")
    _check_int(rec.seen_mined_height, 1, MAX_BLOCK_HEIGHT, "seen mined height")
    if rec.confirmation_method is not None and rec.confirmation_method not in METHODS:
        _fail("confirmation method")
    if rec.review_reason is not None and rec.review_reason not in REVIEW_REASONS:
        _fail("review reason")
    if rec.state is VState.REVIEW and rec.review_reason is None:
        _fail("review without reason")
    _check_int(rec.consecutive_retryable, 0, 2**31, "retry counter")
    for name in ("last_result_at", "next_check_after", "in_flight_since", "last_attempt_finished_at"):
        _check_aware(getattr(rec, name), name)
    _check_id(rec.in_flight_attempt_id, "in-flight attempt id", required=False)
    _check_id(rec.last_attempt_id, "last attempt id", required=False)
    if (rec.in_flight_attempt_id is None) != (rec.in_flight_since is None):
        _fail("in-flight pair")
    if type(rec.auto_paused) is not bool:
        _fail("auto_paused")
    if rec.last_result is not None:
        _check_result(rec.last_result)


def _check_attempt(a: Attempt) -> None:
    _check_id(a.attempt_id, "attempt id")
    _check_id(a.intent_id, "attempt intent id")
    if a.trigger not in TRIGGERS:
        _fail("attempt trigger")
    _check_aware(a.started_at, "attempt started_at", required=True)
    _check_int(a.base_version, 0, 2**62, "attempt base version")
    _check_aware(a.finished_at, "attempt finished_at")
    if (a.finished_at is None) != (a.outcome is None):
        _fail("attempt finished/outcome pair")
    if a.outcome is not None and a.outcome not in OUTCOMES:
        _fail("attempt outcome")
    if a.result is not None:
        _check_result(a.result)
        if (a.status, a.reason, a.retry, a.output_identity) != (
                a.result.status.value, a.result.reason, a.result.retry, a.result.output_identity):
            _fail("attempt result summary")
    elif a.status is not None:
        _fail("attempt status without result")  # a status needs its verified_at
    elif a.reason is not None:
        if a.reason not in SERVICE_CODES or a.retry is not SERVICE_CODES[a.reason]:
            _fail("attempt service code")
    _check_identity(a.output_identity, "attempt output identity")
    if a.transition is not None:
        src, dst = a.transition
        VState(src), VState(dst)


def _check_event(e: AuditEntry) -> None:
    _check_aware(e.at, "event time", required=True)
    _check_id(e.intent_id, "event intent id")
    if e.actor not in ("verifier", "clock", "operator"):
        _fail("event actor")
    if e.action not in ("verification.transition", "verification.review_resolved"):
        _fail("event action")
    VState(e.from_state), VState(e.to_state)
    if e.reason is not None and e.reason not in EVENT_REASONS:
        _fail("event reason")


def idempotency_key_hash(key: str) -> str:
    """SHA-256 of the operator's idempotency key. Only this is stored (decision U4)."""
    if idempotency_key_problem(key) is not None:
        _fail("idempotency key")  # hashing a weak key would not make it strong
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


# --- row <-> dataclass ----------------------------------------------------------------------------


def _identity(txid, pool, index) -> OutputIdentity | None:
    return None if txid is None else (txid, pool, index)


def _split(identity: OutputIdentity | None) -> tuple:
    return (None, None, None) if identity is None else identity


def _result_from_row(row) -> VerificationResult | None:
    if row is None or row.status is None:
        return None
    return VerificationResult(
        status=VerifierStatus(row.status), reason=row.reason, retry=Retry(row.retry),
        verified_at=row.verified_at, schema_version=row.schema_version, txid=row.txid,
        output_pool=row.output_pool, output_index=row.output_index,
        mined_height=row.mined_height, confirmations=row.confirmations,
    )


def _attempt_from_row(row) -> Attempt:
    result = _result_from_row(row)
    return Attempt(
        attempt_id=row.attempt_id, intent_id=row.intent_id, trigger=row.triggered_by,
        started_at=row.started_at, base_version=row.base_version, finished_at=row.finished_at,
        outcome=row.outcome, status=row.status, reason=row.reason,
        retry=Retry(row.retry) if row.retry is not None else None,
        transition=None if row.transition_from is None else (row.transition_from, row.transition_to),
        output_identity=_identity(row.txid, row.output_pool, row.output_index),
        result=result,
    )


def _attempt_values(a: Attempt) -> dict:
    r = a.result
    txid, pool, index = _split(a.output_identity)
    return dict(
        attempt_id=a.attempt_id, intent_id=a.intent_id, triggered_by=a.trigger,
        started_at=a.started_at, base_version=a.base_version, finished_at=a.finished_at,
        outcome=a.outcome, status=a.status, reason=a.reason,
        retry=a.retry.value if a.retry is not None else None,
        txid=txid, output_pool=pool, output_index=index,
        mined_height=r.mined_height if r else None, confirmations=r.confirmations if r else None,
        schema_version=r.schema_version if r else None, verified_at=r.verified_at if r else None,
        transition_from=a.transition[0] if a.transition else None,
        transition_to=a.transition[1] if a.transition else None,
    )


def _record_values(rec: VerificationRecord) -> dict:
    s_txid, s_pool, s_index = _split(rec.seen_identity)
    c_txid, c_pool, c_index = _split(rec.claimed_identity)
    return dict(
        state=rec.state.value, version=rec.version,
        seen_txid=s_txid, seen_output_pool=s_pool, seen_output_index=s_index,
        seen_mined_height=rec.seen_mined_height,
        claimed_txid=c_txid, claimed_output_pool=c_pool, claimed_output_index=c_index,
        confirmation_method=rec.confirmation_method, review_reason=rec.review_reason,
        last_result_at=rec.last_result_at, consecutive_retryable=rec.consecutive_retryable,
        next_check_after=rec.next_check_after, auto_paused=rec.auto_paused,
        in_flight_attempt_id=rec.in_flight_attempt_id, in_flight_since=rec.in_flight_since,
        last_attempt_id=rec.last_attempt_id, last_attempt_finished_at=rec.last_attempt_finished_at,
    )


def _busy(exc: OperationalError) -> bool:
    text = str(exc.orig if exc.orig is not None else exc).lower()
    return "locked" in text or "busy" in text


def _unavailable(exc: DBAPIDatabaseError) -> VerificationBusy | VerificationStoreUnavailable:
    """Locked or busy: retry later. Anything else (cannot open, not a database, disk I/O): the store
    is unavailable. Neither carries the driver message, which can contain a file path."""
    if isinstance(exc, OperationalError) and _busy(exc):
        return VerificationBusy()
    return VerificationStoreUnavailable()


def _raise_translated(error: VerificationError) -> NoReturn:
    """Raise a typed error that replaces a driver error, keeping no reference to the driver error.

    `raise error from None` is not enough: it only sets `__suppress_context__`, and Python still
    stores the driver error in `__context__`, where error-reporting tools can read its SQL and
    parameters. Raising after the handler is not enough either: when the driver error came from
    the caller's `with` body, the caller is still handling it, so a plain `raise` here records it
    as `__context__` again. So the error is raised once, both links are cleared, and it is
    re-raised with a bare `raise`, which never records a context (Phase E2.3.2, audit L1)."""
    try:
        raise error
    except VerificationError as raised:
        raised.__cause__ = None  # also sets __suppress_context__
        raised.__context__ = None
        raise


def _log_refusal(error, sqlite: str) -> None:
    """Internal diagnostics for a refused write: fixed identifiers only (code, kind, constraint
    label, SQLite result code name). Never the driver message, SQL, parameters or values."""
    log.warning("verification store refused a write: code=%s kind=%s constraint=%s sqlite=%s",
                error.code, error.kind, error.constraint, sqlite)


def _rollback_quietly(conn) -> None:
    try:
        conn.rollback()
    except DBAPIDatabaseError:
        pass  # the connection is unusable; closing it discards the transaction


# --- unit of work ---------------------------------------------------------------------------------


class _Records:
    """`st.records`: loads rows on first access, remembers the loaded copy and row_revision."""

    def __init__(self, conn: Connection):
        self._conn = conn
        self.loaded: dict[str, tuple[VerificationRecord, VerificationRecord, int, str | None]] = {}
        self.new: dict[str, VerificationRecord] = {}

    def _load(self, intent_id: str) -> VerificationRecord | None:
        if intent_id in self.new:
            return self.new[intent_id]
        if intent_id in self.loaded:
            return self.loaded[intent_id][0]
        row = self._conn.execute(sa.select(DV).where(DV.c.intent_id == intent_id)).first()
        if row is None:
            return None
        last_result = None
        if row.last_result_attempt_id is not None:
            last_result = _result_from_row(
                self._conn.execute(sa.select(VA).where(VA.c.attempt_id == row.last_result_attempt_id)).first())
        rec = VerificationRecord(
            intent_id=row.intent_id, state=VState(row.state), version=row.version,
            seen_identity=_identity(row.seen_txid, row.seen_output_pool, row.seen_output_index),
            seen_mined_height=row.seen_mined_height,
            claimed_identity=_identity(row.claimed_txid, row.claimed_output_pool, row.claimed_output_index),
            confirmation_method=row.confirmation_method, review_reason=row.review_reason,
            last_result=last_result, last_result_at=row.last_result_at,
            consecutive_retryable=row.consecutive_retryable, next_check_after=row.next_check_after,
            in_flight_attempt_id=row.in_flight_attempt_id, in_flight_since=row.in_flight_since,
            last_attempt_id=row.last_attempt_id, last_attempt_finished_at=row.last_attempt_finished_at,
            auto_paused=bool(row.auto_paused),
        )
        self.loaded[intent_id] = (rec, replace(rec), row.row_revision, row.last_result_attempt_id)
        return rec

    def get(self, intent_id: str, default=None):
        rec = self._load(intent_id)
        return default if rec is None else rec

    def __getitem__(self, intent_id: str) -> VerificationRecord:
        rec = self._load(intent_id)
        if rec is None:
            raise KeyError(intent_id)
        return rec

    def __contains__(self, intent_id: str) -> bool:
        return self._load(intent_id) is not None

    def __setitem__(self, intent_id: str, rec: VerificationRecord) -> None:
        if self._load(intent_id) is not None:
            _fail("record replacement")  # a verification record is never replaced, only updated
        if rec.intent_id != intent_id:
            _fail("record key")
        self.new[intent_id] = rec

    def setdefault(self, intent_id: str, default: VerificationRecord) -> VerificationRecord:
        rec = self._load(intent_id)
        if rec is None:
            self[intent_id] = default
            return default
        return rec


class _Attempts:
    """`st.attempts`."""

    def __init__(self, conn: Connection):
        self._conn = conn
        self.loaded: dict[str, tuple[Attempt, Attempt]] = {}
        self.new: dict[str, Attempt] = {}

    def _load(self, attempt_id: str) -> Attempt | None:
        if attempt_id in self.new:
            return self.new[attempt_id]
        if attempt_id in self.loaded:
            return self.loaded[attempt_id][0]
        row = self._conn.execute(sa.select(VA).where(VA.c.attempt_id == attempt_id)).first()
        if row is None:
            return None
        a = _attempt_from_row(row)
        self.loaded[attempt_id] = (a, replace(a))
        return a

    def get(self, attempt_id: str, default=None):
        a = self._load(attempt_id)
        return default if a is None else a

    def __getitem__(self, attempt_id: str) -> Attempt:
        a = self._load(attempt_id)
        if a is None:
            raise KeyError(attempt_id)
        return a

    def __setitem__(self, attempt_id: str, a: Attempt) -> None:
        if self._load(attempt_id) is not None or a.attempt_id != attempt_id:
            _fail("attempt id reuse")  # attempt ids are unique and never reused
        self.new[attempt_id] = a


class _Events:
    """`st.audit`: append-only within a transaction."""

    def __init__(self):
        self.new: list[AuditEntry] = []

    def append(self, entry: AuditEntry) -> None:
        self.new.append(entry)


class _Idempotency:
    """`st.idempotency`: keyed by the raw key in memory; only its SHA-256 reaches the database."""

    def __init__(self, conn: Connection):
        self._conn = conn
        self.new: dict[str, tuple[tuple, Outcome]] = {}

    def get(self, key: str, default=None):
        h = idempotency_key_hash(key)
        if h in self.new:
            return self.new[h]
        row = self._conn.execute(sa.select(VOR).where(VOR.c.key_hash == h)).first()
        if row is None:
            return default
        params = (row.intent_id, bool(row.accept), row.expected_version)
        out = Outcome(row.intent_id, VState(row.result_state), row.result_version, row.outcome, row.reason)
        return params, out

    def __setitem__(self, key: str, value: tuple[tuple, Outcome]) -> None:
        h = idempotency_key_hash(key)
        if h in self.new or self.get(key) is not None:
            _fail("idempotency key reuse")  # an idempotency key is recorded once
        self.new[h] = value


class SqlUnitOfWork:
    def __init__(self, store: SqlVerificationStore, conn: Connection):
        self._store, self._conn = store, conn
        # Claims made in THIS transaction, not yet written (flush writes them from the record
        # changes). Discarded with the unit of work; never shared between transactions.
        self._staged: dict[OutputIdentity, str] = {}
        self.records = _Records(conn)
        self.attempts = _Attempts(conn)
        self.audit = _Events()
        self.idempotency = _Idempotency(conn)

    # -- claims --------------------------------------------------------------------------------
    # The database table `verification_output_claims` is the only authority. It is read here,
    # under the BEGIN IMMEDIATE lock, so no other transaction can claim in between. The claim row
    # itself is written by `flush`, in the order the database triggers require; its primary key
    # and triggers refuse a second claim even if this check were bypassed.

    def _holder(self, identity: OutputIdentity | None) -> str | None:
        if identity is None:
            return None
        txid, pool, index = identity
        return self._conn.execute(sa.select(VOC.c.intent_id).where(
            VOC.c.txid == txid, VOC.c.output_pool == pool, VOC.c.output_index == index)).scalar()

    def _current_holder(self, identity: OutputIdentity | None) -> str | None:
        if identity is None:
            return None
        return self._staged.get(identity) or self._holder(identity)

    def claim(self, identity: OutputIdentity, intent_id: str) -> bool:
        holder = self._current_holder(identity)
        if holder is not None and holder != intent_id:
            return False
        self._staged[identity] = intent_id
        return True

    def claimed_by_other(self, identity: OutputIdentity | None, intent_id: str) -> bool:
        holder = self._current_holder(identity)
        return holder is not None and holder != intent_id

    # -- flush ---------------------------------------------------------------------------------

    def flush(self) -> None:
        """Validate everything first, then write in the order the foreign keys and the 0003
        triggers need: record inserts, attempt finishes, operator requests, claims, record updates,
        new attempts, events. Any failure raises and the caller rolls the whole transaction back."""
        now = self._store.clock()
        changed_records = [(rec, rev, last_id) for rec, snap, rev, last_id in self.records.loaded.values()
                           if rec != snap]
        changed_attempts = [a for a, snap in self.attempts.loaded.values() if a != snap]

        # Operator acceptance is impossible without persistent, atomic claims (clarification 1).
        for rec, snap, _rev, _last in self.records.loaded.values():
            if snap.state is VState.REVIEW and rec.state is VState.CONFIRMED:
                raise OperatorAcceptanceUnavailable()

        for rec in self.records.new.values():
            _check_record(rec)
            if rec.state is VState.CONFIRMED and rec.confirmation_method == "operator_reviewed":
                raise OperatorAcceptanceUnavailable()
        for rec, _rev, _last in changed_records:
            _check_record(rec)
        for a in [*self.attempts.new.values(), *changed_attempts]:
            _check_attempt(a)
        for e in self.audit.new:
            _check_event(e)
        for h, (params, out) in self.idempotency.new.items():
            intent_id, accept, expected_version = params
            _check_id(intent_id, "idempotency intent id")
            if type(accept) is not bool or type(expected_version) is not int:
                _fail("idempotency parameters")
            if out.outcome != "operator_resolved" or out.state not in (VState.CONFIRMED, VState.EXPIRED):
                _fail("idempotency outcome")
            if out.reason is not None and out.reason not in REVIEW_REASONS:
                _fail("idempotency reason")

        new_claims = []
        for rec in self.records.new.values():
            if rec.claimed_identity is not None:
                _fail("claim on a new record")  # a record is created before it can be confirmed
        for rec, _rev, _last in changed_records:
            snap = self.records.loaded[rec.intent_id][1]
            if snap.claimed_identity is not None:
                if rec.claimed_identity != snap.claimed_identity:
                    _fail("change of a claimed output")  # claims are permanent and never transferred
            elif rec.claimed_identity is not None:
                if rec.state is not VState.CONFIRMED or rec.confirmation_method != "wallet_verified":
                    _fail("claim without a verifier confirmation")
                new_claims.append(rec)

        c = self._conn
        for rec in self.records.new.values():
            c.execute(sa.insert(DV).values(intent_id=rec.intent_id, row_revision=0, created_at=now,
                                           updated_at=now, last_result_attempt_id=self._result_attempt(rec, None, None),
                                           **_record_values(rec)))
        # Attempts: finish/update loaded ones first: a verifier claim cites its finished attempt.
        for a in changed_attempts:
            n = c.execute(sa.update(VA).where(VA.c.attempt_id == a.attempt_id, VA.c.finished_at.is_(None))
                          .values(**_attempt_values(a))).rowcount
            if n != 1:
                raise StoreConflict()
        # Operator requests before the record they resolve changes (the trigger checks the
        # reviewed version), and before any claim that cites them.
        for h, ((intent_id, accept, expected_version), out) in self.idempotency.new.items():
            c.execute(sa.insert(VOR).values(key_hash=h, intent_id=intent_id, accept=accept,
                                            expected_version=expected_version, result_state=out.state.value,
                                            result_version=out.version, outcome=out.outcome, reason=out.reason,
                                            created_at=now))
        for rec in new_claims:
            txid, pool, index = rec.claimed_identity
            c.execute(sa.insert(VOC).values(txid=txid, output_pool=pool, output_index=index, intent_id=rec.intent_id,
                                            claimed_by="verifier", attempt_id=rec.last_attempt_id,
                                            operator_request=None, claimed_at=now))
        for rec, rev, last_id in changed_records:
            snap = self.records.loaded[rec.intent_id][1]
            values = _record_values(rec)
            values["last_result_attempt_id"] = self._result_attempt(rec, snap, last_id)
            n = c.execute(sa.update(DV).where(DV.c.intent_id == rec.intent_id, DV.c.row_revision == rev)
                          .values(row_revision=rev + 1, updated_at=now, **values)).rowcount
            if n != 1:
                raise StoreConflict()
        # New attempts after the loaded ones were finished (one running attempt per intent is a
        # unique index).
        for a in self.attempts.new.values():
            # An attempt still running here had its lease expire (the service only starts a new
            # attempt then): mark it superseded so its late reply is still recorded as stale.
            c.execute(sa.update(VA).where(VA.c.intent_id == a.intent_id, VA.c.finished_at.is_(None),
                                          VA.c.superseded_at.is_(None), VA.c.attempt_id != a.attempt_id)
                      .values(superseded_at=a.started_at))
            c.execute(sa.insert(VA).values(**_attempt_values(a)))
        for e in self.audit.new:
            c.execute(sa.insert(VE).values(intent_id=e.intent_id, at=e.at, actor=e.actor, action=e.action,
                                           from_state=e.from_state, to_state=e.to_state, reason=e.reason))

    @staticmethod
    def _result_attempt(rec: VerificationRecord, snap: VerificationRecord | None, last_id: str | None) -> str | None:
        """The attempt whose result is `rec.last_result`. The service sets `last_result` and
        `last_attempt_id` together when it applies a result."""
        if rec.last_result is None:
            return None
        if snap is not None and rec.last_result == snap.last_result:
            return last_id
        return rec.last_attempt_id


# --- store ----------------------------------------------------------------------------------------


def _translate(conn: Connection, error: DBAPIDatabaseError) -> VerificationError:
    """Roll back, then the typed error for a driver error: an integrity refusal is classified and
    logged (fixed identifiers only); locks and other driver errors become busy / unavailable."""
    _rollback_quietly(conn)
    if isinstance(error, IntegrityError):
        # A constraint, foreign key or trigger refused the write. Never retried automatically.
        translated = classify(error)
        _log_refusal(translated, sqlite_code(error))
        return translated
    return _unavailable(error)


class _Transaction:
    """One store transaction: `BEGIN IMMEDIATE` on enter; flush and `COMMIT` on a clean exit;
    a full rollback otherwise. Driver errors become typed errors; every other exception (including
    the store's own `InvalidStoreValue` and `StoreConflict`) propagates unchanged.

    A class, not `@contextmanager` (E2.3.2, finding RL1). With a generator-based context manager, a
    driver error raised in the caller's `with` body is passed to contextlib's `__exit__`, whose frame
    keeps it as its `value` local. That frame is part of the translated error's traceback, so the
    raw error (SQL, bound parameters) stayed reachable for as long as the typed error lived. Here
    `__exit__` translates, drops its own references to the driver error (`exc`, `tb`) and only then
    raises, through `_raise_translated` (no `__cause__`/`__context__`). Nothing then refers to the
    driver error, so it is freed while the typed error lives on.

    Debugging consequence: the typed error's traceback ends in this store. The driver's message and
    its internal frames (SQLAlchemy / sqlite3) are not kept; the log line keeps the code, kind, fixed
    constraint label and SQLite result-code name."""

    __slots__ = ("_store", "_conn", "_uow")

    def __init__(self, store: SqlVerificationStore):
        self._store, self._conn, self._uow = store, None, None

    def __enter__(self) -> SqlUnitOfWork:
        translated: VerificationError | None = None
        try:
            conn = self._store._engine.connect()
        except DBAPIDatabaseError as error:
            translated = _unavailable(error)
        if translated is not None:
            _raise_translated(translated)
        try:
            conn.begin()  # BEGIN IMMEDIATE (engine begin event)
        except DBAPIDatabaseError as error:
            translated = _unavailable(error)
        except BaseException:
            conn.close()
            raise
        if translated is not None:
            conn.close()
            _raise_translated(translated)
        self._conn, self._uow = conn, SqlUnitOfWork(self._store, conn)
        return self._uow

    def __exit__(self, exc_type, exc, tb) -> bool:
        conn, uow = self._conn, self._uow
        self._conn = self._uow = None
        translated: VerificationError | None = None
        try:
            if exc is None:
                try:
                    uow.flush()
                    conn.commit()
                except DBAPIDatabaseError as error:
                    translated = _translate(conn, error)
                except InvalidStoreValue as error:
                    conn.rollback()
                    _log_refusal(error, "pre_write_validation")
                    raise
                except BaseException:
                    conn.rollback()
                    raise
            elif isinstance(exc, DBAPIDatabaseError):
                translated = _translate(conn, exc)
            else:
                conn.rollback()
                if isinstance(exc, InvalidStoreValue):
                    _log_refusal(exc, "pre_write_validation")
                return False  # the caller's own exception propagates unchanged
        finally:
            conn.close()
        if translated is not None:
            exc = tb = None  # this frame stays in the typed error's traceback: drop the driver error
            _raise_translated(translated)
        return False


class SqlVerificationStore:
    """Persistent verification state, including output claims (stored in the same database and
    written in the same transaction as the state change). Operator acceptance is still refused
    until Phase E2.3.3. Nothing under `app/` constructs this store;
    `app.state.verification_service` stays None in production."""

    def __init__(self, database_url: str, *, busy_timeout_ms: int = 5000,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self.clock = clock
        self._engine = create_verification_engine(database_url, busy_timeout_ms=busy_timeout_ms)

    # State and claims survive restarts and are shared by every store instance on the file.
    persistent = True

    # Operator acceptance (review -> confirmed) needs its write path: Phase E2.3.3.
    supports_operator_acceptance = False

    def dispose(self) -> None:
        self._engine.dispose()

    def transaction(self) -> _Transaction:
        """`with store.transaction() as st:` runs one `BEGIN IMMEDIATE` transaction (see
        `_Transaction`)."""
        return _Transaction(self)

    # -- read-only inspection (tests and operations) ------------------------------------------

    def _read(self, statement):
        with self._engine.connect() as conn:
            return conn.execute(statement).fetchall()

    @property
    def records(self) -> dict[str, VerificationRecord]:
        out = {}
        with self.transaction() as st:
            for (intent_id,) in st._conn.execute(sa.select(DV.c.intent_id)).fetchall():
                out[intent_id] = replace(st.records[intent_id])
        return out

    @property
    def attempts(self) -> dict[str, Attempt]:
        return {r.attempt_id: _attempt_from_row(r) for r in self._read(sa.select(VA).order_by(VA.c.started_at))}

    @property
    def audit(self) -> list[AuditEntry]:
        return [AuditEntry(r.at, r.actor, r.action, r.intent_id, r.from_state, r.to_state, r.reason)
                for r in self._read(sa.select(VE).order_by(VE.c.id))]

    @property
    def claims(self) -> dict[OutputIdentity, str]:
        """Every persisted claim, read from the database: {(txid, pool, index): intent_id}."""
        return {(r.txid, r.output_pool, r.output_index): r.intent_id
                for r in self._read(sa.select(VOC.c.txid, VOC.c.output_pool, VOC.c.output_index, VOC.c.intent_id))}
