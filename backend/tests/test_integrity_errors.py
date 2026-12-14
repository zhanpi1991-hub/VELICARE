"""Phase E2.3.2: typed integrity errors and the removal of the volatile claim registry.

Every database is a temporary synthetic SQLite file migrated to head; intents, txids and keys are
synthetic. No wallet, key, address, real transaction, network or the demo database is involved.

Integrity failures here are REAL SQLite refusals (constraints, foreign keys, triggers), produced by
running the offending statements on such a database, not fabricated exception objects.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import traceback
from contextlib import closing
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

import app.services.verification.sql_store as sql_store_mod
from app.main import create_app
from app.services.verification import integrity
from app.services.verification.integrity import classify
from app.services.verification.reader import SYNTHETIC_TXID
from app.services.verification.service import (
    OutputAlreadyClaimed,
    OutputClaimConflict,
    VerificationError,
    VerificationIntegrityViolation,
    VerificationStateConflict,
    VerificationStateInvalid,
    VerificationStoreUnavailable,
)
from app.services.verification.sql_store import InvalidStoreValue, SqlVerificationStore
from app.services.verification.state import VState
from app.services.verification.store import InMemoryVerificationStore, VerificationRecord
from tests.conftest import make_settings
from tests.test_output_claims_schema import (
    T1,
    T2,
    TS,
    connect,
    head_db,  # noqa: F401  (fixture)
    to_review,
    verifier_confirm,
)
from tests.test_verification_service import MEMO, intent, res
from tests.test_verification_whole_flow import IID, Process, check_invariants, clock  # noqa: F401
from tests.verification_sql import (  # noqa: F401
    SYNTHETIC_TS,
    confirm_through_claim,
    counts,
    rows,
    sql_db,
    template_db,
)

IID2 = "synthetic-intent-2"
# Values that must never reach a client or a log line: they stand in for sensitive identifiers.
MARKER_INTENT = "synthetic-SENSITIVE-intent-7f3a"
MARKER_TXID = "e" * 64
LABEL = re.compile(r"^[a-z0-9_.]+$")


def refusal(c: sqlite3.Connection, *statements) -> sqlite3.IntegrityError:
    """Run the statements in one transaction and return the SQLite IntegrityError that refuses
    them (rolled back). Fails the test if nothing is refused."""
    c.execute("BEGIN IMMEDIATE")
    try:
        for s in statements:
            sql, args = (s, ()) if isinstance(s, str) else s
            c.execute(sql, args)
    except sqlite3.IntegrityError as exc:
        c.execute("ROLLBACK")
        return exc
    c.execute("ROLLBACK")
    raise AssertionError("expected the database to refuse the statements")


def confirm_stmts(iid, txid, index=0, attempt_id=None):
    out = []
    confirm_through_claim(lambda sql, args: out.append((sql, args)), iid, txid=txid, index=index,
                          attempt_id=attempt_id, ts=TS)
    return out


# --- 1. classification of real SQLite refusals ---------------------------------------------------


def classified(head_db, *statements, prepare=()):
    with closing(connect(head_db)) as c:
        for p in prepare:
            assert (verifier_confirm(c, *p) if isinstance(p, tuple) else p(c)) == "ok"
        exc = refusal(c, *statements)
    return exc, classify(exc)


def test_second_claim_of_an_output_is_output_already_claimed(head_db):
    exc, err = classified(head_db, *confirm_stmts("I2", T1), prepare=[("I1", T1, 0)])
    assert "UNIQUE constraint failed: verification_output_claims.txid" in str(exc)  # what SQLite said
    assert type(err) is OutputClaimConflict and isinstance(err, OutputAlreadyClaimed)
    assert (err.code, err.kind, err.constraint) == ("output_already_claimed", "output_already_claimed",
                                                    "verification_output_claims.output")


def test_second_claim_for_one_intent_is_a_state_conflict_not_output_claimed(head_db):
    def prepare(c):
        assert verifier_confirm(c, "I1", T1, 0) == "ok"
        return to_review(c, "I1", (T2, 4, 5), "confirmed_payment_not_final")

    attempt = ("INSERT INTO verification_attempts (attempt_id, intent_id, triggered_by, started_at, base_version, "
               "finished_at, outcome, status, verified_at, txid, output_pool, output_index, transition_from, "
               "transition_to) VALUES ('a2', 'I1', 'sweep', ?, 3, ?, 'applied', 'confirmed', ?, ?, 4, 5, 'pending', "
               "'confirmed')", (TS, TS, TS, T2))
    claim = ("INSERT INTO verification_output_claims VALUES (?, 4, 5, 'I1', 'verifier', 'a2', NULL, ?)", (T2, TS))
    _, err = classified(head_db, attempt, claim, prepare=[prepare])
    assert type(err) is VerificationStateConflict and not isinstance(err, OutputAlreadyClaimed)
    assert err.constraint == "verification_output_claims.uq_voc_intent"


@pytest.mark.parametrize("statements, expected", [
    # duplicate verification record (primary key)
    ([("INSERT INTO donation_verifications (intent_id, state, version, created_at, updated_at) "
       "VALUES ('I1', 'pending', 1, ?, ?)", (TS, TS))],
     (VerificationStateConflict, "donation_verifications.primary_key")),
    # a second running attempt for one intent (partial unique index)
    ([("INSERT INTO verification_attempts (attempt_id, intent_id, triggered_by, started_at, base_version) "
       "VALUES ('r1', 'I1', 'sweep', ?, 1)", (TS,)),
      ("INSERT INTO verification_attempts (attempt_id, intent_id, triggered_by, started_at, base_version) "
       "VALUES ('r2', 'I1', 'sweep', ?, 1)", (TS,))],
     (VerificationStateConflict, "verification_attempts.ux_va_running")),
    # a named CHECK
    (["UPDATE donation_verifications SET state = 'bogus' WHERE intent_id = 'I1'"],
     (VerificationStateInvalid, "ck_dv_state")),
    # NOT NULL
    (["UPDATE donation_verifications SET created_at = NULL WHERE intent_id = 'I1'"],
     (VerificationStateInvalid, "donation_verifications.created_at.not_null")),
    # foreign key (immediate)
    ([("INSERT INTO verification_attempts (attempt_id, intent_id, triggered_by, started_at, base_version) "
       "VALUES ('f1', 'no-such-intent', 'sweep', ?, 0)", (TS,))],
     (VerificationStateInvalid, "foreign_key")),
    # trigger: record and claim disagree (a confirmed pointer without a claim)
    ([("UPDATE donation_verifications SET state = 'confirmed', confirmation_method = 'wallet_verified', "
       "claimed_txid = ?, claimed_output_pool = 4, claimed_output_index = 0 WHERE intent_id = 'I1'", (T1,))],
     (VerificationStateInvalid, None)),
])
def test_each_constraint_family_maps_to_its_typed_error(head_db, statements, expected):
    exc, err = classified(head_db, *statements)
    cls, label = expected
    assert type(err) is cls, (str(exc).splitlines()[0], err)
    if label:
        assert err.constraint == label
    else:
        assert err.constraint in integrity.TRIGGER_MESSAGES.values()


@pytest.mark.parametrize("statement, label", [
    ("DELETE FROM verification_output_claims", "tg_voc_no_delete"),
    ("UPDATE verification_output_claims SET intent_id = 'I2'", "tg_voc_no_update"),
])
def test_immutability_triggers_are_invalid_state(head_db, statement, label):
    _, err = classified(head_db, statement, prepare=[("I1", T1, 0)])
    assert type(err) is VerificationStateInvalid and err.constraint == label


def test_unrelated_unique_failure_is_unexpected_not_a_business_conflict(head_db):
    """A UNIQUE failure on a table outside the verification store (the legacy intents' reference)
    is not an output or state conflict."""
    exc, err = classified(head_db, "UPDATE donation_intents SET reference = 'SYNTH-I1' WHERE id = 'I2'")
    assert "UNIQUE constraint failed: donation_intents.reference" in str(exc)
    assert type(err) is VerificationIntegrityViolation and err.kind == "unexpected"
    assert not isinstance(err, (OutputAlreadyClaimed, VerificationStateConflict, VerificationStateInvalid))


def test_unknown_trigger_text_and_spoofed_unique_text_are_unexpected(head_db):
    """A trigger that is not one of ours, even one whose message imitates SQLite's UNIQUE text for
    the claims table, is never read as an output claim (the result code says TRIGGER)."""
    spoof = ("UNIQUE constraint failed: verification_output_claims.txid, verification_output_claims.output_pool, "
             "verification_output_claims.output_index")
    for message in ("some other refusal", spoof):
        with closing(connect(head_db)) as c:
            c.execute(f"CREATE TEMP TRIGGER tg_synthetic BEFORE UPDATE ON donation_verifications "
                      f"BEGIN SELECT RAISE(ABORT, '{message}'); END")
            exc = refusal(c, "UPDATE donation_verifications SET updated_at = updated_at WHERE intent_id = 'I1'")
        assert exc.sqlite_errorname == "SQLITE_CONSTRAINT_TRIGGER"
        err = classify(exc)
        assert type(err) is VerificationIntegrityViolation and err.constraint == "unrecognised"


def test_non_integrity_errors_are_never_classified_as_conflicts():
    for exc in (sqlite3.OperationalError("database is locked"), sqlite3.DatabaseError("file is not a database"),
                RuntimeError("synthetic"), sa.exc.OperationalError("SELECT 1", {}, sqlite3.OperationalError("x"))):
        err = classify(exc)
        assert type(err) is VerificationIntegrityViolation and err.constraint == "not_an_sqlite_integrity_error"


def test_typed_errors_carry_only_fixed_labels(head_db):
    exc, err = classified(head_db, *confirm_stmts("I2", T1), prepare=[("I1", T1, 0)])
    assert LABEL.match(err.constraint) and str(err) == f"{err.kind}: {err.constraint}"
    assert T1 not in str(err) and "INSERT" not in str(err) and "I2" not in str(err)
    labels = {*integrity.TRIGGER_MESSAGES.values(), "foreign_key"}
    uniques, checks, not_null = integrity._catalog()
    labels |= {v[1] for v in uniques.values()} | set(checks.values()) | set(not_null.values())
    assert all(LABEL.match(label) for label in labels)


def test_trigger_message_table_matches_the_migrations():
    """Every message the classifier knows is raised by a verification trigger; a renamed trigger
    message would otherwise silently degrade to `unexpected`."""
    from app.models import OUTPUT_CLAIM_TRIGGERS

    sources = "\n".join(OUTPUT_CLAIM_TRIGGERS) + (
        Path(__file__).resolve().parent.parent / "migrations" / "versions" / "0002_verification_state.py"
    ).read_text(encoding="utf-8")
    raised = set(re.findall(r"RAISE\(ABORT, '([^']+)'\)", sources))
    assert set(integrity.TRIGGER_MESSAGES) == raised


# --- 2. translation through the real store --------------------------------------------------------


def tables(db):
    return {t: rows(db, f'SELECT * FROM "{t}" ORDER BY 1') for t in counts(db)}


def claimed_by_first_then_bypass(sql_db, clock, monkeypatch, seen=None):
    """I1 confirms with the synthetic output; then the store's holder check is bypassed (as a bug
    would), so the service tries to confirm I2 with the same output and only the database stops it.
    The reader runs between recheck's two transactions (start attempt; apply result), so `seen`
    receives the database as the refused apply transaction found it."""
    p = Process(sql_db, clock)
    p.intents.add(intent(iid=IID2, ref="SYNTH0000002"))
    p.reader.script[MEMO] = [res("ok", clock)]
    assert p.svc.recheck(IID, "operator").state is VState.CONFIRMED
    from app.services.verification.intents import reference_memo

    def reader(request):
        if seen is not None:
            seen.append(tables(sql_db))
        return res("ok", clock)

    p.reader.script[reference_memo("SYNTH0000002")] = [reader]
    monkeypatch.setattr(sql_store_mod.SqlUnitOfWork, "_holder", lambda self, identity: None)
    return p


def test_bypassed_claim_check_is_refused_by_the_database_as_a_typed_error(sql_db, clock, monkeypatch, caplog):
    seen = []
    p = claimed_by_first_then_bypass(sql_db, clock, monkeypatch, seen)
    inserts = []
    sa.event.listen(p.store._engine, "before_cursor_execute",
                    lambda conn, cur, statement, *a: inserts.append(statement)
                    if statement.startswith("INSERT INTO verification_output_claims") else None)
    try:
        with caplog.at_level(logging.WARNING, logger="veilcare.verification.store"):
            with pytest.raises(OutputClaimConflict) as info:
                p.svc.recheck(IID2, "operator")
        err = info.value
        assert err.code == "output_already_claimed" and err.constraint == "verification_output_claims.output"
        # fail closed: nothing of the refused apply transaction was written. What remains is the
        # committed start of the attempt (in flight, recoverable as after a crash), never a claim.
        assert tables(sql_db) == seen[0]
        assert rows(sql_db, "SELECT state, version, in_flight_attempt_id IS NOT NULL, claimed_txid FROM "
                            "donation_verifications WHERE intent_id = ?", IID2) == [("awaiting_payment", 0, 1, None)]
        assert rows(sql_db, "SELECT intent_id FROM verification_output_claims") == [(IID,)]
        check_invariants(sql_db)
        # never retried: the refused claim insert ran exactly once
        assert len(inserts) == 1
        # the driver error is not chained, so no traceback carries SQL, parameters or identities
        assert err.__cause__ is None and err.__context__ is None and err.__suppress_context__  # audit L1
        text = "".join(traceback.format_exception(err))
        for leak in (SYNTHETIC_TXID, "INSERT", "parameters", "sqlite3", IID2, str(sql_db)):
            assert leak not in text
        # internal diagnostics: fixed identifiers only
        logged = [r.getMessage() for r in caplog.records if r.name == "veilcare.verification.store"]
        assert logged == ["verification store refused a write: code=output_already_claimed "
                          "kind=output_already_claimed constraint=verification_output_claims.output "
                          "sqlite=SQLITE_CONSTRAINT_PRIMARYKEY"]
    finally:
        p.stop()


def test_a_refused_write_leaves_the_store_usable(sql_db, clock, monkeypatch):
    p = claimed_by_first_then_bypass(sql_db, clock, monkeypatch)
    try:
        with pytest.raises(OutputClaimConflict):
            p.svc.recheck(IID2, "operator")
        monkeypatch.undo()  # the bug is fixed: the holder check works again
        assert p.svc.recheck(IID2, "operator").outcome == "in_progress"  # the interrupted attempt's lease
        clock.advance(seconds=31)
        from app.services.verification.intents import reference_memo
        p.reader.script[reference_memo("SYNTH0000002")] = [res("ok", clock)]
        out = p.svc.recheck(IID2, "operator")
        assert out.state is VState.REVIEW and p.svc.record(IID2).review_reason == "output_already_claimed"
    finally:
        p.stop()


def test_pre_write_validation_is_typed_invalid_state(sql_db, clock):
    p = Process(sql_db, clock)
    try:
        with pytest.raises(InvalidStoreValue) as info:
            with p.store.transaction() as st:
                st.records[IID] = VerificationRecord(IID, VState.AWAITING_PAYMENT, version=-1)
        err = info.value
        assert isinstance(err, VerificationStateInvalid) and isinstance(err, ValueError)
        assert err.code == "verification_state_invalid" and err.constraint.startswith("pre_write.")
        assert LABEL.match(err.constraint)
    finally:
        p.stop()


# --- 3. API: stable, sanitised responses ----------------------------------------------------------


def real_refusal(db: Path, statement: str, params: dict):
    """A VerificationError raised by the real store translating a real SQLite refusal of a
    statement whose parameters carry sensitive-looking synthetic values."""
    store = SqlVerificationStore(f"sqlite:///{db.as_posix()}")
    try:
        with store.transaction() as st:
            st._conn.execute(sa.text(statement), params)
    except VerificationError as exc:
        return exc
    finally:
        store.dispose()
    raise AssertionError("expected a refusal")


REFUSALS = {
    "foreign_key": ("INSERT INTO verification_attempts (attempt_id, intent_id, triggered_by, started_at, "
                    "base_version, txid, output_pool, output_index) VALUES ('x', :iid, 'sweep', :ts, 0, :txid, 4, 0)",
                    VerificationStateInvalid, 500),
    "unexpected": ("INSERT INTO organizations (id, name) VALUES (:iid, :txid), (:iid, :txid)",
                   VerificationIntegrityViolation, 500),
}


@pytest.mark.parametrize("case", sorted(REFUSALS))
def test_api_returns_a_sanitised_stable_error_for_a_real_refusal(sql_db, tmp_path, case):
    statement, cls, status = REFUSALS[case]
    err = real_refusal(sql_db, statement, {"iid": MARKER_INTENT, "txid": MARKER_TXID, "ts": SYNTHETIC_TS})
    assert type(err) is cls

    class Raising:
        def recheck(self, intent_id, trigger):
            raise err

    from tests.test_verification_api import create, recheck
    with TestClient(create_app(make_settings(tmp_path, wallet_verification_enabled=True))) as c:
        donation = create(c)
        c.app.state.verification_service = Raising()
        r = recheck(c, donation)
    assert r.status_code == status
    assert r.json() == {"detail": {"code": err.code, "message": "Verification is not available for this intent."}}
    for leak in (MARKER_INTENT, MARKER_TXID, "INSERT", "SQL", "sqlite", "constraint", "parameters",
                 str(sql_db), str(tmp_path), err.constraint):
        assert leak.lower() not in r.text.lower()


@pytest.mark.parametrize("cls, status", [
    (OutputClaimConflict, 409),
    (VerificationStateConflict, 409),
    (VerificationStateInvalid, 500),
    (VerificationIntegrityViolation, 500),
])
def test_every_integrity_code_has_a_stable_status(tmp_path, cls, status):
    class Raising:
        def recheck(self, intent_id, trigger):
            raise cls("verification_output_claims.output")

    from tests.test_verification_api import create, recheck
    with TestClient(create_app(make_settings(tmp_path, wallet_verification_enabled=True))) as c:
        donation = create(c)
        c.app.state.verification_service = Raising()
        r = recheck(c, donation)
    assert r.status_code == status and r.json()["detail"]["code"] == cls.code
    assert "verification_output_claims" not in r.text


def test_an_untranslated_driver_error_still_never_leaks(tmp_path, sql_db):
    """Defence in depth: should a raw driver IntegrityError ever escape (it cannot from the store),
    the client gets FastAPI's plain 500, never the SQLite text, SQL or parameters."""
    with closing(connect(sql_db)) as c:
        raw = refusal(c, ("INSERT INTO organizations (id, name) VALUES (?, ?), (?, ?)",
                          (MARKER_INTENT, MARKER_TXID, MARKER_INTENT, MARKER_TXID)))
    wrapped = sa.exc.IntegrityError("INSERT INTO organizations ...", (MARKER_INTENT, MARKER_TXID), raw)

    class Raising:
        def recheck(self, intent_id, trigger):
            raise wrapped

    from tests.test_verification_api import create, recheck
    with TestClient(create_app(make_settings(tmp_path, wallet_verification_enabled=True)),
                    raise_server_exceptions=False) as c:
        donation = create(c)
        c.app.state.verification_service = Raising()
        r = recheck(c, donation)
    assert r.status_code == 500 and r.text == "Internal Server Error"


# --- 4. the volatile registry is gone; persistent claims are the only authority -----------------


def test_two_live_store_instances_share_claims_through_the_database(sql_db, clock):
    """Two "workers" with their own store, engine and service at the same time: the second cannot
    confirm the output the first claimed (in E2.2 each had its own registry)."""
    a, b = Process(sql_db, clock), Process(sql_db, clock)
    b.intents = a.intents
    b.svc.intents = a.intents
    a.intents.add(intent(iid=IID2, ref="SYNTH0000002"))
    try:
        a.reader.script[MEMO] = [res("ok", clock)]
        assert a.svc.recheck(IID, "operator").state is VState.CONFIRMED
        from app.services.verification.intents import reference_memo
        b.reader.script[reference_memo("SYNTH0000002")] = [res("ok", clock)]
        out = b.svc.recheck(IID2, "operator")
        assert out.state is VState.REVIEW and b.svc.record(IID2).review_reason == "output_already_claimed"
        assert a.store.claims == b.store.claims == {(SYNTHETIC_TXID, 4, 0): IID}
        check_invariants(sql_db)
    finally:
        a.stop()
        b.stop()


def test_claims_survive_reconstruction_and_come_from_the_database(sql_db, clock):
    p = Process(sql_db, clock)
    p.reader.script[MEMO] = [res("ok", clock)]
    assert p.svc.recheck(IID, "operator").state is VState.CONFIRMED
    p.stop()
    fresh = SqlVerificationStore(f"sqlite:///{sql_db.as_posix()}")
    try:
        assert fresh.claims == {(SYNTHETIC_TXID, 4, 0): IID}
        with fresh.transaction() as st:
            assert st.claimed_by_other((SYNTHETIC_TXID, 4, 0), IID2) is True
            assert st.claim((SYNTHETIC_TXID, 4, 0), IID2) is False
            assert st.claim((SYNTHETIC_TXID, 4, 0), IID) is True  # its own claim
    finally:
        fresh.dispose()


def test_staged_claims_are_per_transaction_and_never_persist_alone(sql_db):
    """The only claim memory left is a per-transaction staging set: a claim staged in a transaction
    that writes nothing (or rolls back) leaves no trace for the next transaction or the database."""
    store = SqlVerificationStore(f"sqlite:///{sql_db.as_posix()}")
    ident = (SYNTHETIC_TXID, 4, 0)
    try:
        with store.transaction() as st:
            assert st.claim(ident, IID) is True
            assert st.claimed_by_other(ident, IID2) is True  # staged in this transaction
            assert st.claim(ident, IID2) is False
        with pytest.raises(RuntimeError):
            with store.transaction() as st:
                assert st.claim(ident, IID) is True
                raise RuntimeError("synthetic")
        with store.transaction() as st:
            assert st.claimed_by_other(ident, IID) is False and st.claim(ident, IID2) is True
        assert store.claims == {} and rows(sql_db, "SELECT count(*) FROM verification_output_claims") == [(0,)]
        assert not any(isinstance(v, dict) for k, v in vars(store).items() if "claim" in k)
    finally:
        store.dispose()


@pytest.mark.parametrize("kind", ["missing_directory", "not_a_database", "unmigrated"])
def test_missing_persistent_store_fails_closed_with_no_memory_fallback(tmp_path, clock, kind):
    if kind == "missing_directory":
        path = tmp_path / "absent" / "verification.db"
    else:
        path = tmp_path / "verification.db"
        if kind == "not_a_database":
            path.write_bytes(b"synthetic, not sqlite" * 64)
        else:
            with closing(sqlite3.connect(path)):
                pass
    store = SqlVerificationStore(f"sqlite:///{path.as_posix()}")
    try:
        for _ in range(2):  # and again: no state was kept in memory by the first refusal
            with pytest.raises((VerificationStoreUnavailable, VerificationIntegrityViolation)):
                with store.transaction() as st:
                    st.claim((SYNTHETIC_TXID, 4, 0), IID)
                    st.records[IID] = VerificationRecord(IID, VState.AWAITING_PAYMENT)
    finally:
        store.dispose()


def test_production_wires_no_verification_store_or_registry(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as c:
        assert c.app.state.verification_service is None
    app_dir = Path(__file__).resolve().parent.parent / "app"
    constructors = ("SqlVerificationStore(", "InMemoryVerificationStore(", "VerificationService(", "ClaimRegistry")
    users = sorted({(p.name, w) for p in app_dir.rglob("*.py") for w in constructors
                    if w in p.read_text(encoding="utf-8")})
    # only the definitions themselves (class statements) and docstrings of their own modules
    for name, word in users:
        text = (next(app_dir.rglob(name))).read_text(encoding="utf-8")
        calls = [ln for ln in text.splitlines() if word in ln and not ln.lstrip().startswith(("class ", '"', "`", "#"))
                 and "`" not in ln]
        assert calls == [], (name, word, calls)


def test_the_in_memory_store_stays_test_only_and_volatile():
    assert InMemoryVerificationStore.persistent is False
    s = InMemoryVerificationStore()
    assert s.claim((SYNTHETIC_TXID, 4, 0), IID) is True and s.claim((SYNTHETIC_TXID, 4, 0), IID2) is False
    assert InMemoryVerificationStore().claims == {}  # a new instance knows nothing: volatile by design
    assert SqlVerificationStore.persistent is True and SqlVerificationStore.supports_operator_acceptance is False


# --- 5. operational errors during the write are never reported as integrity failures -------------


def test_lock_at_commit_is_busy_not_an_integrity_failure(sql_db):
    """Rollback journal: a reader holding a SHARED lock lets BEGIN IMMEDIATE succeed but blocks the
    EXCLUSIVE lock COMMIT needs. A real "database is locked" at COMMIT must stay `verification_busy`."""
    from app.services.verification.service import VerificationBusy

    assert rows(sql_db, "PRAGMA journal_mode") == [("delete",)]
    store = SqlVerificationStore(f"sqlite:///{sql_db.as_posix()}", busy_timeout_ms=50)
    reader = sqlite3.connect(sql_db, isolation_level=None)
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM donation_verifications").fetchall()  # holds SHARED
        with pytest.raises(VerificationBusy) as info:
            with store.transaction() as st:
                st._conn.execute(sa.text("CREATE TABLE synthetic_scratch (x INTEGER)"))
        assert not isinstance(info.value, VerificationIntegrityViolation)
    finally:
        reader.rollback()
        reader.close()
        store.dispose()
    assert rows(sql_db, "SELECT count(*) FROM sqlite_master WHERE name = 'synthetic_scratch'") == [(0,)]


def test_non_integrity_driver_error_during_flush_is_store_unavailable(sql_db, monkeypatch):
    real = sql_store_mod.SqlUnitOfWork.flush

    def flush_then_fail(self):
        real(self)
        self._conn.execute(sa.text("SELECT * FROM synthetic_missing_table"))  # a real OperationalError

    monkeypatch.setattr(sql_store_mod.SqlUnitOfWork, "flush", flush_then_fail)
    store = SqlVerificationStore(f"sqlite:///{sql_db.as_posix()}")
    try:
        with pytest.raises(VerificationStoreUnavailable) as info:
            with store.transaction():
                pass
        assert not isinstance(info.value, VerificationIntegrityViolation)
        assert info.value.__cause__ is None and "synthetic_missing_table" not in str(info.value)
    finally:
        store.dispose()



# --- 6. audit L1: translated errors keep no reference to the driver exception --------------------
# `raise ... from None` only hides the driver error: it stays in `__context__`, where error
# reporting tools can read its SQL and bound parameters. Each translated error must have neither
# `__cause__` nor `__context__`. Every origin below is a REAL driver failure whose SQL text and
# parameters carry synthetic marker values.

MARKERS = (MARKER_INTENT, MARKER_TXID, "MARKERSQLzq9")


def chain(err):
    """Every exception reachable from `err` through __cause__ / __context__ (as a reporting tool
    that ignores __suppress_context__ would walk it)."""
    seen, todo = [], [err]
    while todo:
        e = todo.pop()
        if e is None or any(e is x for x in seen):
            continue
        seen.append(e)
        todo += [e.__cause__, e.__context__]
    return seen


def origin_body(db, monkeypatch):
    store = SqlVerificationStore(f"sqlite:///{db.as_posix()}")
    with store.transaction() as st:  # duplicate primary key, raised inside the caller's `with` body
        st._conn.execute(sa.text("INSERT INTO organizations (id, name) VALUES (:i, :t), (:i, :t) "
                                 "/* MARKERSQLzq9 */"), {"i": MARKER_INTENT, "t": MARKER_TXID})


def origin_flush(db, monkeypatch):
    real = sql_store_mod.SqlUnitOfWork.flush

    def flush(self):
        real(self)  # then a refused statement in the store's own flush step (foreign key)
        self._conn.execute(sa.text("INSERT INTO verification_attempts (attempt_id, intent_id, triggered_by, "
                                   "started_at, base_version, txid, output_pool, output_index) VALUES "
                                   "('MARKERSQLzq9', :i, 'sweep', '2026', 0, :t, 4, 0)"),
                           {"i": MARKER_INTENT, "t": MARKER_TXID})

    monkeypatch.setattr(sql_store_mod.SqlUnitOfWork, "flush", flush)
    with SqlVerificationStore(f"sqlite:///{db.as_posix()}").transaction():
        pass


def origin_commit(db, monkeypatch):
    with SqlVerificationStore(f"sqlite:///{db.as_posix()}").transaction() as st:  # deferred FK at COMMIT
        st._conn.exec_driver_sql("PRAGMA defer_foreign_keys = ON")
        st._conn.execute(sa.text("INSERT INTO verification_attempts (attempt_id, intent_id, triggered_by, "
                                 "started_at, base_version) VALUES ('MARKERSQLzq9', :i, 'sweep', :t, 0)"),
                         {"i": MARKER_INTENT, "t": MARKER_TXID})


def origin_operational_in_body(db, monkeypatch):
    with SqlVerificationStore(f"sqlite:///{db.as_posix()}").transaction() as st:
        st._conn.execute(sa.text("SELECT * FROM MARKERSQLzq9 WHERE x = :i"), {"i": MARKER_INTENT})


def origin_busy_at_begin(db, monkeypatch):
    blocker = sqlite3.connect(db, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        with SqlVerificationStore(f"sqlite:///{db.as_posix()}", busy_timeout_ms=50).transaction():
            pass
    finally:
        blocker.rollback()
        blocker.close()


def origin_missing_database(db, monkeypatch):
    path = db.parent / MARKER_INTENT / "absent" / "x.db"
    with SqlVerificationStore(f"sqlite:///{path.as_posix()}").transaction():
        pass


ORIGINS = {
    "integrity_in_body": (origin_body, VerificationIntegrityViolation),
    "integrity_in_flush": (origin_flush, VerificationStateInvalid),
    "integrity_at_commit": (origin_commit, VerificationStateInvalid),
    "operational_in_body": (origin_operational_in_body, VerificationStoreUnavailable),
    "busy_at_begin": (origin_busy_at_begin, None),
    "unavailable_at_connect": (origin_missing_database, VerificationStoreUnavailable),
}


@pytest.mark.parametrize("origin", sorted(ORIGINS))
def test_translated_errors_keep_no_driver_exception(sql_db, tmp_path, monkeypatch, origin):
    from app.services.verification.service import VerificationBusy

    make, expected = ORIGINS[origin]
    with pytest.raises(VerificationError) as info:
        make(sql_db, monkeypatch)
    err = info.value
    assert type(err) is (expected or VerificationBusy)
    assert err.__cause__ is None and err.__context__ is None and err.__suppress_context__
    assert chain(err) == [err]  # nothing else is reachable through the exception chain
    rendered = "".join(traceback.format_exception(err)) + repr(err) + str(err)
    for leak in (*MARKERS, "INSERT", "SELECT", "[SQL", "parameters", "sqlite3", "sqlalchemy.exc"):
        assert leak not in rendered, (origin, leak)

    class Raising:
        def recheck(self, intent_id, trigger):
            raise err

    from tests.test_verification_api import create, recheck
    with TestClient(create_app(make_settings(tmp_path, wallet_verification_enabled=True))) as c:
        donation = create(c)
        c.app.state.verification_service = Raising()
        r = recheck(c, donation)
    assert r.json() == {"detail": {"code": err.code, "message": "Verification is not available for this intent."}}
    assert not any(m in r.text for m in MARKERS)


def test_a_rollback_still_happens_for_every_translated_refusal(sql_db, monkeypatch):
    for make in (origin_body, origin_flush, origin_commit):
        with pytest.raises(VerificationError):
            make(sql_db, monkeypatch)
        monkeypatch.undo()
    assert rows(sql_db, "SELECT count(*) FROM organizations WHERE id = ?", MARKER_INTENT) == [(0,)]
    assert rows(sql_db, "SELECT count(*) FROM verification_attempts") == [(0,)]
    check_invariants(sql_db)


# --- 7. audit L2: every pre-write label matches the documented format -----------------------------

CHECK_ARG = {"_fail": 0, "_check_id": 1, "_check_aware": 1, "_check_int": 3, "_check_identity": 1}


def pre_write_labels() -> set[str]:
    """Every `what` passed to a pre-write check in sql_store.py: string literals, plus the field
    names of the one loop that passes `name`. Fails on any other kind of argument, so a label
    built from a value could not slip in unnoticed."""
    import ast

    tree = ast.parse(Path(sql_store_mod.__file__).read_text(encoding="utf-8"))
    labels: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in CHECK_ARG:
            arg = node.args[CHECK_ARG[node.func.id]]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                labels.add(arg.value)
            else:
                assert isinstance(arg, ast.Name) and arg.id in ("what", "name"), ast.dump(arg)
        if (isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == "name"
                and isinstance(node.iter, ast.Tuple)):
            labels |= {e.value for e in node.iter.elts}
    return labels


def test_every_pre_write_label_matches_the_format():
    from app.services.verification.service import LABEL_FORMAT
    from app.services.verification.sql_store import pre_write_label

    labels = pre_write_labels()
    assert len(labels) >= 40  # all of them, not a sample
    for what in labels:
        err = InvalidStoreValue(pre_write_label(what))
        assert LABEL_FORMAT.fullmatch(err.constraint) and err.constraint != "nonconforming_label", what
        assert err.constraint == "pre_write." + pre_write_label(what)
    # the four the audit found
    assert {pre_write_label(w) for w in ("attempt finished/outcome pair", "in-flight attempt id", "in-flight pair",
                                         "verifier result status/retry")} == {
        "attempt_finished_outcome_pair", "in_flight_attempt_id", "in_flight_pair", "verifier_result_status_retry"}


def test_every_raised_pre_write_error_has_a_conforming_label(sql_db, clock):
    """Through the real validation code: a sample of refusals raised by the store itself."""
    from app.services.verification.service import LABEL_FORMAT

    p = Process(sql_db, clock)
    bad = [VerificationRecord(IID, VState.AWAITING_PAYMENT, version=-1),
           VerificationRecord(IID, VState.AWAITING_PAYMENT, in_flight_attempt_id="a1"),
           VerificationRecord(IID, VState.AWAITING_PAYMENT, review_reason="free text")]
    try:
        for rec in bad:
            with pytest.raises(InvalidStoreValue) as info:
                with p.store.transaction() as st:
                    st.records[IID] = rec
            assert LABEL_FORMAT.fullmatch(info.value.constraint) and info.value.constraint != "nonconforming_label"
    finally:
        p.stop()


@pytest.mark.parametrize("label", ["Bad Label", "pre_write.in-flight", "a/b", "UNIQUE constraint failed: x", "", None])
def test_nonconforming_labels_are_replaced_at_runtime(label):
    for cls in (VerificationIntegrityViolation, OutputClaimConflict, VerificationStateConflict, VerificationStateInvalid):
        err = cls(label)
        assert err.constraint == "nonconforming_label" and str(err) == f"{err.kind}: nonconforming_label"


# --- 8. audit L3: the runtime persistence guard -------------------------------------------------


def service_with(store, **kw):
    from app.services.verification.intents import InMemoryIntentSource
    from app.services.verification.reader import FakeReader
    from app.services.verification.service import ServiceConfig, VerificationService

    return VerificationService(reader=kw.pop("reader", FakeReader()), intents=InMemoryIntentSource([intent()]),
                               store=store, config=ServiceConfig(enabled=True), **kw)


class Duck:
    """A store-shaped object whose persistence declaration is set per test."""

    def __init__(self, **attrs):
        self.__dict__.update(attrs)


@pytest.mark.parametrize("store", [
    InMemoryVerificationStore(),  # the reference store without its explicit test-only opt-in
    InMemoryVerificationStore(test_only=False),
    Duck(),  # declares nothing
    Duck(persistent="yes"), Duck(persistent=1), Duck(persistent=None),  # truthy or falsy, never exactly True
    Duck(persistent=False, test_only="yes"), Duck(persistent=False, test_only=1),
], ids=["memory_default", "memory_false", "nothing", "truthy_str", "truthy_int", "none", "test_only_str", "test_only_int"])
def test_a_non_durable_store_is_refused_at_construction(store):
    from app.services.verification.service import VerificationStoreNotPersistent

    with pytest.raises(VerificationStoreNotPersistent) as info:
        service_with(store)
    assert info.value.code == "verification_store_not_persistent"
    assert isinstance(info.value, VerificationStoreUnavailable) and str(info.value) == ""


def test_the_sql_store_and_the_explicit_test_store_are_accepted(sql_db):
    store = SqlVerificationStore(f"sqlite:///{sql_db.as_posix()}")
    try:
        assert service_with(store).store is store
    finally:
        store.dispose()
    assert service_with(InMemoryVerificationStore(test_only=True)).store.test_only is True


def test_a_store_swapped_after_construction_cannot_authorize_anything(clock):
    """Every write path re-checks the store, before the intent source, the reader or the store is
    touched: recheck, expiry and operator acceptance or decline."""
    from app.services.verification.reader import FakeReader
    from app.services.verification.service import VerificationStoreNotPersistent

    reader = FakeReader()
    svc = service_with(InMemoryVerificationStore(test_only=True), reader=reader, clock=clock)
    swapped = InMemoryVerificationStore()
    svc.store = swapped
    calls = [lambda: svc.recheck(IID, "operator"), lambda: svc.expire_if_due(IID),
             lambda: svc.resolve_review(IID, accept=True, expected_version=0, idempotency_key="x" * 43),
             lambda: svc.resolve_review(IID, accept=False, expected_version=0, idempotency_key="x" * 43)]
    for call in calls:
        with pytest.raises(VerificationStoreNotPersistent):
            call()
    assert reader.calls == [] and swapped.records == {} and swapped.attempts == {} and swapped.audit == []


def test_operator_acceptance_on_a_store_that_loses_its_opt_in_is_refused(clock):
    """A review reached on the explicit test store; once the store no longer declares test_only,
    acceptance is refused before anything is written (it is not E2.3.3's acceptance path)."""
    from app.services.verification.reader import FakeReader
    from app.services.verification.service import VerificationStoreNotPersistent
    from tests.test_verification_service import _to_review
    from tests.verification_sql import fresh_key

    reader = FakeReader()
    store = InMemoryVerificationStore(test_only=True)
    svc = service_with(store, reader=reader, clock=clock)
    v = _to_review(svc, reader, clock)
    before = (svc.record(IID), dict(store.claims), len(store.audit), dict(store.idempotency))
    store.test_only = False
    with pytest.raises(VerificationStoreNotPersistent):
        svc.resolve_review(IID, accept=True, expected_version=v, idempotency_key=fresh_key())
    store.test_only = True
    assert (svc.record(IID), dict(store.claims), len(store.audit), dict(store.idempotency)) == before


def test_sql_store_acceptance_is_still_unavailable(sql_db, clock):
    """The guard is not E2.3.3: the durable store passes it, and acceptance is still refused."""
    from app.services.verification.service import OutputClaimsUnavailable
    from tests.test_verification_service import _to_review
    from tests.verification_sql import fresh_key

    p = Process(sql_db, clock)
    try:
        v = _to_review(p.svc, p.reader, clock)
        with pytest.raises(OutputClaimsUnavailable):
            p.svc.resolve_review(IID, accept=True, expected_version=v, idempotency_key=fresh_key())
        assert p.svc.record(IID).state is VState.REVIEW
    finally:
        p.stop()


def test_the_guard_reaches_the_api_as_a_sanitised_503(tmp_path):
    from tests.test_verification_api import create, inject, recheck

    with TestClient(create_app(make_settings(tmp_path, wallet_verification_enabled=True))) as c:
        donation = create(c)
        svc, _ = inject(c)
        svc.store.test_only = False  # as if a non-durable store had been wired
        r = recheck(c, donation)
    assert r.status_code == 503
    assert r.json() == {"detail": {"code": "verification_store_not_persistent",
                                   "message": "Verification is not available for this intent."}}


def test_nothing_under_app_opts_into_the_test_only_store():
    import ast

    app_dir = Path(__file__).resolve().parent.parent / "app"
    found = []
    for path in app_dir.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.keyword) and node.arg == "test_only":
                found.append(path.name)
            if isinstance(node, ast.Attribute) and node.attr == "test_only" and isinstance(
                    getattr(node, "ctx", None), ast.Store):
                found.append(path.name)
    assert found == []


# --- 9. RL1: the raw driver error is not reachable from the translated error at all -------------
# Clearing __cause__/__context__ is not enough: a frame in the typed error's traceback could still
# hold the driver error as a local (the contextlib `__exit__` frame did, until the transaction
# became a class-based context manager). Here a weak reference to the REAL driver exception is
# taken where the store translates it; it must be dead while the typed error is still alive, and
# no frame of the typed error's traceback may hold it, or any marker value, in its locals.

import gc  # noqa: E402
import weakref  # noqa: E402

DRIVER_ERRORS = (sa.exc.DBAPIError, sqlite3.Error)


def spy_driver_errors(monkeypatch) -> list:
    """Weak references to every driver exception the store translates."""
    refs: list = []
    real_classify, real_unavailable = sql_store_mod.classify, sql_store_mod._unavailable

    def classify_spy(exc):
        refs.append(weakref.ref(exc))
        return real_classify(exc)

    def unavailable_spy(exc):
        refs.append(weakref.ref(exc))
        return real_unavailable(exc)

    monkeypatch.setattr(sql_store_mod, "classify", classify_spy)
    monkeypatch.setattr(sql_store_mod, "_unavailable", unavailable_spy)
    return refs


def frame_locals_holding_raw(err) -> list[str]:
    """Locals of every traceback frame (and of app/SQLAlchemy objects they hold, a few levels
    deep) that are driver exceptions or whose text carries a marker."""
    found, seen = [], set()

    def visit(obj, where, depth):
        if id(obj) in seen or depth > 4:
            return
        seen.add(id(obj))
        if isinstance(obj, DRIVER_ERRORS) or (isinstance(obj, BaseException) and obj is not err
                                              and any(m in str(obj) for m in MARKERS)):
            found.append(f"{where}={type(obj).__name__}")
            return
        if isinstance(obj, dict):
            for k, v in obj.items():
                visit(v, f"{where}[{k!r}]", depth + 1)
        elif isinstance(obj, (list, tuple, set)):
            for v in obj:
                visit(v, f"{where}[]", depth + 1)
        elif type(obj).__module__.startswith(("app.", "sqlalchemy")) and hasattr(obj, "__dict__"):
            for k, v in vars(obj).items():
                visit(v, f"{where}.{k}", depth + 1)

    tb = err.__traceback__
    while tb is not None:
        frame = tb.tb_frame
        for name, value in frame.f_locals.items():
            visit(value, f"{frame.f_code.co_name}:{name}", 0)
        tb = tb.tb_next
    return found


def empty_database(tmp_path):
    path = tmp_path / "unmigrated.db"
    with closing(sqlite3.connect(path)):
        pass
    return path


def origin_service_recheck(db, monkeypatch):
    """The production path: VerificationService.recheck reads inside `with store.transaction()`;
    on an unmigrated synthetic database that read fails with a real OperationalError whose
    parameters carry the (marker) intent id."""
    from app.services.verification.intents import InMemoryIntentSource
    from app.services.verification.reader import FakeReader
    from app.services.verification.service import ServiceConfig, VerificationService

    store = SqlVerificationStore(f"sqlite:///{empty_database(db.parent).as_posix()}")
    try:
        VerificationService(reader=FakeReader(), intents=InMemoryIntentSource([intent(iid=MARKER_INTENT)]),
                            store=store, config=ServiceConfig(enabled=True)).recheck(MARKER_INTENT, "operator")
    finally:
        store.dispose()


def origin_commit_lock(db, monkeypatch):
    """A real "database is locked" at COMMIT (a reader's SHARED lock, rollback journal)."""
    reader = sqlite3.connect(db, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM donation_verifications").fetchall()
    try:
        with SqlVerificationStore(f"sqlite:///{db.as_posix()}", busy_timeout_ms=50).transaction() as st:
            st._conn.execute(sa.text("CREATE TABLE MARKERSQLzq9 (x)"))
    finally:
        reader.rollback()
        reader.close()


LIFETIME_ORIGINS = {
    **ORIGINS,
    "service_recheck_body_read": (origin_service_recheck, VerificationStoreUnavailable),
    "busy_at_commit": (origin_commit_lock, None),
}


@pytest.mark.parametrize("origin", sorted(LIFETIME_ORIGINS))
def test_the_driver_error_is_unreachable_while_the_typed_error_lives(sql_db, monkeypatch, origin):
    from app.services.verification.service import VerificationBusy

    make, expected = LIFETIME_ORIGINS[origin]
    refs = spy_driver_errors(monkeypatch)
    try:
        make(sql_db, monkeypatch)
    except VerificationError as caught:
        err = caught
    assert type(err) is (expected or VerificationBusy)
    assert refs, "the store translated a real driver error"
    gc.collect()
    alive = [type(r()).__name__ for r in refs if r() is not None]
    assert alive == [], f"{origin}: driver error still reachable while the typed error lives"
    assert frame_locals_holding_raw(err) == []
    assert err.__cause__ is None and err.__context__ is None and chain(err) == [err]
    rendered = "".join(traceback.format_exception(err))
    assert not any(m in rendered for m in MARKERS)


def test_the_production_recheck_path_logs_and_answers_without_markers(sql_db, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(VerificationStoreUnavailable) as info:
        origin_service_recheck(sql_db, monkeypatch)
    err = info.value
    assert not any(m in r.getMessage() for r in caplog.records for m in MARKERS)

    class Raising:
        def recheck(self, intent_id, trigger):
            raise err

    from tests.test_verification_api import create, recheck
    with TestClient(create_app(make_settings(tmp_path, wallet_verification_enabled=True))) as c:
        donation = create(c)
        c.app.state.verification_service = Raising()
        r = recheck(c, donation)
    assert r.status_code == 503 and r.json() == {"detail": {
        "code": "verification_store_unavailable", "message": "Verification is not available for this intent."}}
    assert not any(m in r.text for m in MARKERS)


def test_genuine_unexpected_errors_still_propagate_unchanged(sql_db):
    """Only driver errors are translated: anything else raised in the body (or by flush) is the
    caller's own exception, unchanged, after a full rollback."""
    store = SqlVerificationStore(f"sqlite:///{sql_db.as_posix()}")
    original = KeyError("synthetic non-database error")
    try:
        with pytest.raises(KeyError) as info:
            with store.transaction() as st:
                st._conn.execute(sa.text("CREATE TABLE synthetic_kept (x)"))
                raise original
        assert info.value is original
        assert rows(sql_db, "SELECT count(*) FROM sqlite_master WHERE name = 'synthetic_kept'") == [(0,)]
    finally:
        store.dispose()


# --- 10. RL2: no label can bypass the normaliser ------------------------------------------------


def test_the_three_former_sentence_sites_raise_normalised_labels(sql_db):
    from app.services.verification.service import LABEL_FORMAT
    from app.services.verification.store import Attempt
    from tests.verification_sql import fresh_key

    from datetime import UTC, datetime

    from tests.verification_sql import SqlBackedIntents

    store = SqlVerificationStore(f"sqlite:///{sql_db.as_posix()}")
    SqlBackedIntents(sql_db, [intent()])  # the intent row the record's foreign key needs
    now = datetime(2026, 8, 15, tzinfo=UTC)
    seen = {}
    try:
        with store.transaction() as st:
            st.records[IID] = VerificationRecord(IID, VState.AWAITING_PAYMENT)
        # 1. a verification record is never replaced, only updated
        with pytest.raises(InvalidStoreValue) as info, store.transaction() as st:
            st.records[IID] = VerificationRecord(IID, VState.AWAITING_PAYMENT)
        seen["record"] = info.value.constraint
        # 2. attempt ids are unique and never reused (here: stored under another id)
        with pytest.raises(InvalidStoreValue) as info, store.transaction() as st:
            st.attempts["attempt-x"] = Attempt("attempt-y", IID, "operator", now, 0)
        seen["attempt"] = info.value.constraint
        # 3. an idempotency key is recorded once
        key = fresh_key()
        with pytest.raises(InvalidStoreValue) as info, store.transaction() as st:
            st.idempotency[key] = ((), None)
            st.idempotency[key] = ((), None)
        seen["idempotency"] = info.value.constraint
    finally:
        store.dispose()
    assert seen == {"record": "pre_write.record_replacement", "attempt": "pre_write.attempt_id_reuse",
                    "idempotency": "pre_write.idempotency_key_reuse"}
    assert all(LABEL_FORMAT.fullmatch(v) for v in seen.values())
    assert rows(sql_db, "SELECT count(*) FROM verification_attempts") == [(0,)]


def test_invalid_store_value_is_constructed_only_by_the_normalising_helper():
    """Source-level guard: under app/, `InvalidStoreValue(...)` is called exactly once, directly
    inside `_fail`, with `pre_write_label(...)` as its argument. A sentence (or any other argument)
    passed to it anywhere else fails this test."""
    import ast

    class Calls(ast.NodeVisitor):
        def __init__(self):
            self.stack, self.found = [], []

        def visit_FunctionDef(self, node):
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Call(self, node):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name == "InvalidStoreValue":
                self.found.append((self.stack[-1] if self.stack else "<module>", node))
            self.generic_visit(node)

    found = []
    for path in (Path(__file__).resolve().parent.parent / "app").rglob("*.py"):
        v = Calls()
        v.visit(ast.parse(path.read_text(encoding="utf-8")))
        found += [(path.name, owner, node) for owner, node in v.found]
    assert [(f, owner) for f, owner, _ in found] == [("sql_store.py", "_fail")]
    arg = found[0][2].args[0]
    assert isinstance(arg, ast.Call) and getattr(arg.func, "id", None) == "pre_write_label"


def test_every_typed_error_label_literal_under_app_conforms():
    """Any string literal passed straight to a typed integrity error under app/ must already be a
    conforming label (it would otherwise collapse to `nonconforming_label`)."""
    import ast

    from app.services.verification.service import LABEL_FORMAT

    names = {"VerificationIntegrityViolation", "OutputClaimConflict", "VerificationStateConflict",
             "VerificationStateInvalid", "InvalidStoreValue"}
    bad = []
    for path in (Path(__file__).resolve().parent.parent / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) in names:
                for a in node.args:
                    if isinstance(a, ast.Constant) and isinstance(a.value, str) and not LABEL_FORMAT.fullmatch(a.value):
                        bad.append((path.name, a.value))
    assert bad == []
