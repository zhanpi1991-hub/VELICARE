"""`db_admin downgrade` and `db_admin prune-verification` (Phase E2.2, decisions U6 and U8).

Temporary synthetic SQLite databases only (copies of a template migrated to head). Synthetic
verification data is produced by the real service with a fake reader and a controlled clock.
No wallet, key, address, transaction or network is involved."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app import db_admin
from app import migrations as m
from app.services.verification import retention as r
from app.services.verification.intents import WALLET_VERIFIED_MODE, IntentRecord, reference_memo
from app.services.verification.reader import FakeReader, ReaderUnavailable
from app.services.verification.service import ServiceConfig, VerificationService
from app.services.verification.store import Attempt
from tests.test_verification_service import Clock, intent, res
from tests.verification_sql import (  # noqa: F401
    VERIFICATION_TABLES,
    SqlBackedIntents,
    counts,
    fresh_key,
    insert_minimal,
    make_sql_store,
    rows,
    sql_db,
    template_db,
)

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
OLD = NOW - timedelta(days=120)
V2 = "0002_verification_state"
V3 = "0003_output_claims"  # head since E2.3.1: downgrades below undo 0003 and 0002
CLAIM_TABLES = ("verification_output_claims", "verification_operator_acceptances")


def url(db: Path) -> str:
    return f"sqlite:///{db.as_posix()}"


def sha(db: Path) -> str:
    return hashlib.sha256(db.read_bytes()).hexdigest()


def backups(db: Path) -> list[Path]:
    folder = db.parent / "backups"
    return sorted(folder.glob("*.db")) if folder.exists() else []


def ts(dt: datetime) -> str:
    return dt.astimezone(UTC).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S.%f")


def raw_attempt(db: Path, attempt_id: str, intent_id: str, *, started: datetime,
                superseded: datetime | None = None) -> None:
    conn = sqlite3.connect(db)
    try:
        conn.execute("INSERT INTO verification_attempts (attempt_id, intent_id, triggered_by, started_at, base_version, "
                     "superseded_at) VALUES (?, ?, 'operator', ?, 0, ?)",
                     (attempt_id, intent_id, ts(started), ts(superseded) if superseded else None))
        conn.commit()
    finally:
        conn.close()


def populate(db: Path) -> dict:
    """Synthetic history 120 days old. Returns the attempt ids that must be selected."""
    clock = Clock(OLD)
    reader = FakeReader()
    store = make_sql_store(db, clock=clock)
    per_intent: dict[str, int] = {}
    current = {"prefix": "x"}

    def new_id():
        n = per_intent.get(current["prefix"], 0)
        per_intent[current["prefix"]] = n + 1
        return f"{current['prefix']}{n}"

    specs = {"A": "SYNTHA000001", "B": "SYNTHB000001", "C": "SYNTHC000001", "D": "SYNTHD000001", "E": "SYNTHE000001"}
    intents = SqlBackedIntents(db, [IntentRecord(k, WALLET_VERIFIED_MODE, v, 1_000_000, OLD + timedelta(minutes=60),
                                                 4_800_000) for k, v in specs.items()])
    svc = VerificationService(reader=reader, intents=intents, store=store, clock=clock,
                              config=ServiceConfig(enabled=True),
                              new_id=new_id)

    def step(iid, *replies):
        out = None
        for reply in replies:
            current["prefix"] = f"{iid}-"
            reader.script[reference_memo(specs[iid])] = [reply]
            out = svc.recheck(iid, "operator")
            clock.advance(seconds=20)
        return out

    def unavailable(req):
        raise ReaderUnavailable()

    step("A", res("unmined", clock), lambda q: res("ok", clock), lambda q: res("ok", clock), lambda q: res("ok", clock))
    step("B", res("unmined", clock), lambda q: res("unmined", clock), lambda q: res("unmined", clock))
    step("C", unavailable, unavailable)
    step("D", res("underpaid", clock), lambda q: res("ok", clock))
    v = svc.record("D").version
    svc.resolve_review("D", accept=False, expected_version=v, idempotency_key=fresh_key())
    # E pays with a different output from A, so it is not "already claimed"
    step("E", res("unmined", clock, output_index=1), lambda q: res("ok", clock, output_index=1),
         lambda q: res("ok", clock, output_index=1))
    clock.advance(minutes=90)
    svc.expire_if_due("C")
    with store.transaction() as st:  # E: an attempt is in flight right now
        rec = st.records["E"]
        st.attempts["E-run"] = Attempt("E-run", "E", "operator", clock(), rec.version)
        rec.in_flight_attempt_id, rec.in_flight_since, rec.last_attempt_id = "E-run", clock(), "E-run"
    store.dispose()
    raw_attempt(db, "A-sup-old", "A", started=OLD, superseded=OLD + timedelta(minutes=1))
    raw_attempt(db, "A-sup-new", "A", started=NOW - timedelta(days=10), superseded=NOW - timedelta(days=10))
    raw_attempt(db, "A-run", "A", started=OLD)  # never finished, never superseded: running
    states = dict(rows(db, "SELECT intent_id, state FROM donation_verifications"))
    assert states == {"A": "confirmed", "B": "pending", "C": "expired", "D": "expired", "E": "confirmed"}
    return {"expected": sorted(["A-2", "C-0", "A-sup-old"])}


@pytest.fixture
def populated(sql_db):
    info = populate(sql_db)
    return sql_db, info["expected"]


# ===================================================================================================
# prune-verification
# ===================================================================================================


def test_dry_run_lists_exactly_the_eligible_attempts_and_changes_nothing(populated):
    db, expected = populated
    before = sha(db)
    sel = r.select_prunable(url(db), now=NOW)
    assert list(sel.attempt_ids) == expected
    assert sel.digest == r.selection_digest(expected) == r.select_prunable(url(db), now=NOW).digest  # deterministic
    assert r.prune_verification(url(db), confirm=False, now=NOW).performed is False
    assert sha(db) == before and backups(db) == []


def test_every_protected_attempt_is_kept(populated):
    db, expected = populated
    attempts = dict(rows(db, "SELECT attempt_id, coalesce(outcome, '-') FROM verification_attempts"))
    kept = set(attempts) - set(expected)
    # changed (applied) attempts, referenced ones, non-final intents, in-flight intent, running and
    # recently superseded attempts all stay
    assert {a for a, o in attempts.items() if o == "applied"} <= kept
    assert {a for a in attempts if a.startswith(("B-", "E-"))} <= kept
    referenced = {x for row in rows(db, "SELECT last_attempt_id, last_result_attempt_id, in_flight_attempt_id "
                                        "FROM donation_verifications") for x in row if x}
    assert referenced <= kept
    assert {"A-run", "A-sup-new", "E-run", "E-2"} <= kept
    assert attempts["E-2"] == "no_change"  # would be eligible, but its intent has an attempt in flight


def test_confirm_deletes_exactly_the_selection_and_preserves_history(populated):
    db, expected = populated
    before_counts = counts(db)
    events = rows(db, "SELECT * FROM verification_events ORDER BY id")
    requests = rows(db, "SELECT * FROM verification_operator_requests")
    records = rows(db, "SELECT * FROM donation_verifications ORDER BY intent_id")
    legacy = rows(db, "SELECT * FROM donation_intents ORDER BY id")
    sel = r.select_prunable(url(db), now=NOW)
    out = r.prune_verification(url(db), confirm=True, digest=sel.digest, now=NOW)
    assert out.performed and out.deleted == len(expected) == 3
    remaining = {a for (a,) in rows(db, "SELECT attempt_id FROM verification_attempts")}
    assert remaining.isdisjoint(expected)
    assert counts(db) == {**before_counts, "verification_attempts": before_counts["verification_attempts"] - 3}
    assert rows(db, "SELECT * FROM verification_events ORDER BY id") == events and len(events) > 0
    assert rows(db, "SELECT * FROM verification_operator_requests") == requests and len(requests) == 1
    assert rows(db, "SELECT * FROM donation_verifications ORDER BY intent_id") == records
    assert rows(db, "SELECT * FROM donation_intents ORDER BY id") == legacy
    assert (out.events_kept, out.operator_requests_kept) == (len(events), 1)


def test_backup_is_verified_and_holds_the_deleted_rows(populated):
    db, expected = populated
    sel = r.select_prunable(url(db), now=NOW)
    out = r.prune_verification(url(db), confirm=True, digest=sel.digest, now=NOW)
    [bk] = backups(db)
    assert bk.name == out.backup.file_name and "pre-prune" in bk.name
    assert hashlib.sha256(bk.read_bytes()).hexdigest() == out.backup.sha256
    assert {a for (a,) in rows(bk, "SELECT attempt_id FROM verification_attempts")} >= set(expected)
    assert rows(bk, "PRAGMA integrity_check") == [("ok",)]


def test_backup_failure_deletes_nothing(populated, monkeypatch):
    db, _ = populated
    before = sha(db)

    def fail(*a, **k):
        raise m.SchemaError("backup_failed", "synthetic backup failure.", "retry")

    monkeypatch.setattr(m, "backup_database", fail)
    sel = r.select_prunable(url(db), now=NOW)
    with pytest.raises(m.SchemaError) as err:
        r.prune_verification(url(db), confirm=True, digest=sel.digest, now=NOW)
    assert err.value.code == "backup_failed" and sha(db) == before


def test_confirm_without_digest_is_refused(populated):
    db, _ = populated
    before = sha(db)
    with pytest.raises(m.SchemaError) as err:
        r.prune_verification(url(db), confirm=True, now=NOW)
    assert err.value.code == "prune_digest_required" and sha(db) == before and backups(db) == []


@pytest.mark.parametrize("digest, code", [
    ("0" * 64, "prune_selection_changed"),
    ("not-a-digest", "prune_digest_invalid"),
    ("A" * 64, "prune_digest_invalid"),
])
def test_incorrect_digest_is_refused(populated, digest, code):
    db, _ = populated
    before = sha(db)
    with pytest.raises(m.SchemaError) as err:
        r.prune_verification(url(db), confirm=True, digest=digest, now=NOW)
    assert err.value.code == code and sha(db) == before and backups(db) == []


@pytest.mark.parametrize("change", ["new_eligible", "now_referenced"])
def test_selection_changed_after_dry_run_is_refused(populated, change):
    db, expected = populated
    digest = r.select_prunable(url(db), now=NOW).digest
    conn = sqlite3.connect(db)
    try:
        if change == "new_eligible":
            conn.execute("UPDATE verification_attempts SET superseded_at = ? WHERE attempt_id = 'A-sup-new'",
                         (ts(OLD),))
        else:
            conn.execute("UPDATE donation_verifications SET last_attempt_id = 'A-2' WHERE intent_id = 'A'")
        conn.commit()
    finally:
        conn.close()
    before = sha(db)
    with pytest.raises(m.SchemaError) as err:
        r.prune_verification(url(db), confirm=True, digest=digest, now=NOW)
    assert err.value.code == "prune_selection_changed" and sha(db) == before and backups(db) == []


def test_selection_changed_during_the_run_aborts_inside_the_transaction(populated, monkeypatch):
    db, expected = populated
    digest = r.select_prunable(url(db), now=NOW).digest
    real_backup = m.backup_database

    def backup_then_concurrent_write(*a, **k):
        record = real_backup(*a, **k)
        conn = sqlite3.connect(db)  # a writer slips in between the check and the deletion
        conn.execute("UPDATE donation_verifications SET last_result_attempt_id = 'C-0' WHERE intent_id = 'C'")
        conn.commit()
        conn.close()
        return record

    monkeypatch.setattr(m, "backup_database", backup_then_concurrent_write)
    attempts_before = counts(db)["verification_attempts"]
    with pytest.raises(m.SchemaError) as err:
        r.prune_verification(url(db), confirm=True, digest=digest, now=NOW)
    assert err.value.code == "prune_selection_changed" and "backup" in err.value.next_action
    assert counts(db)["verification_attempts"] == attempts_before
    assert len(backups(db)) == 1  # kept


def test_failure_after_deleting_rolls_everything_back(populated, monkeypatch):
    db, _ = populated
    before = rows(db, "SELECT attempt_id FROM verification_attempts ORDER BY attempt_id")

    def fail(conn, events, requests):
        assert conn.execute(r.sa.select(r.sa.func.count()).select_from(r.VA)).scalar_one() == len(before) - 3
        raise m.SchemaError("prune_failed", "synthetic failure before commit.", "-")

    monkeypatch.setattr(r, "_verify_preserved", fail)
    sel = r.select_prunable(url(db), now=NOW)
    with pytest.raises(m.SchemaError):
        r.prune_verification(url(db), confirm=True, digest=sel.digest, now=NOW)
    assert rows(db, "SELECT attempt_id FROM verification_attempts ORDER BY attempt_id") == before


def test_deleting_a_protected_row_is_detected_before_commit(populated, monkeypatch):
    db, _ = populated
    before = rows(db, "SELECT attempt_id FROM verification_attempts ORDER BY attempt_id")
    real_delete = r._delete

    def delete_too_much(conn, ids):
        n = real_delete(conn, ids)
        conn.exec_driver_sql("DELETE FROM verification_events WHERE id = (SELECT min(id) FROM verification_events)")
        return n

    monkeypatch.setattr(r, "_delete", delete_too_much)
    sel = r.select_prunable(url(db), now=NOW)
    with pytest.raises(m.SchemaError) as err:
        r.prune_verification(url(db), confirm=True, digest=sel.digest, now=NOW)
    assert err.value.code == "prune_failed"
    assert rows(db, "SELECT attempt_id FROM verification_attempts ORDER BY attempt_id") == before


def test_locked_database_deletes_nothing(populated):
    db, _ = populated
    sel = r.select_prunable(url(db), now=NOW)
    blocker = sqlite3.connect(db, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(m.SchemaError) as err:
            r.prune_verification(url(db), confirm=True, digest=sel.digest, now=NOW, busy_timeout_ms=50)
        assert err.value.code == "database_locked"
    finally:
        blocker.rollback()
        blocker.close()
    assert set(r.select_prunable(url(db), now=NOW).attempt_ids) == set(sel.attempt_ids)


def test_repeated_invocation_is_idempotent(populated):
    db, _ = populated
    sel = r.select_prunable(url(db), now=NOW)
    assert r.prune_verification(url(db), confirm=True, digest=sel.digest, now=NOW).deleted == 3
    after = sha(db)
    assert r.select_prunable(url(db), now=NOW).attempt_ids == ()
    again = r.prune_verification(url(db), confirm=True, digest=sel.digest, now=NOW)  # the old digest
    assert again.performed is False and again.deleted == 0
    assert sha(db) == after and len(backups(db)) == 1  # no second backup, nothing changed


@pytest.mark.parametrize("delta, selected", [
    (timedelta(0), False),  # exactly 90 days: kept
    (timedelta(microseconds=1), True),  # older than 90 days: eligible
    (-timedelta(days=1), False),
    (timedelta(days=1), True),
])
def test_ninety_day_boundary(populated, delta, selected):
    db, _ = populated
    finished = dict(rows(db, "SELECT attempt_id, finished_at FROM verification_attempts"))["A-2"]
    finished_at = datetime.strptime(finished, "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=UTC)
    sel = r.select_prunable(url(db), now=finished_at + timedelta(days=90) + delta)
    assert ("A-2" in sel.attempt_ids) is selected


def test_unreadable_timestamp_fails_closed(populated):
    db, _ = populated
    conn = sqlite3.connect(db)
    conn.execute("UPDATE verification_attempts SET finished_at = 'not a time' WHERE attempt_id = 'A-2'")
    conn.commit()
    conn.close()
    with pytest.raises(m.SchemaError) as err:
        r.select_prunable(url(db), now=NOW)
    assert err.value.code == "prune_unsafe"


def test_prune_refuses_a_database_not_at_head(sql_db):
    m.downgrade_database(url(sql_db), m.BASELINE_REVISION, confirm=True)
    with pytest.raises(m.SchemaError) as err:
        r.select_prunable(url(sql_db), now=NOW)
    assert err.value.code == "database_behind"


def test_prune_cli_dry_run_then_confirm(populated, capsys):
    db, expected = populated
    assert db_admin.main(["prune-verification"], database_url=url(db)) == 0
    out = capsys.readouterr().out
    digest = out.split("selection digest: ")[1].split()[0]
    assert all(f"attempt {a}" in out for a in expected) and "Nothing was changed" in out
    assert "synthetic-intent" not in out and "SYNTH" not in out  # no intent ids or references
    assert db_admin.main(["prune-verification", "--digest", digest], database_url=url(db)) == 2
    assert db_admin.main(["prune-verification", "--confirm"], database_url=url(db)) == 1
    assert "prune_digest_required" in capsys.readouterr().out
    # the CLI uses the real clock for both runs; the synthetic history is far older than 90 days
    assert db_admin.main(["prune-verification", "--confirm", "--digest", digest], database_url=url(db)) == 0
    assert "deleted 3 verification attempt(s)" in capsys.readouterr().out


def test_options_are_command_specific(sql_db, capsys):
    assert db_admin.main(["prune-verification", "--to", m.BASELINE_REVISION], database_url=url(sql_db)) == 2
    assert db_admin.main(["downgrade", "--digest", "0" * 64], database_url=url(sql_db)) == 2
    assert db_admin.main(["downgrade"], database_url=url(sql_db)) == 2


# ===================================================================================================
# downgrade
# ===================================================================================================


def test_downgrade_dry_run_changes_nothing(sql_db, capsys):
    before = sha(sql_db)
    assert db_admin.main(["downgrade", "--to", m.BASELINE_REVISION], database_url=url(sql_db)) == 0
    out = capsys.readouterr().out
    assert f"would undo {V3}, {V2}" in out and all(t in out for t in VERIFICATION_TABLES + CLAIM_TABLES)
    assert sha(sql_db) == before and backups(sql_db) == []


def test_downgrade_confirm_on_empty_tables(sql_db, capsys):
    other_rows = {t: n for t, n in rows_by_table(sql_db).items() if t not in VERIFICATION_TABLES + CLAIM_TABLES}
    assert db_admin.main(["downgrade", "--to", m.BASELINE_REVISION, "--confirm"], database_url=url(sql_db)) == 0
    out = capsys.readouterr().out
    [bk] = backups(sql_db)
    assert f"pre-downgrade-{V3}" in bk.name and bk.name in out
    assert rows(bk, "SELECT version_num FROM alembic_version") == [(V3,)]  # the backup is the pre-downgrade state
    assert rows(sql_db, "SELECT version_num FROM alembic_version") == [(m.BASELINE_REVISION,)]
    assert rows_by_table(sql_db) == other_rows
    with closing(sqlite3.connect(f"file:{sql_db.as_posix()}?mode=ro", uri=True)) as conn:
        assert m.diff_snapshots(m.revision_snapshot(m.BASELINE_REVISION), m.schema_snapshot(conn)) == []
    # startup never upgrades or downgrades by itself
    with pytest.raises(m.SchemaError) as err:
        m.ensure_schema(url(sql_db))
    assert err.value.code == "database_behind"
    # repeating is a no-op
    assert db_admin.main(["downgrade", "--to", m.BASELINE_REVISION, "--confirm"], database_url=url(sql_db)) == 0
    assert "Nothing to do" in capsys.readouterr().out and len(backups(sql_db)) == 1
    # and the upgrade path still works afterwards
    m.upgrade_database(url(sql_db), "head")
    assert m.inspect_state(url(sql_db)).kind == "current"


def rows_by_table(db: Path) -> dict[str, int]:
    with closing(sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)) as conn:
        return m.row_counts(conn)


@pytest.mark.parametrize("fill", ["record", "attempt", "event", "operator_request"])
def test_downgrade_refused_when_any_e22_table_has_rows(sql_db, fill):
    intents = SqlBackedIntents(sql_db, [intent()])
    store = make_sql_store(sql_db, clock=Clock())
    svc = VerificationService(reader=FakeReader(), intents=intents, store=store, clock=Clock(),
                              config=ServiceConfig(enabled=True))
    svc.expire_if_due("synthetic-intent-1")  # one record, nothing else
    store.dispose()
    conn = sqlite3.connect(sql_db)
    try:
        if fill in ("attempt", "event", "operator_request"):
            conn.execute("DELETE FROM verification_events")
        if fill == "attempt":
            conn.execute("INSERT INTO verification_attempts (attempt_id, intent_id, triggered_by, started_at, "
                         "base_version) VALUES ('a1', 'synthetic-intent-1', 'operator', ?, 0)", (ts(NOW),))
        if fill == "event":
            conn.execute("INSERT INTO verification_events (intent_id, at, actor, action, from_state, to_state) "
                         "VALUES ('synthetic-intent-1', ?, 'clock', 'verification.transition', 'awaiting_payment', "
                         "'expired')", (ts(NOW),))
        if fill == "operator_request":
            # Since 0003 an operator request must resolve a record in review at its expected version.
            conn.execute("UPDATE donation_verifications SET state = 'review', version = 0, "
                         "review_reason = 'pending_payment_missing' WHERE intent_id = 'synthetic-intent-1'")
            conn.execute("INSERT INTO verification_operator_requests (key_hash, intent_id, accept, expected_version, "
                         "result_state, result_version, outcome, created_at) VALUES (?, 'synthetic-intent-1', 0, 0, "
                         "'expired', 1, 'operator_resolved', ?)", ("ab" * 32, ts(NOW)))
        conn.commit()
    finally:
        conn.close()
    before = sha(sql_db)
    for confirm in (False, True):
        with pytest.raises(m.SchemaError) as err:
            m.downgrade_database(url(sql_db), m.BASELINE_REVISION, confirm=confirm)
        assert err.value.code == "downgrade_refused_data_present"
    assert sha(sql_db) == before and backups(sql_db) == []


def test_rows_written_after_the_check_still_abort_the_downgrade(sql_db, monkeypatch):
    real_backup = m.backup_database
    SqlBackedIntents(sql_db, [intent()])

    def backup_then_write(*a, **k):
        record = real_backup(*a, **k)
        conn = sqlite3.connect(sql_db)
        insert_minimal(conn, "donation_verifications", {"intent_id": "synthetic-intent-1", "state": "awaiting_payment",
                                                        "created_at": ts(NOW), "updated_at": ts(NOW)})
        conn.commit()
        conn.close()
        return record

    monkeypatch.setattr(m, "backup_database", backup_then_write)
    with pytest.raises(m.SchemaError) as err:
        m.downgrade_database(url(sql_db), m.BASELINE_REVISION, confirm=True)
    assert err.value.code == "downgrade_failed" and "kept" in err.value.next_action
    assert rows(sql_db, "SELECT version_num FROM alembic_version") == [(V3,)]
    assert counts(sql_db)["donation_verifications"] == 1  # the row survived; nothing was dropped
    assert len(backups(sql_db)) == 1


def test_downgrade_backup_failure_changes_nothing(sql_db, monkeypatch):
    before = sha(sql_db)

    def fail(*a, **k):
        raise m.SchemaError("backup_failed", "synthetic backup failure.", "retry")

    monkeypatch.setattr(m, "backup_database", fail)
    with pytest.raises(m.SchemaError) as err:
        m.downgrade_database(url(sql_db), m.BASELINE_REVISION, confirm=True)
    assert err.value.code == "backup_failed" and sha(sql_db) == before


@pytest.mark.parametrize("target, code", [
    ("base", "downgrade_target_invalid"),
    ("9999_nope", "downgrade_target_invalid"),
])
def test_invalid_targets_are_refused(sql_db, target, code):
    before = sha(sql_db)
    with pytest.raises(m.SchemaError) as err:
        m.downgrade_database(url(sql_db), target, confirm=True)
    assert err.value.code == code and sha(sql_db) == before and backups(sql_db) == []


def test_target_that_is_not_an_ancestor_is_refused(sql_db):
    m.downgrade_database(url(sql_db), m.BASELINE_REVISION, confirm=True)
    with pytest.raises(m.SchemaError) as err:
        m.downgrade_database(url(sql_db), V2, confirm=True)
    assert err.value.code == "downgrade_target_invalid"


def test_schema_drift_means_no_safe_rollback(sql_db):
    conn = sqlite3.connect(sql_db)
    conn.execute("CREATE INDEX ix_synthetic_extra ON verification_events(at)")
    conn.commit()
    conn.close()
    before = sha(sql_db)
    with pytest.raises(m.SchemaError) as err:
        m.downgrade_database(url(sql_db), m.BASELINE_REVISION, confirm=True)
    assert err.value.code == "downgrade_unsafe" and sha(sql_db) == before and backups(sql_db) == []


def test_foreign_key_violation_means_no_safe_rollback(sql_db):
    conn = sqlite3.connect(sql_db)
    insert_minimal(conn, "campaigns", {"id": "orphan", "organization_id": "no-such-org"})  # FKs off here
    conn.commit()
    conn.close()
    with pytest.raises(m.SchemaError) as err:
        m.downgrade_database(url(sql_db), m.BASELINE_REVISION, confirm=False)
    assert err.value.code == "downgrade_unsafe"


def test_revision_without_declared_tables_is_refused(sql_db, tmp_path):
    scripts = tmp_path / "scripts"
    shutil.copytree(m.MIGRATIONS_DIR, scripts, ignore=shutil.ignore_patterns("__pycache__"))
    f = scripts / "versions" / "0002_verification_state.py"
    text = f.read_text(encoding="utf-8").replace("DOWNGRADE_TABLES = (", "_UNDECLARED = (", 1)
    f.write_text(text.replace("in DOWNGRADE_TABLES", "in _UNDECLARED"), encoding="utf-8")
    with pytest.raises(m.SchemaError) as err:
        m.downgrade_database(url(sql_db), m.BASELINE_REVISION, confirm=True, script_location=scripts)
    assert err.value.code == "downgrade_unsafe" and backups(sql_db) == []


def test_locked_database_is_not_downgraded(sql_db):
    blocker = sqlite3.connect(sql_db, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(m.SchemaError) as err:
            m.downgrade_database(url(sql_db), m.BASELINE_REVISION, confirm=True, busy_timeout_ms=50)
        assert err.value.code == "database_locked"
    finally:
        blocker.rollback()
        blocker.close()
    assert rows(sql_db, "SELECT version_num FROM alembic_version") == [(V3,)]


def test_startup_never_downgrades_or_prunes(sql_db, monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("must not run at startup")

    monkeypatch.setattr(m.command, "downgrade", forbidden)
    monkeypatch.setattr(r, "prune_verification", forbidden)
    assert m.ensure_schema(url(sql_db)).kind == "current"
    app_dir = Path(__file__).resolve().parent.parent / "app"
    callers = sorted(p.name for p in app_dir.rglob("*.py")
                     if ("downgrade_database(" in p.read_text(encoding="utf-8")
                         or "prune_verification(" in p.read_text(encoding="utf-8")))
    assert callers == ["db_admin.py", "migrations.py", "retention.py"]
