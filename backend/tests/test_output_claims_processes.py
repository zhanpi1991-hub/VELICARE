"""Phase E2.3.1: output claims across SEPARATE OS processes (marker `process`).

Each worker (tests/claims_process_workers.py) is started with the `spawn` method and shares only
the temporary, file-backed test database. What this proves, and only on this machine's SQLite
build and file system:
* competing processes (ready/go barrier; measured waits at BEGIN IMMEDIATE) confirming different
  intents with the same synthetic output produce exactly
  one claim and one confirmation (BEGIN IMMEDIATE serialises them; the claim table is read under
  the lock; the primary key is the backstop);
* a process killed right after the claim INSERT and before COMMIT leaves no claim: a separate
  process reopening the file finds the hot journal rolled back, the database intact, and the
  intent still pending with its attempt in flight; after the lease a fresh process confirms once.

Not covered: power loss, network file systems, several hosts. Run alone with `pytest -m process`.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest

from tests.claims_process_workers import CRASH_EXIT
from tests.test_verification_service import intent
from tests.verification_sql import SqlBackedIntents, sql_db, template_db  # noqa: F401

pytestmark = pytest.mark.process
CTX = multiprocessing.get_context("spawn")
TIMEOUT = 120


def run(target, *args) -> int:
    proc = CTX.Process(target=target, args=args)
    proc.start()
    proc.join(TIMEOUT)
    if proc.is_alive():
        proc.kill()
        proc.join()
        pytest.fail(f"{target.__name__} did not finish in {TIMEOUT} s")
    return proc.exitcode


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_competing_processes_claim_one_output_once(sql_db, tmp_path):
    """Four OS processes, one shared file, released together by a ready/go barrier.

    Proves, on this machine: (1) every worker was connected and prepared before any started;
    (2) they were released within a fraction of one lock hold; (3) at least one worker measurably
    waited at `BEGIN IMMEDIATE` for another's write lock (competing transactions, not four
    independent runs); (4) no two workers ever held the write lock at the same time; (5) exactly
    one claim and one confirmation resulted, the others went to review."""
    from tests import claims_process_workers as w

    n = 4
    ids = [(f"synthetic-intent-{i}", f"SYNTH000000{i}") for i in range(1, n + 1)]
    SqlBackedIntents(sql_db, [intent(iid=i, ref=r) for i, r in ids])
    go = tmp_path / "go"
    procs = []
    for i, r in ids:
        p = CTX.Process(target=w.race, args=(str(sql_db), i, r, str(tmp_path / f"{i}.ready"), str(go),
                                             str(tmp_path / f"{i}.json")))
        p.start()
        procs.append(p)
    deadline = time.monotonic() + TIMEOUT
    while not all((tmp_path / f"{i}.ready").exists() for i, _r in ids):  # the barrier
        assert time.monotonic() < deadline, "workers never became ready"
        assert all(p.is_alive() for p in procs), "a worker died before it was ready"
        time.sleep(0.01)
    go_ns = time.time_ns()
    go.write_text("go")
    for p in procs:
        p.join(TIMEOUT)
        assert not p.is_alive() and p.exitcode == 0
    results = [read(tmp_path / f"{i}.json") for i, _r in ids]
    assert len({r["pid"] for r in results}) == n and os.getpid() not in {r["pid"] for r in results}

    # (1) the barrier: every worker was ready before `go`, and none started before it
    ready_ns = [int((tmp_path / f"{i}.ready").read_text()) for i, _r in ids]
    released = [r["released_ns"] for r in results]
    assert max(ready_ns) <= go_ns <= min(released)

    # (2) released together: well within one lock hold of each other
    assert (max(released) - min(released)) / 1e9 < w.HOLD_S

    # (3) real contention: someone waited at least half a hold for the write lock
    txs = [t for r in results for t in r["transactions"]]
    assert all("acquired_ns" in t and "released_ns" in t for t in txs)
    waits = sorted(t["wait_s"] for t in txs)
    assert waits[-1] >= w.HOLD_S / 2, waits
    assert sum(1 for x in waits if x >= w.HOLD_S / 2) >= 2, waits  # more than one queued transaction

    # (4) serialised: lock-held intervals never overlap across processes
    held = sorted((t["acquired_ns"], t["released_ns"]) for t in txs)
    for (_a0, r0), (a1, _r1) in zip(held, held[1:]):
        assert a1 >= r0, "two processes held the write lock at once"

    print(f"\n[contention] processes={n} transactions={len(txs)} release_skew_ms="
          f"{(max(released) - min(released)) / 1e6:.1f} max_wait_ms={waits[-1] * 1000:.0f} "
          f"waits_over_half_hold={sum(1 for x in waits if x >= w.HOLD_S / 2)} overlaps=0")

    # (5) the outcome
    states = sorted(r["state"] for r in results)
    assert states.count("confirmed") == 1, results
    assert all(r["state"] == "review" and r["reason"] == "output_already_claimed"
               for r in results if r["state"] != "confirmed"), results

    with closing(sqlite3.connect(sql_db)) as c:
        c.execute("PRAGMA foreign_keys = ON")
        claims = c.execute("SELECT intent_id FROM verification_output_claims").fetchall()
        confirmed = c.execute("SELECT intent_id FROM donation_verifications WHERE state = 'confirmed'").fetchall()
        assert len(claims) == 1 and claims == confirmed
        assert c.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert c.execute("PRAGMA foreign_key_check(verification_output_claims)").fetchall() == []


def test_process_killed_between_claim_insert_and_commit_leaves_no_claim(sql_db, tmp_path):
    from tests import claims_process_workers as w

    iid, ref = "synthetic-intent-1", "SYNTH0000001"
    SqlBackedIntents(sql_db, [intent(iid=iid, ref=ref)])
    assert run(w.crash_after_claim_insert, str(sql_db), iid, ref) == CRASH_EXIT
    journal = sql_db.with_name(sql_db.name + "-journal")
    # The process died inside its write transaction: its rollback journal is still there. (Whether
    # SQLite must replay it depends on whether uncommitted pages had reached the file; either way
    # the next connection sees only committed data, which is what is asserted below.)
    assert journal.exists() and journal.stat().st_size > 0

    report = tmp_path / "inspect.json"
    assert run(w.inspect, str(sql_db), iid, str(report)) == 0  # a different process reopens the file
    seen = read(report)
    assert seen["integrity"] and seen["foreign_keys"] == []
    assert seen["claims"] == [] and seen["claimed"] is None and seen["applied"] == 0
    assert seen["state"] == "awaiting_payment" and seen["in_flight"] is not None  # attempt start had committed

    out = tmp_path / "recover.json"
    assert run(w.recover, str(sql_db), iid, ref, str(out)) == 0
    assert read(out)["state"] == "confirmed"
    assert run(w.inspect, str(sql_db), iid, str(report)) == 0
    seen = read(report)
    assert seen["integrity"] and seen["foreign_keys"] == [] and seen["claims"] == [[iid, "verifier"]]
    assert seen["state"] == "confirmed" and seen["in_flight"] is None
    assert not journal.exists()  # the next committed write transaction removed the leftover journal
