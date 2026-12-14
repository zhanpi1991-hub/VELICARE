"""Whole-flow reliability of E2.2 persistent verification state.

Every test uses its own temporary synthetic SQLite database (a copy of a template migrated to head),
a fake reader, a deterministic clock and synthetic intents. "Restart" means discarding every
service, store and engine and building new ones on the same
database file; "crash" means an exception that is not an `Exception` (it escapes the service the way
a killed process would stop it), raised at a chosen point. Nothing here involves a wallet, key,
address, real transaction, network or the demo database. Real-wallet and real-Zcash behaviour is
NOT verified by these tests.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import timedelta

import pytest

import app.services.verification.sql_store as sql_store_mod
from app.services.verification.intents import reference_memo
from app.services.verification.reader import SYNTHETIC_TXID, FakeReader
from app.services.verification.service import (
    IdempotencyConflict,
    ServiceConfig,
    VerificationBusy,
    VerificationError,
    VerificationService,
)
from app.services.verification.state import VState
from tests.test_verification_service import MEMO, T0, Clock, intent, res
from tests.verification_sql import (  # noqa: F401
    SqlBackedIntents,
    counts,
    fresh_key,
    make_sql_store,
    rows,
    sql_db,
    template_db,
)

IID = "synthetic-intent-1"


class SimulatedCrash(BaseException):
    """Stands in for the process dying: not an Exception, so nothing in the service catches it."""


_INTENTS: dict = {}


class Process:
    """One running backend: its own engine, store and service (claims live in the database). The
    synthetic intents (rows in donation_intents) are created once per database and outlive every
    "process", like any persisted intent."""

    def __init__(self, db, clock, reader=None, intents=None, **store_kw):
        self.reader = reader or FakeReader()
        self.store = make_sql_store(db, clock=clock, **store_kw)
        if intents is None:
            intents = _INTENTS.get(db) or _INTENTS.setdefault(db, SqlBackedIntents(db, [intent()]))
        self.intents = intents
        self.svc = VerificationService(reader=self.reader, intents=self.intents, store=self.store, clock=clock,
                                       config=ServiceConfig(enabled=True))

    def stop(self):
        self.store.dispose()


def check_invariants(db):
    """No lost or duplicated audit events, a consistent event chain per intent, and no orphaned
    running attempt."""
    events = rows(db, "SELECT intent_id, actor, from_state, to_state FROM verification_events ORDER BY id")
    changing = rows(db, "SELECT intent_id, transition_from, transition_to FROM verification_attempts "
                        "WHERE transition_from IS NOT NULL")
    assert sorted((i, f, t) for i, a, f, t in events if a == "verifier") == sorted(changing)
    for intent_id, state, method, claimed in rows(db, "SELECT intent_id, state, confirmation_method, claimed_txid "
                                                      "FROM donation_verifications"):
        prev = "awaiting_payment"
        for i, _a, f, t in events:
            if i == intent_id:
                assert f == prev, "event chain broken"
                prev = t
        assert prev == state, "record state differs from its event history"
        assert (method is not None) == (state == "confirmed") and (claimed is not None) == (state == "confirmed")
    for attempt_id, intent_id in rows(db, "SELECT attempt_id, intent_id FROM verification_attempts "
                                          "WHERE finished_at IS NULL AND superseded_at IS NULL"):
        assert rows(db, "SELECT in_flight_attempt_id FROM donation_verifications WHERE intent_id = ?",
                    intent_id) == [(attempt_id,)], "a running attempt nobody owns"


def snapshot(db):
    return {t: rows(db, f'SELECT * FROM "{t}" ORDER BY 1') for t in
            ("donation_verifications", "verification_attempts", "verification_events", "verification_operator_requests")}


@pytest.fixture
def clock():
    return Clock()


# --- 1, 7: persistence across restarts, repeated requests -----------------------------------------


def test_state_survives_service_restarts_and_repeats_change_nothing(sql_db, clock):
    p = Process(sql_db, clock)
    p.reader.script[MEMO] = [res("unmined", clock)]
    assert p.svc.recheck(IID, "operator").state is VState.PENDING
    p.stop()

    clock.advance(seconds=40)
    p = Process(sql_db, clock)  # restart 1
    assert p.svc.record(IID).state is VState.PENDING and p.svc.record(IID).seen_identity == (SYNTHETIC_TXID, 4, 0)
    p.reader.script[MEMO] = [lambda r: res("ok", clock)]
    out = p.svc.recheck(IID, "operator")
    assert out.state is VState.CONFIRMED
    p.stop()

    p = Process(sql_db, clock)  # restart 2
    events = rows(sql_db, "SELECT * FROM verification_events")
    for _ in range(3):
        clock.advance(seconds=20)
        p.reader.script[MEMO] = [lambda r: res("ok", clock)]
        assert p.svc.recheck(IID, "operator").outcome == "no_change"
    assert p.svc.recheck(IID, "donor").outcome == "cooldown"
    assert rows(sql_db, "SELECT * FROM verification_events") == events
    assert p.svc.record(IID).state is VState.CONFIRMED
    check_invariants(sql_db)
    p.stop()


def test_state_survives_an_application_restart(client_factory):
    """Through the real HTTP route, the real app startup (ensure_schema) and SqlIntentSource."""
    from datetime import UTC, datetime

    from app.db import session_factory
    from app.models import DonationIntent
    from app.services.verification.intents import WALLET_VERIFIED_MODE, SqlIntentSource, register_wallet_verified_intent

    def inject(c, reader):
        store = make_sql_store_url(c.app.state.settings.database_url)
        c.app.state.verification_service = VerificationService(
            reader=reader, intents=SqlIntentSource(session_factory()), store=store, config=ServiceConfig(enabled=True))
        return store

    with client_factory(wallet_verification_enabled=True) as c:
        created = c.post("/api/donations/intents", json={"campaign_id": "demo-steppe-water", "amount_zat": 1000,
                                                          "mode": "testnet_manual"}).json()
        with session_factory()() as db:  # no API path creates this mode; synthetic setup only
            row = db.get(DonationIntent, created["id"])
            row.mode, row.expires_at = WALLET_VERIFIED_MODE, datetime.now(UTC) + timedelta(hours=1)
            register_wallet_verified_intent(db, created["id"], observed_tip_height=4_800_010, now=datetime.now(UTC))
            db.commit()
        reader = FakeReader()
        reader.script[reference_memo(created["reference"])] = [lambda r: res("unmined", datetime.now(UTC))]
        store = inject(c, reader)
        r = c.post(f"/api/donations/intents/{created['id']}/verification/recheck",
                   headers={"X-Receipt-Token": created["receipt_token"]})
        assert r.status_code == 200 and r.json()["verification_state"] == "pending"
        assert reader.calls[0].created_height == 4_800_000
        store.dispose()

    with client_factory(wallet_verification_enabled=True) as c:  # the application restarts
        assert c.app.state.verification_service is None  # nothing is wired automatically
        reader = FakeReader()
        store = inject(c, reader)
        try:
            rec = c.app.state.verification_service.record(created["id"])
            assert rec.state is VState.PENDING and rec.last_result.reason == "unmined"
            # the legacy column is still untouched
            assert c.get(f"/api/donations/intents/{created['id']}").json()["status"] == "awaiting_payment"
        finally:
            store.dispose()


def make_sql_store_url(database_url):
    from pathlib import Path
    return make_sql_store(Path(database_url.removeprefix("sqlite:///")))


# --- 2, 4: crash before commit; interrupted, running and superseded attempts ----------------------


def test_crash_while_the_reader_runs_leaves_a_recoverable_in_flight_attempt(sql_db, clock):
    p = Process(sql_db, clock)

    def die(req):
        raise SimulatedCrash()

    p.reader.script[MEMO] = [die]
    with pytest.raises(SimulatedCrash):
        p.svc.recheck(IID, "operator")
    p.stop()

    p = Process(sql_db, clock)  # restart
    rec = p.svc.record(IID)
    assert rec.state is VState.AWAITING_PAYMENT and rec.in_flight_attempt_id is not None
    stuck = rec.in_flight_attempt_id
    assert p.svc.recheck(IID, "operator").outcome == "in_progress"  # inside the 30 s lease
    clock.advance(seconds=31)
    p.reader.script[MEMO] = [lambda r: res("ok", clock)]
    assert p.svc.recheck(IID, "operator").state is VState.CONFIRMED  # recovered by a new attempt
    assert rows(sql_db, "SELECT finished_at IS NULL, superseded_at IS NOT NULL FROM verification_attempts "
                        "WHERE attempt_id = ?", stuck) == [(1, 1)]  # interrupted: superseded, never finished
    check_invariants(sql_db)
    p.stop()


def test_crash_after_flush_before_commit_applies_nothing(sql_db, clock, monkeypatch):
    p = Process(sql_db, clock)
    p.reader.script[MEMO] = [res("unmined", clock)]
    p.svc.recheck(IID, "operator")
    clock.advance(seconds=40)
    before = snapshot(sql_db)
    real = sql_store_mod.SqlUnitOfWork.flush
    calls = {"n": 0}

    def flush_then_die(self):
        real(self)
        calls["n"] += 1
        if calls["n"] == 2:  # the transaction that applies the reader's result
            raise SimulatedCrash()

    monkeypatch.setattr(sql_store_mod.SqlUnitOfWork, "flush", flush_then_die)
    p.reader.script[MEMO] = [lambda r: res("ok", clock)]
    with pytest.raises(SimulatedCrash):
        p.svc.recheck(IID, "operator")
    monkeypatch.setattr(sql_store_mod.SqlUnitOfWork, "flush", real)
    after = snapshot(sql_db)
    # only the first transaction (attempt start) committed; the result, claim and event did not
    assert after["verification_events"] == before["verification_events"]
    assert p.store.claims == {}
    p.stop()

    p = Process(sql_db, clock)  # restart: not confirmed; recovers after the lease
    assert p.svc.record(IID).state is VState.PENDING
    clock.advance(seconds=31)
    p.reader.script[MEMO] = [lambda r: res("ok", clock)]
    assert p.svc.recheck(IID, "operator").state is VState.CONFIRMED
    check_invariants(sql_db)
    p.stop()


# --- 3: committed, but the caller never received the answer --------------------------------------


@contextmanager
def lose_reply_after_commit(store):
    real = store.transaction
    armed = {"on": True}

    @contextmanager
    def transaction():
        with real() as st:
            yield st
        if armed["on"]:  # COMMIT has happened; the reply is lost on its way back
            armed["on"] = False
            raise ConnectionResetError("synthetic: reply lost after commit")

    store.transaction = transaction
    try:
        yield
    finally:
        store.transaction = real


def test_operator_retry_after_a_lost_reply_returns_the_stored_outcome(sql_db, clock):
    p = Process(sql_db, clock)
    p.reader.script[MEMO] = [res("underpaid", clock)]
    v = p.svc.recheck(IID, "operator").version
    key = fresh_key()
    with lose_reply_after_commit(p.store), pytest.raises(ConnectionResetError):
        p.svc.resolve_review(IID, accept=False, expected_version=v, idempotency_key=key)
    p.stop()

    p = Process(sql_db, clock)  # the operator retries, even after a restart
    out = p.svc.resolve_review(IID, accept=False, expected_version=v, idempotency_key=key)
    assert out.state is VState.EXPIRED and out.outcome == "operator_resolved"
    assert out == p.svc.resolve_review(IID, accept=False, expected_version=v, idempotency_key=key)
    with pytest.raises(IdempotencyConflict):
        p.svc.resolve_review(IID, accept=False, expected_version=v + 5, idempotency_key=key)
    assert counts(sql_db)["verification_operator_requests"] == 1
    assert rows(sql_db, "SELECT count(*) FROM verification_events WHERE actor = 'operator'") == [(1,)]
    check_invariants(sql_db)
    p.stop()


def test_recheck_retry_after_a_lost_reply_does_not_duplicate_the_transition(sql_db, clock):
    p = Process(sql_db, clock)
    p.reader.script[MEMO] = [res("ok", clock), lambda r: res("ok", clock)]
    real = p.store.transaction
    n = {"tx": 0}

    @contextmanager
    def second_reply_lost():
        with real() as st:
            yield st
        n["tx"] += 1
        if n["tx"] == 2:
            raise ConnectionResetError("synthetic")

    p.store.transaction = second_reply_lost
    with pytest.raises(ConnectionResetError):
        p.svc.recheck(IID, "operator")
    p.store.transaction = real
    assert p.svc.record(IID).state is VState.CONFIRMED  # it did commit
    clock.advance(seconds=1)
    assert p.svc.recheck(IID, "operator").outcome == "no_change"  # the retry
    assert rows(sql_db, "SELECT count(*) FROM verification_events WHERE to_state = 'confirmed'") == [(1,)]
    check_invariants(sql_db)
    p.stop()


# --- 5: concurrent retries with one key, from two processes ---------------------------------------


def test_two_processes_racing_with_one_key_produce_one_outcome(sql_db, clock):
    a = Process(sql_db, clock)
    a.reader.script[MEMO] = [res("underpaid", clock)]
    v = a.svc.recheck(IID, "operator").version
    b = Process(sql_db, clock, intents=a.intents)
    key, barrier, results, errors = fresh_key(), threading.Barrier(8), [], []

    def go(svc):
        barrier.wait()
        try:
            results.append(svc.resolve_review(IID, accept=False, expected_version=v, idempotency_key=key))
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=go, args=((a if i % 2 else b).svc,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == [] and len(set(results)) == 1 and len(results) == 8
    assert counts(sql_db)["verification_operator_requests"] == 1
    assert rows(sql_db, "SELECT count(*) FROM verification_events WHERE actor = 'operator'") == [(1,)]
    check_invariants(sql_db)
    a.stop()
    b.stop()


# --- 6: a stale reply from another process after a newer attempt ---------------------------------


def test_stale_reply_from_another_process_is_discarded(sql_db, clock):
    a = Process(sql_db, clock)
    b = Process(sql_db, clock, intents=a.intents)
    newer = []

    def slow(req):
        clock.advance(seconds=31)  # A's lease expires; process B starts and finishes a newer attempt
        b.reader.script[MEMO] = [lambda r: res("unmined", clock)]
        newer.append(b.svc.recheck(IID, "operator"))
        return res("ok", T0)  # A's reply describes an older snapshot

    a.reader.script[MEMO] = [slow]
    out = a.svc.recheck(IID, "operator")
    assert newer[0].state is VState.PENDING and out.outcome == "stale_discarded"
    assert b.svc.record(IID).state is VState.PENDING
    assert a.store.claims == {} and b.store.claims == {}
    assert rows(sql_db, "SELECT outcome, superseded_at IS NOT NULL FROM verification_attempts ORDER BY started_at") == [
        ("stale_discarded", 1), ("applied", 0)]
    check_invariants(sql_db)
    a.stop()
    b.stop()


# --- 8: events and operator requests survive restart, prune and a refused downgrade ---------------


def test_history_survives_restart_prune_and_refused_downgrade(sql_db, clock):
    from app import migrations as m
    from app.services.verification import retention

    p = Process(sql_db, clock)
    p.reader.script[MEMO] = [res("underpaid", clock)]
    v = p.svc.recheck(IID, "operator").version
    p.svc.resolve_review(IID, accept=False, expected_version=v, idempotency_key=fresh_key())
    p.stop()
    kept = snapshot(sql_db)
    url = f"sqlite:///{sql_db.as_posix()}"
    later = T0 + timedelta(days=400)
    sel = retention.select_prunable(url, now=later)
    assert sel.attempt_ids == ()  # the only attempt changed state: kept for life
    with pytest.raises(m.SchemaError):
        m.downgrade_database(url, m.BASELINE_REVISION, confirm=True)
    p = Process(sql_db, clock)
    assert snapshot(sql_db) == kept and p.svc.record(IID).state is VState.EXPIRED
    check_invariants(sql_db)
    p.stop()


# --- 9: no accidental confirmation after restart or recovery --------------------------------------


def test_review_survives_restart_and_results_cannot_confirm_it(sql_db, clock):
    p = Process(sql_db, clock)
    p.reader.script[MEMO] = [res("underpaid", clock)]
    p.svc.recheck(IID, "operator")
    p.stop()
    p = Process(sql_db, clock)
    clock.advance(seconds=5)
    p.reader.script[MEMO] = [lambda r: res("ok", clock)]
    assert p.svc.recheck(IID, "operator").state is VState.REVIEW
    assert p.svc.record(IID).confirmation_method is None and p.store.claims == {}
    check_invariants(sql_db)
    p.stop()


def test_stale_confirming_reply_after_restart_is_discarded(sql_db, clock):
    p = Process(sql_db, clock)
    p.reader.script[MEMO] = [res("unmined", clock)]
    p.svc.recheck(IID, "operator")
    p.stop()
    p = Process(sql_db, clock)
    p.reader.script[MEMO] = [res("ok", T0 - timedelta(minutes=10))]  # older than what is stored
    assert p.svc.recheck(IID, "operator").outcome == "stale_discarded"
    assert p.svc.record(IID).state is VState.PENDING
    check_invariants(sql_db)
    p.stop()


def test_store_construction_needs_no_claim_registry(sql_db):
    """E2.2 refused a volatile registry here; since E2.3.2 there is none to pass."""
    from app.services.verification.sql_store import SqlVerificationStore

    store = SqlVerificationStore(f"sqlite:///{sql_db.as_posix()}")
    try:
        assert store.persistent is True and store.claims == {}
    finally:
        store.dispose()
    with pytest.raises(TypeError):
        SqlVerificationStore(f"sqlite:///{sql_db.as_posix()}", allow_volatile_claims=True)


def test_one_output_cannot_confirm_a_second_intent_after_restart(sql_db, clock):
    """Was a strict expected failure in E2.2 (volatile claims). Since 0003 the claim is a database
    row read under the write lock, so a restart cannot forget it."""
    p = Process(sql_db, clock)
    p.intents.add(intent(iid="synthetic-intent-2", ref="SYNTH0000002"))
    p.reader.script[MEMO] = [res("ok", clock)]
    assert p.svc.recheck(IID, "operator").state is VState.CONFIRMED
    p.stop()
    p = Process(sql_db, clock, intents=p.intents)
    p.reader.script[reference_memo("SYNTH0000002")] = [res("ok", clock)]  # the same synthetic output
    try:
        out = p.svc.recheck("synthetic-intent-2", "operator")
        assert out.state is VState.REVIEW and p.svc.record("synthetic-intent-2").review_reason == "output_already_claimed"
        assert rows(sql_db, "SELECT intent_id FROM verification_output_claims") == [(IID,)]
        assert p.svc.record("synthetic-intent-2").claimed_identity is None
    finally:
        p.stop()


# --- 11: atomicity of state, attempt, claim and event ----------------------------------------------


class FailingConnection:
    def __init__(self, conn, fail_at):
        self._conn, self._fail_at, self.n = conn, fail_at, 0

    def execute(self, *a, **k):
        self.n += 1
        if self.n == self._fail_at:
            raise RuntimeError(f"synthetic failure at statement {self.n}")
        return self._conn.execute(*a, **k)

    def __getattr__(self, name):
        return getattr(self._conn, name)


@pytest.mark.parametrize("fail_at", [1, 2, 3, 4])
def test_a_failure_at_any_statement_of_the_confirming_transaction_changes_nothing(sql_db, clock, monkeypatch, fail_at):
    p = Process(sql_db, clock)
    p.reader.script[MEMO] = [res("unmined", clock)]
    p.svc.recheck(IID, "operator")
    clock.advance(seconds=40)
    p.reader.script[MEMO] = [lambda r: res("ok", clock)]
    real = sql_store_mod.SqlUnitOfWork.flush
    seen = {"tx": 0, "statements": None}

    def faulty(self):
        seen["tx"] += 1
        if seen["tx"] == 2:  # the confirming transaction (since 0003): attempt update, claim insert,
            # record update, event insert
            self._conn = FailingConnection(self._conn, fail_at)
        real(self)

    before_events = rows(sql_db, "SELECT * FROM verification_events")
    monkeypatch.setattr(sql_store_mod.SqlUnitOfWork, "flush", faulty)
    with pytest.raises(RuntimeError, match="synthetic failure"):
        p.svc.recheck(IID, "operator")
    monkeypatch.setattr(sql_store_mod.SqlUnitOfWork, "flush", real)
    rec = p.svc.record(IID)
    assert rec.state is VState.PENDING and rec.claimed_identity is None and p.store.claims == {}
    assert rows(sql_db, "SELECT count(*) FROM verification_output_claims") == [(0,)]  # no partial claim
    assert rows(sql_db, "SELECT * FROM verification_events") == before_events
    assert rows(sql_db, "SELECT count(*) FROM verification_attempts WHERE outcome = 'applied'") == [(1,)]
    # and it recovers cleanly
    clock.advance(seconds=31)
    p.reader.script[MEMO] = [lambda r: res("ok", clock)]
    assert p.svc.recheck(IID, "operator").state is VState.CONFIRMED
    check_invariants(sql_db)
    p.stop()


def test_the_confirming_transaction_has_exactly_four_statements(sql_db, clock, monkeypatch):
    """Guards the parametrisation above: if the flush grows, the atomicity test must grow too."""
    p = Process(sql_db, clock)
    p.reader.script[MEMO] = [res("unmined", clock)]
    p.svc.recheck(IID, "operator")
    clock.advance(seconds=40)
    p.reader.script[MEMO] = [lambda r: res("ok", clock)]
    real = sql_store_mod.SqlUnitOfWork.flush
    counted = []

    def counting(self):
        self._conn = FailingConnection(self._conn, fail_at=0)
        real(self)
        counted.append(self._conn.n)

    monkeypatch.setattr(sql_store_mod.SqlUnitOfWork, "flush", counting)
    p.svc.recheck(IID, "operator")
    assert counted[-1] == 4
    p.stop()


# --- 12: SQLite locked or unavailable --------------------------------------------------------------


def test_lock_while_applying_the_result_is_busy_and_recovers(sql_db, clock):
    import sqlite3

    p = Process(sql_db, clock, busy_timeout_ms=50)
    blocker = {}

    def reply_then_lock(req):
        conn = sqlite3.connect(sql_db, isolation_level=None)
        conn.execute("BEGIN IMMEDIATE")  # another writer holds the lock when the result arrives
        blocker["conn"] = conn
        return res("ok", clock)

    p.reader.script[MEMO] = [reply_then_lock]
    with pytest.raises(VerificationBusy):
        p.svc.recheck(IID, "operator")
    blocker["conn"].rollback()
    blocker["conn"].close()
    rec = p.svc.record(IID)
    assert rec.state is VState.AWAITING_PAYMENT and rec.in_flight_attempt_id is not None
    assert rows(sql_db, "SELECT count(*) FROM verification_events") == [(0,)]
    clock.advance(seconds=31)
    p.reader.script[MEMO] = [lambda r: res("ok", clock)]
    assert p.svc.recheck(IID, "operator").state is VState.CONFIRMED
    check_invariants(sql_db)
    p.stop()


@pytest.mark.parametrize("kind", ["missing_folder", "not_a_database"])
def test_unavailable_database_fails_closed_with_a_typed_error(tmp_path, clock, kind):
    from app.services.verification.intents import InMemoryIntentSource

    if kind == "missing_folder":
        path = tmp_path / "no-such-folder" / "verification.db"
    else:
        path = tmp_path / "garbage.db"
        path.write_bytes(b"this is not an SQLite database" * 100)
    reader = FakeReader()
    store = make_sql_store(path, clock=clock)
    svc = VerificationService(reader=reader, intents=InMemoryIntentSource([intent()]), store=store, clock=clock,
                              config=ServiceConfig(enabled=True))
    try:
        with pytest.raises(VerificationError) as err:
            svc.recheck(IID, "operator")
        assert err.value.code == "verification_store_unavailable"
        assert str(tmp_path) not in str(err.value)  # no path in the error
        assert reader.calls == []
    finally:
        store.dispose()
