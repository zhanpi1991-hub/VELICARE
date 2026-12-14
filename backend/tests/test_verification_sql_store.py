"""SqlVerificationStore (Phase E2.2). Temporary synthetic SQLite databases only, migrated to head.
Fake reader, synthetic intents and results. No wallet, key, address, transaction or network."""

from __future__ import annotations

import sqlite3
import threading
from datetime import timedelta
from pathlib import Path

import pytest

from app.services.verification.intents import reference_memo
from app.services.verification.reader import SYNTHETIC_TXID, FakeReader
from app.services.verification.service import (
    IdempotencyConflict,
    OutputClaimsUnavailable,
    OutputIdentityRequired,
    ServiceConfig,
    VerificationService,
)
from app.services.verification.sql_store import (
    InvalidStoreValue,
    OperatorAcceptanceUnavailable,
    SqlVerificationStore,
    StoreConflict,
    VerificationBusy,
    idempotency_key_hash,
)
from app.services.verification.state import VState
from app.services.verification.store import AuditEntry
from tests.test_verification_service import MEMO, T0, Clock, intent, res
from tests.verification_sql import (  # noqa: F401  (template_db is a fixture sql_db depends on)
    VERIFICATION_TABLES,
    SqlBackedIntents,
    counts,
    fresh_key,
    rows,
    sql_db,
    template_db,
)
from tests.verification_sql import make_sql_store as make_store

KEY_A = fresh_key()
KEY_B = fresh_key()


@pytest.fixture
def db(sql_db) -> Path:
    return sql_db


@pytest.fixture
def env(db):
    clock = Clock()
    reader = FakeReader()
    store = make_store(db, clock=clock)
    intents = SqlBackedIntents(db, [intent()])
    ids = iter(f"attempt-{i:04d}" for i in range(10_000))
    svc = VerificationService(reader=reader, intents=intents, store=store, clock=clock,
                              config=ServiceConfig(enabled=True), new_id=lambda: next(ids))
    yield svc, reader, store, intents, clock, db
    store.dispose()


def to_review(svc, reader, clock, reason="underpaid"):
    reader.script[MEMO] = [res(reason, clock)]
    out = svc.recheck("synthetic-intent-1", "operator")
    clock.advance(seconds=1)
    assert out.state is VState.REVIEW
    return out


# --- construction boundary ------------------------------------------------------------------------


# E2.3.2 replaced the E2.2 volatile-registry tests (refusal of a non-persistent registry; nothing
# constructs it): the registry no longer exists, so those guarantees become "the store takes no
# registry, its claims are the database's, and no registry code is left".


def test_store_takes_no_claim_registry(db):
    import inspect

    params = inspect.signature(SqlVerificationStore.__init__).parameters
    assert "claims" not in params and "allow_volatile_claims" not in params
    with pytest.raises(TypeError):
        SqlVerificationStore(f"sqlite:///{db.as_posix()}", claims=object())


def test_store_is_persistent_and_still_refuses_acceptance(db):
    store = make_store(db)
    assert store.persistent is True and store.supports_operator_acceptance is False  # E2.3.3
    store.dispose()


def test_no_claim_registry_remains_under_app():
    app_dir = Path(__file__).resolve().parent.parent / "app"
    assert not (app_dir / "services" / "verification" / "claims.py").exists()
    stale = [p.name for p in app_dir.rglob("*.py") for word in
             ("ClaimRegistry", "claims_registry", "allow_volatile_claims", "from .claims", "verification.claims")
             if word in p.read_text(encoding="utf-8")]
    assert stale == []


def test_non_sqlite_url_is_refused():
    with pytest.raises(Exception):
        SqlVerificationStore("postgresql://synthetic/none")


# --- E1 behaviour through the SQL store -----------------------------------------------------------


def test_confirm_persists_every_table_and_survives_restart(env):
    svc, reader, store, intents, clock, db = env
    reader.script[MEMO] = [res("unmined", clock)]
    assert svc.recheck("synthetic-intent-1", "operator").state is VState.PENDING
    clock.advance(seconds=1)
    reader.script[MEMO] = [res("ok", clock)]
    out = svc.recheck("synthetic-intent-1", "operator")
    assert out.state is VState.CONFIRMED and out.outcome == "applied"
    before = svc.record("synthetic-intent-1")
    store.dispose()

    restarted = make_store(db, clock=clock)  # a new process: state AND claims survive (E2.3.1)
    rec = restarted.records["synthetic-intent-1"]
    assert rec == before
    assert rec.state is VState.CONFIRMED and rec.confirmation_method == "wallet_verified"
    assert rec.claimed_identity == (SYNTHETIC_TXID, 4, 0) and rec.last_result.reason == "ok"
    assert [a.outcome for a in restarted.attempts.values()] == ["applied", "applied"]
    assert [(e.from_state, e.to_state) for e in restarted.audit] == [
        ("awaiting_payment", "pending"), ("pending", "confirmed")]
    assert restarted.claims == {(SYNTHETIC_TXID, 4, 0): "synthetic-intent-1"}  # persisted since 0003
    # row_revision moves on every write (insert, finish, start, finish); version only on results.
    assert rows(db, "SELECT row_revision, version FROM donation_verifications") == [(3, 2)]
    restarted.dispose()


def test_review_and_stale_paths_match_e1(env):
    svc, reader, store, _, clock, db = env
    to_review(svc, reader, clock, "underpaid")
    rec = svc.record("synthetic-intent-1")
    assert rec.review_reason == "underpaid" and rec.auto_paused is True
    reader.script[MEMO] = [res("ok", T0 - timedelta(minutes=5))]  # older than the last result
    assert svc.recheck("synthetic-intent-1", "operator").outcome == "stale_discarded"
    assert svc.record("synthetic-intent-1").state is VState.REVIEW
    assert rows(db, "SELECT outcome FROM verification_attempts ORDER BY started_at") == [
        ("applied",), ("stale_discarded",)]


def test_lease_expiry_marks_old_attempt_superseded_and_discards_its_late_result(env):
    svc, reader, store, _, clock, db = env
    newer = []

    def slow(req):
        clock.advance(seconds=31)  # lease expires; a second attempt starts and finishes first
        reader.script[MEMO] = [lambda r: res("unmined", clock)]
        newer.append(svc.recheck("synthetic-intent-1", "operator"))
        return res("ok", T0)

    reader.script[MEMO] = [slow]
    out = svc.recheck("synthetic-intent-1", "operator")
    assert newer[0].state is VState.PENDING and out.outcome == "stale_discarded"
    got = rows(db, "SELECT attempt_id, superseded_at IS NOT NULL, outcome FROM verification_attempts "
                   "ORDER BY started_at")
    assert got == [("attempt-0000", 1, "stale_discarded"), ("attempt-0001", 0, "applied")]
    assert svc.record("synthetic-intent-1").state is VState.PENDING and store.claims == {}


def test_concurrent_rechecks_call_reader_once(env):
    svc, reader, store, _, clock, db = env
    gate, started = threading.Event(), threading.Event()

    def slow(req):
        started.set()
        gate.wait(5)
        return res("ok", clock)

    reader.script[MEMO] = [slow]
    outs, errors = [], []

    def go():
        try:
            outs.append(svc.recheck("synthetic-intent-1", "donor"))
        except Exception as exc:  # pragma: no cover - reported by the assertion below
            errors.append(exc)

    first = threading.Thread(target=go)
    first.start()
    assert started.wait(5)
    others = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in others]
    [t.join() for t in others]
    gate.set()
    first.join()
    assert errors == []
    assert len(reader.calls) == 1 and counts(db)["verification_attempts"] == 1
    assert sorted(o.outcome for o in outs) == ["applied"] + ["in_progress"] * 6


def test_concurrent_confirmations_of_one_output_claim_once(env):
    svc, reader, store, intents, clock, db = env
    ids = [f"race-{i}" for i in range(6)]
    for i, iid in enumerate(ids):
        intents.add(intent(iid=iid, ref=f"SYNTHRACE{i:03d}"))
        reader.script[reference_memo(f"SYNTHRACE{i:03d}")] = [res("ok", clock)]
    barrier = threading.Barrier(len(ids))

    def go(iid):
        barrier.wait()
        svc.recheck(iid, "operator")

    threads = [threading.Thread(target=go, args=(i,)) for i in ids]
    [t.start() for t in threads]
    [t.join() for t in threads]
    states = [svc.record(i).state for i in ids]
    assert states.count(VState.CONFIRMED) == 1 and states.count(VState.REVIEW) == 5
    assert len(store.claims) == 1


def test_clock_expiry_persists(env):
    svc, _, store, _, clock, db = env
    clock.advance(minutes=61)
    assert svc.expire_if_due("synthetic-intent-1").state is VState.EXPIRED
    assert rows(db, "SELECT state, version FROM donation_verifications") == [("expired", 1)]
    assert rows(db, "SELECT actor, reason FROM verification_events") == [("clock", "intent_expired")]


# --- operator review: acceptance prohibited, decline persistent and idempotent ---------------------


def _refused_without_trace(svc, store, db, error, key, out):
    before = counts(db), rows(db, "SELECT * FROM donation_verifications")
    with pytest.raises(error):
        svc.resolve_review("synthetic-intent-1", accept=True, expected_version=out.version, idempotency_key=key)
    # No state change, no claim, no event, no idempotency row.
    assert (counts(db), rows(db, "SELECT * FROM donation_verifications")) == before
    assert store.claims == {}
    rec = svc.record("synthetic-intent-1")
    assert rec.state is VState.REVIEW and rec.claimed_identity is None and rec.confirmation_method is None
    assert not any(e.to_state == "confirmed" for e in store.audit)
    # The key was not consumed: the same key can still carry a (permitted) decline.
    done = svc.resolve_review("synthetic-intent-1", accept=False, expected_version=out.version, idempotency_key=key)
    assert done.state is VState.EXPIRED
    assert rows(db, "SELECT key_hash, accept FROM verification_operator_requests") == [(idempotency_key_hash(key), 0)]


def test_operator_acceptance_is_refused_explicitly_and_writes_nothing(env):
    svc, reader, store, _, clock, db = env
    out = to_review(svc, reader, clock, "underpaid")
    assert svc.record("synthetic-intent-1").seen_identity == (SYNTHETIC_TXID, 4, 0)  # a valid identity
    _refused_without_trace(svc, store, db, OutputClaimsUnavailable, KEY_A, out)


def test_identity_less_acceptance_is_refused_and_writes_nothing(env):
    svc, reader, store, _, clock, db = env
    out = to_review(svc, reader, clock, "multiple_outputs_carry_reference")
    assert svc.record("synthetic-intent-1").seen_identity is None
    _refused_without_trace(svc, store, db, OutputIdentityRequired, KEY_A, out)


def test_ambiguous_identity_acceptance_is_refused_and_writes_nothing(env):
    svc, reader, store, _, clock, db = env
    reader.script[MEMO] = [res("unmined", clock)]
    svc.recheck("synthetic-intent-1", "operator")
    clock.advance(seconds=1)
    reader.script[MEMO] = [res("unmined", clock, output_index=1)]  # a different output now
    out = svc.recheck("synthetic-intent-1", "operator")
    clock.advance(seconds=1)
    assert out.state is VState.REVIEW and svc.record("synthetic-intent-1").review_reason == "payment_identity_changed"
    _refused_without_trace(svc, store, db, OutputIdentityRequired, KEY_A, out)


def test_acceptance_of_an_output_claimed_elsewhere_is_refused(env):
    svc, reader, store, intents, clock, db = env
    intents.add(intent(iid="synthetic-intent-2", ref="SYNTH0000002"))
    reader.script[MEMO] = [res("ok", clock)]
    reader.script[reference_memo("SYNTH0000002")] = [res("ok", clock)]  # same synthetic identity
    assert svc.recheck("synthetic-intent-1", "operator").state is VState.CONFIRMED
    out = svc.recheck("synthetic-intent-2", "operator")
    assert out.state is VState.REVIEW
    with pytest.raises(OutputClaimsUnavailable):
        svc.resolve_review("synthetic-intent-2", accept=True, expected_version=out.version, idempotency_key=KEY_A)
    assert svc.record("synthetic-intent-2").state is VState.REVIEW
    assert store.claims == {(SYNTHETIC_TXID, 4, 0): "synthetic-intent-1"}
    assert counts(db)["verification_operator_requests"] == 0


def test_store_refuses_review_to_confirmed_even_if_the_service_check_is_bypassed(env):
    svc, reader, store, _, clock, db = env
    to_review(svc, reader, clock, "underpaid")
    assert OperatorAcceptanceUnavailable is OutputClaimsUnavailable
    before = counts(db), rows(db, "SELECT * FROM donation_verifications")
    with pytest.raises(OutputClaimsUnavailable):
        with store.transaction() as st:
            rec = st.records["synthetic-intent-1"]
            rec.state, rec.confirmation_method = VState.CONFIRMED, "operator_reviewed"
    assert (counts(db), rows(db, "SELECT * FROM donation_verifications")) == before


def test_store_refuses_to_hash_an_invalid_key(env):
    _, _, store, _, _, _ = env
    for bad in ("", "short", "A" * 43, "a" * 64):
        with pytest.raises(InvalidStoreValue):
            idempotency_key_hash(bad)


def test_decline_is_idempotent_and_stores_only_the_key_hash(env):
    svc, reader, _, _, clock, db = env
    out = to_review(svc, reader, clock)
    first = svc.resolve_review("synthetic-intent-1", accept=False, expected_version=out.version,
                               idempotency_key=KEY_A)
    again = svc.resolve_review("synthetic-intent-1", accept=False, expected_version=out.version,
                               idempotency_key=KEY_A)
    assert first == again and first.state is VState.EXPIRED and first.outcome == "operator_resolved"
    with pytest.raises(IdempotencyConflict):
        svc.resolve_review("synthetic-intent-1", accept=True, expected_version=out.version,
                           idempotency_key=KEY_A)
    assert rows(db, "SELECT key_hash FROM verification_operator_requests") == [(idempotency_key_hash(KEY_A),)]
    assert KEY_A.encode() not in db.read_bytes()
    assert counts(db)["verification_events"] == 2  # review, then resolution; the retry added none


def test_concurrent_retries_of_one_decline_return_the_original_outcome(env):
    svc, reader, _, _, clock, db = env
    out = to_review(svc, reader, clock)
    barrier = threading.Barrier(6)
    results, errors = [], []

    def go():
        barrier.wait()
        try:
            results.append(svc.resolve_review("synthetic-intent-1", accept=False,
                                              expected_version=out.version, idempotency_key=KEY_B))
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == [] and len(results) == 6 and len(set(results)) == 1
    assert counts(db)["verification_operator_requests"] == 1
    assert rows(db, "SELECT count(*) FROM verification_events WHERE actor = 'operator'") == [(1,)]


# --- atomicity, compare-and-set, busy mapping, validation -----------------------------------------


def test_row_revision_mismatch_rolls_back_everything(env):
    svc, reader, store, _, clock, db = env
    to_review(svc, reader, clock)
    before = counts(db), rows(db, "SELECT * FROM donation_verifications")
    with pytest.raises(StoreConflict):
        with store.transaction() as st:
            rec = st.records["synthetic-intent-1"]
            # Simulate a writer that bypassed the lock: the row changes after it was loaded.
            st._conn.exec_driver_sql("UPDATE donation_verifications SET row_revision = row_revision + 7")
            rec.auto_paused = False  # a valid change, so only the compare-and-set can refuse it
            st.audit.append(AuditEntry(clock(), "operator", "verification.review_resolved",
                                       "synthetic-intent-1", "review", "review", None))
    assert (counts(db), rows(db, "SELECT * FROM donation_verifications")) == before


def test_store_conflict_is_reported_as_busy():
    assert issubclass(StoreConflict, VerificationBusy) and StoreConflict.code == "verification_busy"


def test_locked_database_maps_to_verification_busy_and_writes_nothing(env):
    svc, reader, _, _, clock, db = env
    fast = make_store(db, busy_timeout_ms=50, clock=clock)
    blocker = sqlite3.connect(db, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        svc_fast = VerificationService(reader=reader, intents=svc.intents, store=fast, clock=clock,
                                       config=ServiceConfig(enabled=True))
        reader.script[MEMO] = [res("ok", clock)]
        with pytest.raises(VerificationBusy) as err:
            svc_fast.recheck("synthetic-intent-1", "operator")
        assert err.value.code == "verification_busy"
        assert reader.calls == []  # refused before the reader was called
    finally:
        blocker.rollback()
        blocker.close()
        fast.dispose()
    assert counts(db) == dict.fromkeys(VERIFICATION_TABLES, 0)


def test_transactions_begin_immediate(env):
    _, _, store, _, _, db = env
    with store.transaction() as st:
        assert st._conn.connection.dbapi_connection.in_transaction
        other = sqlite3.connect(db, timeout=0.05, isolation_level=None)
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("BEGIN IMMEDIATE")  # the write lock is held from the start
        finally:
            other.close()


@pytest.mark.parametrize("field, bad", [
    ("review_reason", "free text with a memo in it"),
    ("confirmation_method", "manual"),
    ("seen_identity", ("Z" * 64, 4, 0)),
    ("seen_identity", ("ab" * 32, 3, 0)),
    ("next_check_after", T0.replace(tzinfo=None)),
    ("in_flight_attempt_id", "has spaces in it"),
])
def test_invalid_record_values_are_refused_before_writing(env, field, bad):
    svc, reader, store, _, clock, db = env
    to_review(svc, reader, clock)
    before = rows(db, "SELECT * FROM donation_verifications")
    with pytest.raises(InvalidStoreValue):
        with store.transaction() as st:
            setattr(st.records["synthetic-intent-1"], field, bad)
    assert rows(db, "SELECT * FROM donation_verifications") == before


@pytest.mark.parametrize("entry", [
    dict(actor="donor"),
    dict(action="verification.whatever"),
    dict(reason="not a registered code"),
    dict(to_state="refunded"),
])
def test_invalid_events_are_refused(env, entry):
    svc, reader, store, _, clock, db = env
    to_review(svc, reader, clock)
    base = dict(at=clock(), actor="verifier", action="verification.transition",
                intent_id="synthetic-intent-1", from_state="review", to_state="review", reason=None)
    with pytest.raises((InvalidStoreValue, ValueError)):
        with store.transaction() as st:
            st.audit.append(AuditEntry(**{**base, **entry}))
    assert counts(db)["verification_events"] == 1


def test_attempt_with_unknown_service_code_is_refused(env):
    svc, reader, store, _, clock, db = env
    from app.services.verification.contract import Retry
    from app.services.verification.store import Attempt
    to_review(svc, reader, clock)
    with pytest.raises(InvalidStoreValue):
        with store.transaction() as st:
            st.attempts["attempt-x"] = Attempt("attempt-x", "synthetic-intent-1", "operator", clock(), 1,
                                               finished_at=clock(), outcome="reader_error",
                                               reason="something_new", retry=Retry.LATER)
    assert counts(db)["verification_attempts"] == 1


def test_records_are_never_replaced(env):
    svc, reader, store, _, clock, _ = env
    to_review(svc, reader, clock)
    from app.services.verification.store import VerificationRecord
    with pytest.raises(InvalidStoreValue):
        with store.transaction() as st:
            st.records["synthetic-intent-1"] = VerificationRecord("synthetic-intent-1", VState.AWAITING_PAYMENT)


def test_exception_inside_transaction_discards_writes_and_staged_claims(env):
    svc, reader, store, _, clock, db = env
    with pytest.raises(RuntimeError):
        with store.transaction() as st:
            assert st.claim((SYNTHETIC_TXID, 4, 0), "synthetic-intent-1")
            from app.services.verification.store import VerificationRecord
            st.records["synthetic-intent-1"] = VerificationRecord("synthetic-intent-1", VState.AWAITING_PAYMENT)
            raise RuntimeError("synthetic failure")
    assert counts(db) == dict.fromkeys(VERIFICATION_TABLES, 0) and store.claims == {}


def test_failure_during_flush_rolls_back_earlier_statements(env, monkeypatch):
    svc, reader, store, _, clock, db = env
    import app.services.verification.sql_store as mod
    real = mod.SqlUnitOfWork.flush

    def failing_flush(self):
        real(self)  # every statement executed...
        raise OSError("synthetic fault after flush, before commit")

    monkeypatch.setattr(mod.SqlUnitOfWork, "flush", failing_flush)
    reader.script[MEMO] = [res("ok", clock)]
    with pytest.raises(OSError):
        svc.recheck("synthetic-intent-1", "operator")
    assert counts(db) == dict.fromkeys(VERIFICATION_TABLES, 0) and store.claims == {}


def test_legacy_intent_rows_are_never_written(env):
    svc, reader, _, _, clock, db = env
    before = rows(db, "SELECT * FROM donation_intents")
    reader.script[MEMO] = [res("ok", clock)]
    svc.recheck("synthetic-intent-1", "operator")
    clock.advance(minutes=90)
    svc.expire_if_due("synthetic-intent-1")
    assert rows(db, "SELECT * FROM donation_intents") == before


def test_created_height_cannot_change_once_set(env):
    svc, reader, _, _, clock, db = env
    to_review(svc, reader, clock)
    conn = sqlite3.connect(db)
    try:
        conn.execute("UPDATE donation_verifications SET created_height = 4800000")
        conn.commit()
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute("UPDATE donation_verifications SET created_height = 4800001")
    finally:
        conn.close()
