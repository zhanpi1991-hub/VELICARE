"""Child-process entry points for tests/test_output_claims_processes.py (Phase E2.3.1).

Each function runs in a SEPARATE OS process started with the `spawn` method, so it shares nothing
with the test process but the temporary database file. Synthetic intents, synthetic outputs and
the fake reader only. Every function refuses a database that is not a temporary test file.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing
from datetime import timedelta
from pathlib import Path

CRASH_EXIT = 137


def _guard(db: str) -> Path:
    path = Path(db).resolve()
    if ".data" in path.parts or path.name == "veilcare.db":
        raise SystemExit("refusing to touch a non-test database")
    return path


def _service(db: Path, iid: str, ref: str, *, clock):
    from app.services.verification.intents import InMemoryIntentSource, reference_memo
    from app.services.verification.reader import FakeReader
    from app.services.verification.service import ServiceConfig, VerificationService
    from tests.test_verification_service import intent, res
    from tests.verification_sql import make_sql_store

    reader = FakeReader()
    reader.script[reference_memo(ref)] = [lambda r: res("ok", clock)]  # the same synthetic output for all
    store = make_sql_store(db, clock=clock)
    svc = VerificationService(reader=reader, intents=InMemoryIntentSource([intent(iid=iid, ref=ref)]), store=store,
                              clock=clock, config=ServiceConfig(enabled=True))
    return svc, store


def _write(path: str, data: dict) -> None:
    Path(path).write_text(json.dumps(data), encoding="utf-8")


HOLD_S = 0.15  # how long each worker keeps the write lock inside each of its transactions


def race(db: str, iid: str, ref: str, ready: str, go: str, out: str) -> None:
    """Ready/go barrier, then confirm `iid` against the shared synthetic output.

    Before signalling ready the worker has imported everything, built its service and store, and
    completed one transaction on the shared file (so it is connected and the schema is loaded).
    After `go` it runs the real `recheck`. Instrumentation only, no behaviour change:
    * every `BEGIN IMMEDIATE` is timed: `wait` is how long this process waited for the write lock;
    * the lock is held `HOLD_S` inside each transaction (a sleep at the start of the real
      `flush`), so workers released together must queue behind each other;
    * `held` intervals [lock acquired, COMMIT issued] let the test check they never overlap."""
    import sqlalchemy as sa

    import app.services.verification.sql_store as sql_store
    from app.services.verification.service import VerificationBusy
    from tests.test_verification_service import Clock

    path = _guard(db)
    clock = Clock()
    svc, store = _service(path, iid, ref, clock=clock)
    store.attempts  # one transaction on the shared file before signalling ready
    txs: list[dict] = []

    @sa.event.listens_for(store._engine, "before_cursor_execute")
    def _before(conn, cursor, statement, *a):
        if statement == "BEGIN IMMEDIATE":
            txs.append({"requested_ns": time.time_ns(), "t0": time.perf_counter()})

    @sa.event.listens_for(store._engine, "after_cursor_execute")
    def _after(conn, cursor, statement, *a):
        if statement == "BEGIN IMMEDIATE":
            tx = txs[-1]
            tx["acquired_ns"], tx["wait_s"] = time.time_ns(), time.perf_counter() - tx.pop("t0")

    @sa.event.listens_for(store._engine, "commit")
    def _commit(conn):
        if txs and "acquired_ns" in txs[-1]:
            txs[-1]["released_ns"] = time.time_ns()  # COMMIT issued; the lock is gone right after

    real_flush = sql_store.SqlUnitOfWork.flush

    def holding_flush(self):
        time.sleep(HOLD_S)
        real_flush(self)

    sql_store.SqlUnitOfWork.flush = holding_flush
    Path(ready).write_text(str(time.time_ns()))  # when this worker became ready
    deadline = time.monotonic() + 120
    while not Path(go).exists():
        if time.monotonic() > deadline:
            raise SystemExit("start signal never came")
        time.sleep(0.001)
    released_ns = time.time_ns()
    try:
        outcome = svc.recheck(iid, "operator")
        result = {"state": outcome.state.value, "reason": svc.record(iid).review_reason}
    except VerificationBusy:
        result = {"state": "busy", "reason": None}
    finally:
        store.dispose()
    # svc.record() above ran one more (unheld) transaction; all are reported
    _write(out, {**result, "pid": os.getpid(), "released_ns": released_ns, "transactions": txs})


def crash_after_claim_insert(db: str, iid: str, ref: str) -> None:
    """Run the real confirming transaction and kill this process right after the claim INSERT,
    before the record update and COMMIT. `os._exit` skips every cleanup, like a killed process."""
    import app.services.verification.sql_store as sql_store
    from tests.test_verification_service import Clock

    path = _guard(db)
    real_flush = sql_store.SqlUnitOfWork.flush

    class DieAfterClaim:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, statement, *a, **k):
            result = self._conn.execute(statement, *a, **k)
            if str(statement).startswith("INSERT INTO verification_output_claims"):
                os._exit(CRASH_EXIT)
            return result

        def __getattr__(self, name):
            return getattr(self._conn, name)

    def flush(self):
        self._conn = DieAfterClaim(self._conn)
        real_flush(self)

    sql_store.SqlUnitOfWork.flush = flush
    clock = Clock()
    svc, _store = _service(path, iid, ref, clock=clock)
    svc.recheck(iid, "operator")
    raise SystemExit("the crash point was never reached")


def inspect(db: str, iid: str, out: str) -> None:
    """Open the database read-write (so SQLite can roll back a hot journal) and report its state."""
    path = _guard(db)
    with closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA foreign_keys = ON")
        state, claimed, in_flight = c.execute(
            "SELECT state, claimed_txid, in_flight_attempt_id FROM donation_verifications WHERE intent_id = ?",
            (iid,)).fetchone()
        _write(out, {
            "integrity": c.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
            "foreign_keys": c.execute("PRAGMA foreign_key_check").fetchall(),
            "claims": c.execute("SELECT intent_id, claimed_by FROM verification_output_claims").fetchall(),
            "state": state, "claimed": claimed, "in_flight": in_flight,
            "applied": c.execute("SELECT count(*) FROM verification_attempts WHERE outcome = 'applied'").fetchone()[0],
        })


def recover(db: str, iid: str, ref: str, out: str) -> None:
    """A fresh process after the attempt lease (30 s) has passed: the recheck confirms once."""
    from tests.test_verification_service import Clock, T0

    path = _guard(db)
    clock = Clock(T0 + timedelta(seconds=40))
    svc, store = _service(path, iid, ref, clock=clock)
    try:
        _write(out, {"state": svc.recheck(iid, "operator").state.value})
    finally:
        store.dispose()
