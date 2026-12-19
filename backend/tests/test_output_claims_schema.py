"""Phase E2.3.1: revision 0003_output_claims (schema, triggers, upgrade preflight, downgrade).

Every test uses its own temporary SQLite database built from the real migrations, with synthetic
intents and synthetic outputs only. Most tests write with plain `sqlite3` (foreign keys ON, one
`BEGIN IMMEDIATE` transaction per step) to prove that the DATABASE enforces each rule, whatever
code writes to it. Nothing here touches a wallet, key, address, real transaction, network or the
demo database.

The operator-acceptance write path is exercised here in SQL only: in E2.3.1 the service still
refuses operator acceptance on the SQL store (Phase E2.3.3 wires it).

This file tests revision 0003 and is therefore pinned at 0003 (`head_db`, and the direct
0002 -> 0003 upgrade assertions): at 0004 an inserting-acceptance request without its audit row is
rightly refused by `tg_vo_request_acceptance_audit_insert`, which is not what this revision's
tests are about. Tests of 0004 itself live in test_operator_acceptance_schema.py.
"""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from app import db_admin
from app import migrations as m
from tests.verification_sql import confirm_through_claim, insert_minimal

V2, V3 = "0002_verification_state", "0003_output_claims"
TS = "2026-08-15 12:00:00.000000"
T1, T2, T3 = "ab" * 32, "cd" * 32, "ef" * 32  # synthetic txids
K1, K2, K3 = "1" * 64, "2" * 64, "3" * 64  # synthetic idempotency key hashes
INTENTS = ("I1", "I2", "I3", "I4")
CLAIM_TABLES = ("verification_output_claims", "verification_operator_acceptances")


# --- helpers ---------------------------------------------------------------------------------------


def url(p: Path) -> str:
    return f"sqlite:///{p.as_posix()}"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def connect(p: Path) -> sqlite3.Connection:
    c = sqlite3.connect(p, isolation_level=None)
    c.execute("PRAGMA foreign_keys = ON")
    return c


def seed(p: Path, intents=INTENTS) -> None:
    """Synthetic organization, campaign, intents and one `pending` verification record each."""
    with closing(connect(p)) as c:
        insert_minimal(c, "organizations", {"id": "synthetic-org"})
        insert_minimal(c, "campaigns", {"id": "synthetic-campaign", "organization_id": "synthetic-org"})
        for i in intents:
            insert_minimal(c, "donation_intents", {
                "id": i, "campaign_id": "synthetic-campaign", "reference": f"SYNTH-{i}", "mode": "wallet_verified",
                "status": "awaiting_payment", "network": "testnet", "receipt_token_hash": "0" * 64,
                "created_at": TS, "expires_at": TS})
            insert_minimal(c, "donation_verifications", {"intent_id": i, "state": "pending", "version": 1,
                                                         "created_at": TS, "updated_at": TS})


@pytest.fixture
def head_db(tmp_path) -> Path:
    # Pinned at this file's subject revision (0003), not at schema head: see the module docstring.
    p = tmp_path / "head.db"
    m.upgrade_database(url(p), V3)
    seed(p)
    return p


@pytest.fixture
def e22_db(tmp_path) -> Path:
    """A database at 0002 with synthetic, unconfirmed E2.2 history."""
    p = tmp_path / "e22" / "verification.db"
    p.parent.mkdir()
    m.upgrade_database(url(p), V2)
    seed(p)
    with closing(connect(p)) as c:
        c.execute("UPDATE donation_verifications SET state = 'review', review_reason = 'pending_payment_missing', "
                  "seen_txid = ?, seen_output_pool = 4, seen_output_index = 0 WHERE intent_id = 'I2'", (T2,))
        c.execute("UPDATE donation_verifications SET state = 'expired', version = 2 WHERE intent_id = 'I3'")
        insert_minimal(c, "verification_attempts", {"attempt_id": "a-I1", "intent_id": "I1", "triggered_by": "sweep",
                                                    "started_at": TS, "base_version": 0, "finished_at": TS,
                                                    "outcome": "no_change", "status": "pending", "verified_at": TS,
                                                    "txid": T1, "output_pool": 4, "output_index": 0})
        c.execute("INSERT INTO verification_events (intent_id, at, actor, action, from_state, to_state) "
                  "VALUES ('I3', ?, 'clock', 'verification.transition', 'awaiting_payment', 'expired')", (TS,))
        c.execute("INSERT INTO verification_operator_requests (key_hash, intent_id, accept, expected_version, "
                  "result_state, result_version, outcome, created_at) VALUES (?, 'I3', 0, 1, 'expired', 2, "
                  "'operator_resolved', ?)", (K1, TS))
    return p


def tx(c: sqlite3.Connection, *statements) -> str:
    """Run statements as one BEGIN IMMEDIATE transaction. 'ok' or the refusal message; a refused
    transaction is rolled back completely."""
    c.execute("BEGIN IMMEDIATE")
    try:
        for s in statements:
            sql, args = (s, ()) if isinstance(s, str) else s
            c.execute(sql, args)
        c.execute("COMMIT")
        return "ok"
    except sqlite3.Error as exc:
        c.execute("ROLLBACK")
        return str(exc)


def snapshot(c: sqlite3.Connection) -> dict:
    tables = ("donation_verifications", "verification_attempts", "verification_events",
              "verification_operator_requests", *CLAIM_TABLES)
    return {t: c.execute(f'SELECT * FROM "{t}" ORDER BY 1').fetchall() for t in tables}


def clean(c: sqlite3.Connection) -> bool:
    return (c.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            and c.execute("PRAGMA foreign_key_check").fetchall() == [])


def verifier_confirm(c, iid, txid, index=0, *, attempt_id=None):
    """The verifier's confirming transaction, statement by statement (see confirm_through_claim)."""
    stmts = []
    confirm_through_claim(lambda sql, args: stmts.append((sql, args)), iid, txid=txid, index=index,
                          attempt_id=attempt_id, ts=TS)
    return tx(c, *stmts)


def to_review(c, iid, seen, reason="pending_payment_missing"):
    return tx(c, ("UPDATE donation_verifications SET state = 'review', version = version + 1, review_reason = ?, "
                  "seen_txid = ?, seen_output_pool = ?, seen_output_index = ? WHERE intent_id = ?", (reason, *seen, iid)))


def version(c, iid) -> int:
    return c.execute("SELECT version FROM donation_verifications WHERE intent_id = ?", (iid,)).fetchone()[0]


ACCEPTANCE = ("INSERT INTO verification_operator_acceptances (key_hash, intent_id, accepted_txid, accepted_output_pool, "
              "accepted_output_index) VALUES (?, ?, ?, ?, ?)")
REQUEST = ("INSERT INTO verification_operator_requests (key_hash, intent_id, accept, expected_version, result_state, "
           "result_version, outcome, reason, created_at) VALUES (?, ?, ?, ?, ?, ?, 'operator_resolved', NULL, ?)")
OPERATOR_CLAIM = ("INSERT INTO verification_output_claims (txid, output_pool, output_index, intent_id, claimed_by, "
                  "attempt_id, operator_request, claimed_at) VALUES (?, ?, ?, ?, 'operator', NULL, ?, ?)")
OPERATOR_CONFIRM = ("UPDATE donation_verifications SET state = 'confirmed', version = ?, claimed_txid = ?, "
                    "claimed_output_pool = ?, claimed_output_index = ?, confirmation_method = ? WHERE intent_id = ?")


def operator_accept(c, iid, key, ident, *, reuse=False, method="operator_reviewed", expected=None, result=None):
    """The approved operator write order: acceptance, request, claim (unless reused), record."""
    v = version(c, iid) if expected is None else expected
    stmts = [(ACCEPTANCE, (key, iid, *ident)), (REQUEST, (key, iid, 1, v, "confirmed", result or v + 1, TS))]
    if not reuse:
        stmts.append((OPERATOR_CLAIM, (*ident, iid, key, TS)))
    stmts.append((OPERATOR_CONFIRM, (v + 1, *ident, method, iid)))
    return tx(c, *stmts)


def operator_decline(c, iid, key, *, expected=None):
    v = version(c, iid) if expected is None else expected
    return tx(c, (REQUEST, (key, iid, 0, v, "expired", v + 1, TS)),
              ("UPDATE donation_verifications SET state = 'expired', version = ? WHERE intent_id = ?", (v + 1, iid)))


def tamper(c, *statements):
    """Write as an attacker with file access would: every trigger and foreign key switched off."""
    saved = c.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND name != 'tg_dv_created_height_fixed'"
                      ).fetchall()
    c.execute("PRAGMA foreign_keys = OFF")
    for name, _sql in saved:
        c.execute(f"DROP TRIGGER {name}")
    for s in statements:
        sql, args = (s, ()) if isinstance(s, str) else s
        c.execute(sql, args)
    for _name, sql in saved:
        c.execute(sql)
    c.execute("PRAGMA foreign_keys = ON")


# ===================================================================================================
# 1. Migration 0002 -> 0003
# ===================================================================================================


def test_upgrade_from_0002_keeps_every_row_and_reaches_the_exact_head_schema(e22_db):
    with closing(m.read_only_connection(e22_db)) as c:
        before = {t: c.execute(f'SELECT * FROM "{t}" ORDER BY 1').fetchall() for t in m.user_tables(c)
                  if t != m.VERSION_TABLE}
    assert m.upgrade_preflight(url(e22_db)).ok
    m.upgrade_database(url(e22_db), V3)
    with closing(m.read_only_connection(e22_db)) as c:
        assert [r[0] for r in c.execute("SELECT version_num FROM alembic_version")] == [V3]
        assert m.diff_snapshots(m.revision_snapshot(V3), m.schema_snapshot(c)) == []
        for t, data in before.items():
            assert c.execute(f'SELECT * FROM "{t}" ORDER BY 1').fetchall() == data, t
        assert all(c.execute(f"SELECT count(*) FROM {t}").fetchone()[0] == 0 for t in CLAIM_TABLES)
        assert clean(c)


def test_admin_upgrade_preflight_then_confirm(e22_db, capsys):
    before = sha(e22_db)
    assert db_admin.main(["upgrade"], database_url=url(e22_db)) == 0
    assert "preflight passed" in capsys.readouterr().out and sha(e22_db) == before
    assert db_admin.main(["upgrade", "--confirm"], database_url=url(e22_db)) == 0
    out = capsys.readouterr().out
    assert f"upgraded verification.db from {V2} to {m.head_revision()}" in out
    assert len(list((e22_db.parent / "backups").glob(f"*pre-upgrade-{V2}.db"))) == 1


def test_real_7_0_in_existing_data_is_canonical_integer_and_upgrades(e22_db):
    """SQLite stores REAL 7.0 in an INTEGER column as INTEGER 7: the stored identity is canonical."""
    with closing(connect(e22_db)) as c:
        c.execute("UPDATE donation_verifications SET seen_txid = ?, seen_output_pool = 4.0, seen_output_index = 7.0 "
                  "WHERE intent_id = 'I1'", (T1,))
        assert c.execute("SELECT typeof(seen_output_pool), typeof(seen_output_index), seen_output_index "
                         "FROM donation_verifications WHERE intent_id = 'I1'").fetchone() == ("integer", "integer", 7)
    m.upgrade_database(url(e22_db), "head")
    assert m.inspect_state(url(e22_db)).kind == "current"


# Each case writes legacy data the 0002 constraints accept and 0003 must refuse.
REFUSALS = {
    "confirmed": ("confirmed_records", "UPDATE donation_verifications SET state = 'confirmed' WHERE intent_id = 'I1'"),
    "claimed_pointer": ("claimed_pointers",
                        f"UPDATE donation_verifications SET claimed_txid = '{T1}', claimed_output_pool = 4, "
                        "claimed_output_index = 0 WHERE intent_id = 'I1'"),
    "method": ("confirmation_methods",
               "UPDATE donation_verifications SET confirmation_method = 'wallet_verified' WHERE intent_id = 'I1'"),
    "seen_txid_blob": ("malformed_seen_identity",
                       f"UPDATE donation_verifications SET seen_txid = CAST('{T1}' AS BLOB), seen_output_pool = 4, "
                       "seen_output_index = 0 WHERE intent_id = 'I1'"),
    "seen_pool_blob": ("malformed_seen_identity",
                       f"UPDATE donation_verifications SET seen_txid = '{T1}', seen_output_pool = x'04', "
                       "seen_output_index = 0 WHERE intent_id = 'I1'"),
    "seen_pool_real": ("malformed_seen_identity",
                       f"UPDATE donation_verifications SET seen_txid = '{T1}', seen_output_pool = 4.5, "
                       "seen_output_index = 0 WHERE intent_id = 'I1'"),
    "seen_pool_wrong": ("malformed_seen_identity",
                        f"UPDATE donation_verifications SET seen_txid = '{T1}', seen_output_pool = 3, "
                        "seen_output_index = 0 WHERE intent_id = 'I1'"),
    "seen_index_real": ("malformed_seen_identity",
                        f"UPDATE donation_verifications SET seen_txid = '{T1}', seen_output_pool = 4, "
                        "seen_output_index = 7.5 WHERE intent_id = 'I1'"),
    "seen_index_blob": ("malformed_seen_identity",
                        f"UPDATE donation_verifications SET seen_txid = '{T1}', seen_output_pool = 4, "
                        "seen_output_index = x'07' WHERE intent_id = 'I1'"),
    "seen_index_range": ("malformed_seen_identity",
                         f"UPDATE donation_verifications SET seen_txid = '{T1}', seen_output_pool = 4, "
                         "seen_output_index = 2147483649 WHERE intent_id = 'I1'"),
    "claimed_blob": ("malformed_claimed_identity",
                     f"UPDATE donation_verifications SET claimed_txid = CAST('{T1}' AS BLOB), claimed_output_pool = 4, "
                     "claimed_output_index = 0 WHERE intent_id = 'I1'"),
    "attempt_txid_blob": ("malformed_attempt_identity",
                          f"UPDATE verification_attempts SET txid = CAST('{T1}' AS BLOB) WHERE attempt_id = 'a-I1'"),
    "attempt_index_real": ("malformed_attempt_identity",
                           "UPDATE verification_attempts SET output_index = 1.5 WHERE attempt_id = 'a-I1'"),
    "attempt_pool_wrong": ("malformed_attempt_identity",
                           "UPDATE verification_attempts SET output_pool = 5 WHERE attempt_id = 'a-I1'"),
    "attempt_index_range": ("malformed_attempt_identity",
                            "UPDATE verification_attempts SET output_index = 2147483649 WHERE attempt_id = 'a-I1'"),
    "accepting_request": ("unsupported_operator_requests",
                          "UPDATE verification_operator_requests SET accept = 1, result_state = 'confirmed'"),
    "mismatched_decline": ("unsupported_operator_requests",
                           "UPDATE verification_operator_requests SET result_state = 'confirmed'"),
    "existing_claims_table": ("existing_claim_objects", "CREATE TABLE verification_output_claims (x)"),
}


@pytest.mark.parametrize("case", sorted(REFUSALS))
def test_upgrade_refuses_every_unsafe_legacy_state(e22_db, case, capsys):
    category, statement = REFUSALS[case]
    with closing(connect(e22_db)) as c:
        c.execute(statement)
        assert c.execute("PRAGMA integrity_check").fetchall() == [("ok",)]  # 0002 accepted it
    before = sha(e22_db)
    report = m.upgrade_preflight(url(e22_db))
    assert category in report.problems and report.refusal.code == "upgrade_refused_reconciliation_required"
    # dry run: lists the category and the affected intent (or object), changes nothing
    assert db_admin.main(["upgrade"], database_url=url(e22_db)) == 1
    out = capsys.readouterr().out
    assert "REFUSED [upgrade_refused_reconciliation_required]" in out
    expected = {"existing_claim_objects": "verification_output_claims", "unsupported_operator_requests": "I3"}
    assert expected.get(category, "I1") in out
    # --confirm refuses before the backup
    assert db_admin.main(["upgrade", "--confirm"], database_url=url(e22_db)) == 1
    assert not (e22_db.parent / "backups").exists()
    # and the migration itself refuses inside its transaction (no preflight in front of it)
    with pytest.raises(m.SchemaError) as err:
        m.upgrade_database(url(e22_db), "head")
    assert err.value.code == "upgrade_refused_reconciliation_required"
    assert str(e22_db.parent) not in str(err.value)
    assert sha(e22_db) == before and m.inspect_state(url(e22_db)).revision == V2


def test_row_written_after_the_preflight_still_aborts_the_upgrade(e22_db, monkeypatch):
    real_backup = m.backup_database

    def backup_then_write(*a, **k):
        record = real_backup(*a, **k)
        with closing(connect(e22_db)) as c:
            c.execute("UPDATE donation_verifications SET state = 'confirmed' WHERE intent_id = 'I4'")
        return record

    monkeypatch.setattr(m, "backup_database", backup_then_write)
    assert db_admin.main(["upgrade", "--confirm"], database_url=url(e22_db)) == 1
    assert m.inspect_state(url(e22_db)).revision == V2
    with closing(m.read_only_connection(e22_db)) as c:
        assert [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE name LIKE 'verification_output%'")] == []
        assert clean(c)


def test_upgrade_never_invents_claims_for_historical_confirmations(e22_db):
    with closing(connect(e22_db)) as c:
        c.execute(f"UPDATE donation_verifications SET state = 'confirmed', confirmation_method = 'wallet_verified', "
                  f"claimed_txid = '{T1}', claimed_output_pool = 4, claimed_output_index = 0 WHERE intent_id = 'I1'")
    report = m.upgrade_preflight(url(e22_db))
    assert set(report.problems) == {"confirmed_records", "claimed_pointers", "confirmation_methods"}
    assert all(ids == ["I1"] for ids in report.problems.values())
    with pytest.raises(m.SchemaError):
        m.upgrade_database(url(e22_db), "head")
    with closing(m.read_only_connection(e22_db)) as c:
        assert c.execute("SELECT state, claimed_txid FROM donation_verifications WHERE intent_id = 'I1'").fetchone() \
            == ("confirmed", T1)  # untouched: not repaired, not deleted


# ===================================================================================================
# 2. U-12 storage-class guards on donation_verifications
# ===================================================================================================

BAD_SEEN = {
    "txid BLOB": (T1.encode(), 4, 0), "txid uppercase": (T1.upper(), 4, 0), "txid INTEGER": (12345, 4, 0),
    "pool BLOB": (T1, b"\x04", 0), "pool REAL 4.5": (T1, 4.5, 0), "pool 3": (T1, 3, 0),
    "index BLOB": (T1, 4, b"\x07"), "index REAL 7.5": (T1, 4, 7.5), "index TEXT 1.5": (T1, 4, "1.5"),
    "index -1": (T1, 4, -1), "index 2^31+1": (T1, 4, 2**31 + 1),
}


@pytest.mark.parametrize("case", sorted(BAD_SEEN))
def test_type_guard_refuses_malformed_seen_identity_on_insert_and_update(head_db, case):
    with closing(connect(head_db)) as c:
        before = snapshot(c)
        assert "malformed" in tx(c, ("INSERT INTO donation_verifications (intent_id, state, seen_txid, seen_output_pool, "
                                     "seen_output_index, created_at, updated_at) VALUES ('I9', 'pending', ?, ?, ?, ?, ?)",
                                     (*BAD_SEEN[case], TS, TS)))
        assert "malformed" in to_review(c, "I1", BAD_SEEN[case])
        assert snapshot(c) == before and clean(c)


@pytest.mark.parametrize("seen", [(T1, 4, 0), (T1, 4, 2**31), (T1, 4.0, 7.0), (T1, "4", "7")])
def test_type_guard_accepts_valid_and_canonically_converted_values(head_db, seen):
    with closing(connect(head_db)) as c:
        assert to_review(c, "I1", seen) == "ok"
        stored = c.execute("SELECT typeof(seen_txid), typeof(seen_output_pool), typeof(seen_output_index), "
                           "seen_output_pool, seen_output_index FROM donation_verifications WHERE intent_id = 'I1'").fetchone()
        assert stored[:3] == ("text", "integer", "integer") and stored[3:] == (4, int(float(seen[2])))


# ===================================================================================================
# 3. Claims: identity, uniqueness, storage classes, pointer consistency
# ===================================================================================================


def test_verifier_confirmation_writes_claim_and_pointer_together(head_db):
    with closing(connect(head_db)) as c:
        assert verifier_confirm(c, "I1", T1, 0) == "ok"
        assert c.execute("SELECT txid, output_pool, output_index, intent_id, claimed_by FROM verification_output_claims"
                         ).fetchall() == [(T1, 4, 0, "I1", "verifier")]
        assert c.execute("SELECT state, claimed_txid, confirmation_method FROM donation_verifications "
                         "WHERE intent_id = 'I1'").fetchone() == ("confirmed", T1, "wallet_verified")
        assert clean(c)


def test_two_intents_cannot_claim_the_same_output(head_db):
    with closing(connect(head_db)) as c:
        assert verifier_confirm(c, "I1", T1, 0) == "ok"
        before = snapshot(c)
        assert "UNIQUE constraint failed: verification_output_claims.txid" in verifier_confirm(c, "I2", T1, 0)
        assert snapshot(c) == before  # no attempt, claim or state change for I2
        assert verifier_confirm(c, "I2", T1, 1) == "ok"  # another output of the same transaction is distinct
        assert clean(c)


def test_an_intent_cannot_hold_a_second_claim(head_db):
    with closing(connect(head_db)) as c:
        assert verifier_confirm(c, "I1", T1, 0) == "ok"
        assert to_review(c, "I1", (T2, 4, 5), "confirmed_payment_not_final") == "ok"
        before = snapshot(c)
        # a second verifier claim, even with a genuinely applied attempt for the other output
        insert_minimal(c, "verification_attempts", {"attempt_id": "a2", "intent_id": "I1", "triggered_by": "sweep",
                                                    "started_at": TS, "base_version": 3, "finished_at": TS,
                                                    "outcome": "applied", "status": "confirmed", "verified_at": TS,
                                                    "txid": T2, "output_pool": 4, "output_index": 5,
                                                    "transition_from": "pending", "transition_to": "confirmed"})
        before = snapshot(c)
        assert "UNIQUE constraint failed: verification_output_claims.intent_id" in tx(c, (
            "INSERT INTO verification_output_claims VALUES (?, 4, 5, 'I1', 'verifier', 'a2', NULL, ?)", (T2, TS)))
        assert snapshot(c) == before


@pytest.mark.parametrize("txid, pool, index", [
    (T1.encode(), 4, 0), (T1.upper(), 4, 0), (T1[:63], 4, 0), (12345, 4, 0),
    (T1, 3, 0), (T1, 4.5, 0), (T1, b"\x04", 0),
    (T1, 4, -1), (T1, 4, 2**31 + 1), (T1, 4, 1.5), (T1, 4, b"\x07"),
])
def test_claim_identity_storage_classes_and_ranges(head_db, txid, pool, index):
    with closing(connect(head_db)) as c:
        before = snapshot(c)
        msg = tx(c, ("INSERT INTO verification_output_claims VALUES (?, ?, ?, 'I1', 'verifier', 'x', NULL, ?)",
                     (txid, pool, index, TS)))
        assert "CHECK constraint failed" in msg or "provenance" in msg
        assert snapshot(c) == before


def test_largest_output_index_is_accepted(head_db):
    with closing(connect(head_db)) as c:
        assert verifier_confirm(c, "I1", T1, 2**31) == "ok"
        assert c.execute("SELECT typeof(output_index), output_index FROM verification_output_claims").fetchone() \
            == ("integer", 2**31)


@pytest.mark.parametrize("pointer, expect", [
    ((T1.encode(), 4, 0), "disagree"), ((T1, 4, b"\x00"), "disagree"), ((T1, b"\x04", 0), "disagree"),
    ((T1, 4.5, 0), "disagree"), ((T1, 4, 0.5), "disagree"),
])
def test_malformed_pointer_never_confirms(head_db, pointer, expect):
    """A valid TEXT/INTEGER claim with a malformed pointer in the same transaction."""
    with closing(connect(head_db)) as c:
        before = snapshot(c)
        stmts = []
        attempt = confirm_through_claim(lambda sql, args: stmts.append((sql, args)), "I1", txid=T1, ts=TS)
        stmts[-1] = ("UPDATE donation_verifications SET state = 'confirmed', claimed_txid = ?, claimed_output_pool = ?, "
                     "claimed_output_index = ?, confirmation_method = 'wallet_verified', last_attempt_id = ? "
                     "WHERE intent_id = 'I1'", (*pointer, attempt))
        msg = tx(c, *stmts)
        assert expect in msg or "malformed" in msg
        assert snapshot(c) == before


def test_real_7_0_pointer_is_canonical(head_db):
    with closing(connect(head_db)) as c:
        stmts = []
        confirm_through_claim(lambda sql, args: stmts.append((sql, args)), "I1", txid=T1, index=7, ts=TS)
        sql, args = stmts[-1]
        stmts[-1] = (sql, (T1, 7.0, T1, 7.0, args[4], "I1"))
        assert tx(c, *stmts) == "ok"
        assert c.execute("SELECT typeof(claimed_output_index), claimed_output_index FROM donation_verifications "
                         "WHERE intent_id = 'I1'").fetchone() == ("integer", 7)


def test_claim_without_pointer_fails_at_commit(head_db):
    with closing(connect(head_db)) as c:
        before = snapshot(c)
        stmts = []
        confirm_through_claim(lambda sql, args: stmts.append((sql, args)), "I1", txid=T1, ts=TS)
        assert "FOREIGN KEY constraint failed" in tx(c, *stmts[:2])  # deferred: checked at COMMIT
        assert snapshot(c) == before


@pytest.mark.parametrize("statement", [
    f"UPDATE donation_verifications SET claimed_txid = '{T1}', claimed_output_pool = 4, claimed_output_index = 0 "
    "WHERE intent_id = 'I2'",  # pointer without a claim
    "UPDATE donation_verifications SET state = 'confirmed', confirmation_method = 'wallet_verified' WHERE intent_id = 'I2'",
    "UPDATE donation_verifications SET confirmation_method = 'wallet_verified' WHERE intent_id = 'I2'",
    f"UPDATE donation_verifications SET claimed_txid = '{T2}' WHERE intent_id = 'I1'",  # move a pointer
    "UPDATE donation_verifications SET confirmation_method = 'operator_reviewed' WHERE intent_id = 'I1'",
    "INSERT INTO donation_verifications (intent_id, state, confirmation_method, created_at, updated_at) "
    "VALUES ('I9', 'confirmed', 'wallet_verified', 'x', 'x')",
    f"INSERT INTO donation_verifications (intent_id, state, claimed_txid, claimed_output_pool, claimed_output_index, "
    f"created_at, updated_at) VALUES ('I9', 'pending', '{T2}', 4, 0, 'x', 'x')",
])
def test_record_and_claim_must_agree(head_db, statement):
    with closing(connect(head_db)) as c:
        assert verifier_confirm(c, "I1", T1) == "ok"
        before = snapshot(c)
        assert "disagree" in tx(c, statement)
        assert snapshot(c) == before


def test_verifier_method_needs_the_claiming_attempt(head_db):
    with closing(connect(head_db)) as c:
        stmts = []
        confirm_through_claim(lambda sql, args: stmts.append((sql, args)), "I1", txid=T1, ts=TS)
        sql, args = stmts[-1]
        assert "disagree" in tx(c, *stmts[:2], (sql, (*args[:4], "someone-else", "I1")))
        assert "disagree" in tx(c, *stmts[:2], (sql.replace("'wallet_verified'", "'operator_reviewed'"), args))


@pytest.mark.parametrize("fix", ["other intent", "unfinished", "other output", "not applied"])
def test_verifier_claim_provenance(head_db, fix):
    with closing(connect(head_db)) as c:
        attempt = {"attempt_id": "pa", "intent_id": "I2" if fix == "other intent" else "I1", "triggered_by": "sweep",
                   "started_at": TS, "base_version": 1, "finished_at": None if fix == "unfinished" else TS,
                   "outcome": None if fix == "unfinished" else ("no_change" if fix == "not applied" else "applied"),
                   "status": "confirmed", "verified_at": TS, "txid": T2 if fix == "other output" else T1,
                   "output_pool": 4, "output_index": 0, "transition_from": "pending", "transition_to": "confirmed"}
        insert_minimal(c, "verification_attempts", attempt)
        before = snapshot(c)
        msg = tx(c, ("INSERT INTO verification_output_claims VALUES (?, 4, 0, 'I1', 'verifier', 'pa', NULL, ?)", (T1, TS)),
                 (f"UPDATE donation_verifications SET state = 'confirmed', claimed_txid = '{T1}', claimed_output_pool = 4, "
                  "claimed_output_index = 0, confirmation_method = 'wallet_verified', last_attempt_id = 'pa' "
                  "WHERE intent_id = 'I1'"))
        assert "provenance" in msg and snapshot(c) == before


# ===================================================================================================
# 4. Permanence
# ===================================================================================================


@pytest.mark.parametrize("statement, message", [
    ("UPDATE verification_output_claims SET intent_id = 'I2'", "immutable"),
    ("UPDATE verification_output_claims SET claimed_at = 'later'", "immutable"),
    ("DELETE FROM verification_output_claims", "never deleted"),
    ("UPDATE verification_attempts SET reason = 'x' WHERE attempt_id = 'claim-I1'", "provenance"),
    ("DELETE FROM verification_attempts WHERE attempt_id = 'claim-I1'", "provenance"),
    ("UPDATE verification_operator_requests SET reason = 'x'", "immutable"),
    ("DELETE FROM verification_operator_requests", "never deleted"),
    ("UPDATE verification_operator_acceptances SET accepted_output_index = 9", "immutable"),
    ("DELETE FROM verification_operator_acceptances", "never deleted"),
    ("DELETE FROM donation_verifications WHERE intent_id = 'I1'", "FOREIGN KEY"),
])
def test_claims_and_their_evidence_are_permanent(head_db, statement, message):
    with closing(connect(head_db)) as c:
        assert verifier_confirm(c, "I1", T1) == "ok"
        assert to_review(c, "I2", (T2, 4, 0)) == "ok" and operator_accept(c, "I2", K2, (T2, 4, 0)) == "ok"
        before = snapshot(c)
        assert message in tx(c, statement)
        assert snapshot(c) == before


def test_review_decline_and_expiry_keep_the_claim(head_db):
    with closing(connect(head_db)) as c:
        assert verifier_confirm(c, "I1", T1) == "ok"
        assert to_review(c, "I1", (T1, 4, 0), "confirmed_payment_missing") == "ok"
        assert operator_decline(c, "I1", K1) == "ok"
        assert c.execute("SELECT state, claimed_txid, confirmation_method FROM donation_verifications "
                         "WHERE intent_id = 'I1'").fetchone() == ("expired", T1, "wallet_verified")
        assert c.execute("SELECT intent_id FROM verification_output_claims").fetchall() == [("I1",)]
        # the output stays claimed: no other intent can take it
        assert "UNIQUE" in verifier_confirm(c, "I2", T1)
        assert clean(c)


# ===================================================================================================
# 5. Operator acceptance and decline (direct SQL; the service path is Phase E2.3.3)
# ===================================================================================================


def test_operator_acceptance_writes_acceptance_request_claim_and_record(head_db):
    with closing(connect(head_db)) as c:
        assert to_review(c, "I1", (T1, 4, 3)) == "ok"
        assert operator_accept(c, "I1", K1, (T1, 4, 3)) == "ok"
        assert c.execute("SELECT claimed_by, operator_request, attempt_id FROM verification_output_claims").fetchall() \
            == [("operator", K1, None)]
        assert c.execute("SELECT state, confirmation_method FROM donation_verifications WHERE intent_id = 'I1'"
                         ).fetchone() == ("confirmed", "operator_reviewed")
        assert clean(c)


def test_operator_reconfirmation_reuses_the_claim(head_db):
    with closing(connect(head_db)) as c:
        assert verifier_confirm(c, "I1", T1) == "ok"
        assert to_review(c, "I1", (T1, 4, 0), "confirmed_payment_missing") == "ok"
        assert operator_accept(c, "I1", K1, (T1, 4, 0), reuse=True) == "ok"
        assert c.execute("SELECT claimed_by, attempt_id FROM verification_output_claims").fetchall() \
            == [("verifier", "claim-I1")]  # the original provenance is kept
        assert c.execute("SELECT confirmation_method FROM donation_verifications WHERE intent_id = 'I1'"
                         ).fetchone() == ("operator_reviewed",)


def test_operator_cannot_accept_a_different_output_after_a_claim(head_db):
    """Case 12: every route to a second output for a claimed intent is refused, nothing persists."""
    with closing(connect(head_db)) as c:
        assert verifier_confirm(c, "I1", T1) == "ok"
        assert to_review(c, "I1", (T2, 4, 5), "confirmed_payment_not_final") == "ok"
        before = snapshot(c)
        assert "operator acceptance invalid" in operator_accept(c, "I1", K1, (T2, 4, 5))
        assert "operator acceptance invalid" in operator_accept(c, "I1", K1, (T2, 4, 5), reuse=True)
        assert "operator acceptance invalid" in operator_accept(c, "I1", K1, (T1, 4, 0), reuse=True)  # not the seen one
        assert "provenance" in tx(c, (OPERATOR_CLAIM, (T2, 4, 5, "I1", K1, TS)))
        assert snapshot(c) == before
        assert c.execute("SELECT version FROM donation_verifications WHERE intent_id = 'I1'").fetchone() == (3,)


@pytest.mark.parametrize("variant", ["wallet method", "wrong result version", "stale expected version",
                                     "output not seen", "claim cites other request"])
def test_operator_acceptance_must_be_exact(head_db, variant):
    with closing(connect(head_db)) as c:
        assert to_review(c, "I1", (T1, 4, 3)) == "ok" and to_review(c, "I2", (T2, 4, 0)) == "ok"
        assert operator_accept(c, "I2", K2, (T2, 4, 0)) == "ok"
        before = snapshot(c)
        if variant == "wallet method":
            msg = operator_accept(c, "I1", K1, (T1, 4, 3), method="wallet_verified")
        elif variant == "wrong result version":
            msg = operator_accept(c, "I1", K1, (T1, 4, 3), result=9)
        elif variant == "stale expected version":
            msg = operator_accept(c, "I1", K1, (T1, 4, 3), expected=1)
        elif variant == "output not seen":
            msg = operator_accept(c, "I1", K1, (T1, 4, 4))
        else:
            msg = tx(c, (ACCEPTANCE, (K1, "I1", T1, 4, 3)), (REQUEST, (K1, "I1", 1, 2, "confirmed", 3, TS)),
                     (OPERATOR_CLAIM, (T1, 4, 3, "I1", K2, TS)))
        assert msg != "ok" and snapshot(c) == before


def test_acceptance_and_request_cannot_exist_without_each_other(head_db):
    with closing(connect(head_db)) as c:
        assert to_review(c, "I1", (T1, 4, 3)) == "ok"
        before = snapshot(c)
        assert "FOREIGN KEY" in tx(c, (ACCEPTANCE, (K1, "I1", T1, 4, 3)))  # no request: fails at COMMIT
        assert "operator request invalid" in tx(c, (REQUEST, (K1, "I1", 1, 2, "confirmed", 3, TS)))  # no acceptance
        assert "operator acceptance invalid" in tx(c, (REQUEST, (K1, "I1", 0, 2, "expired", 3, TS)),
                                                   (ACCEPTANCE, (K1, "I1", T1, 4, 3)))  # acceptance after a decline
        assert snapshot(c) == before


def test_operator_decline_semantics(head_db):
    with closing(connect(head_db)) as c:
        assert to_review(c, "I1", (T1, 4, 3)) == "ok"
        before = snapshot(c)
        assert "operator request invalid" in tx(c, (ACCEPTANCE, (K1, "I1", T1, 4, 3)),
                                                (REQUEST, (K1, "I1", 0, 2, "expired", 3, TS)))  # decline with output
        assert "operator request invalid" in operator_decline(c, "I1", K1, expected=1)  # stale version
        assert "operator request invalid" in tx(c, (REQUEST, (K1, "I1", 0, 2, "confirmed", 3, TS)))
        assert "operator request invalid" in tx(c, (REQUEST, (K1, "I2", 0, 1, "expired", 2, TS)))  # not in review
        assert snapshot(c) == before
        assert operator_decline(c, "I1", K1) == "ok"
        assert c.execute("SELECT state FROM donation_verifications WHERE intent_id = 'I1'").fetchone() == ("expired",)
        assert c.execute("SELECT count(*) FROM verification_output_claims").fetchone() == (0,)


# ===================================================================================================
# 6. Tampering (an attacker with write access to the file)
# ===================================================================================================


def test_tampered_pointer_is_detected_and_fails_closed(head_db):
    with closing(connect(head_db)) as c:
        assert verifier_confirm(c, "I1", T1) == "ok"
        claim = c.execute("SELECT * FROM verification_output_claims").fetchall()
        tamper(c, ("UPDATE donation_verifications SET state = 'review', review_reason = 'confirmed_payment_missing', "
                   "claimed_txid = CAST(? AS BLOB) WHERE intent_id = 'I1'", (T1,)))
        assert [r[:3] for r in c.execute("PRAGMA foreign_key_check")] == [("verification_output_claims", 1,
                                                                          "donation_verifications")]
        before = snapshot(c)
        assert operator_accept(c, "I1", K1, (T1, 4, 0), reuse=True) != "ok"
        assert tx(c, "UPDATE donation_verifications SET state = 'confirmed' WHERE intent_id = 'I1'") != "ok"
        assert tx(c, ("UPDATE donation_verifications SET claimed_txid = ? WHERE intent_id = 'I1'", (T1,))) != "ok"
        assert tx(c, "UPDATE donation_verifications SET next_check_after = 'x' WHERE intent_id = 'I1'") != "ok"
        assert "UNIQUE" in verifier_confirm(c, "I2", T1)
        assert snapshot(c) == before and c.execute("SELECT * FROM verification_output_claims").fetchall() == claim


# ===================================================================================================
# 7. Downgrade
# ===================================================================================================


def test_downgrade_to_0002_when_no_claim_exists(head_db):
    result = m.downgrade_database(url(head_db), V2, confirm=True)
    assert result.performed and result.plan.tables == CLAIM_TABLES
    with closing(m.read_only_connection(head_db)) as c:
        assert m.diff_snapshots(m.revision_snapshot(V2), m.schema_snapshot(c)) == []
        assert clean(c)
    m.upgrade_database(url(head_db), "head")  # and back up again
    assert m.inspect_state(url(head_db)).kind == "current"


@pytest.mark.parametrize("history", ["verifier claim", "operator acceptance"])
def test_downgrade_refused_while_claims_or_acceptances_exist(head_db, history):
    with closing(connect(head_db)) as c:
        if history == "verifier claim":
            assert verifier_confirm(c, "I1", T1) == "ok"
        else:
            assert to_review(c, "I1", (T1, 4, 3)) == "ok" and operator_accept(c, "I1", K1, (T1, 4, 3)) == "ok"
    before = sha(head_db)
    for target in (V2, m.BASELINE_REVISION):
        for confirm in (False, True):
            with pytest.raises(m.SchemaError) as err:
                m.downgrade_database(url(head_db), target, confirm=confirm)
            assert err.value.code == "downgrade_refused_data_present"
    assert sha(head_db) == before and not (head_db.parent / "backups").exists()


def test_claim_written_after_the_downgrade_check_aborts_it(head_db, monkeypatch):
    real_backup = m.backup_database

    def backup_then_claim(*a, **k):
        record = real_backup(*a, **k)
        with closing(connect(head_db)) as c:
            assert verifier_confirm(c, "I1", T1) == "ok"
        return record

    monkeypatch.setattr(m, "backup_database", backup_then_claim)
    with pytest.raises(m.SchemaError) as err:
        m.downgrade_database(url(head_db), V2, confirm=True)
    assert err.value.code == "downgrade_failed"
    assert m.inspect_state(url(head_db)).revision == V3
    with closing(m.read_only_connection(head_db)) as c:
        assert c.execute("SELECT intent_id FROM verification_output_claims").fetchall() == [("I1",)]
        assert clean(c)


# --- added after fault injection: each clause must be needed on its own ---------------------------


def test_operator_claim_must_match_its_acceptance_identity(head_db):
    """A valid acceptance and request for one output cannot back a claim on another output."""
    with closing(connect(head_db)) as c:
        assert to_review(c, "I1", (T1, 4, 3)) == "ok"
        before = snapshot(c)
        for other in ((T3, 4, 3), (T1, 4, 4)):
            msg = tx(c, (ACCEPTANCE, (K1, "I1", T1, 4, 3)), (REQUEST, (K1, "I1", 1, 2, "confirmed", 3, TS)),
                     (OPERATOR_CLAIM, (*other, "I1", K1, TS)))
            assert "output claim provenance invalid" in msg
        assert snapshot(c) == before


@pytest.mark.parametrize("accept", [0, 1])
def test_request_must_name_the_reviewed_version(head_db, accept):
    """Stale expected_version with an otherwise correct result_version is still refused."""
    with closing(connect(head_db)) as c:
        assert to_review(c, "I1", (T1, 4, 3)) == "ok"  # version 2
        before = snapshot(c)
        stmts = [(ACCEPTANCE, (K1, "I1", T1, 4, 3))] if accept else []
        stmts.append((REQUEST, (K1, "I1", accept, 1, "confirmed" if accept else "expired", 3, TS)))
        assert "operator request invalid" in tx(c, *stmts)
        assert snapshot(c) == before


# --- audit fix M3: the first claimed_* pointer only with entering confirmed --------------------------


def failing_statement(c, *statements):
    """(index of the statement that failed, its message) or (None, 'ok'). Rolls back on failure."""
    c.execute("BEGIN IMMEDIATE")
    for i, s in enumerate(statements):
        sql, args = (s, ()) if isinstance(s, str) else s
        try:
            c.execute(sql, args)
        except sqlite3.Error as exc:
            c.execute("ROLLBACK")
            return i, str(exc)
    c.execute("COMMIT")
    return None, "ok"


def squat(iid, txid, state_sql=""):
    """A genuinely applied, confirmed attempt and its claim, then a pointer WITHOUT confirming."""
    stmts = []
    confirm_through_claim(lambda sql, args: stmts.append((sql, args)), iid, txid=txid, ts=TS)
    pointer = (f"UPDATE donation_verifications SET {state_sql}claimed_txid = ?, claimed_output_pool = 4, "
               "claimed_output_index = 0 WHERE intent_id = ?", (txid, iid))
    return [*stmts[:2], pointer]


@pytest.mark.parametrize("start, state_sql", [
    ("pending", ""),                                   # pending -> pending
    ("review", ""),                                    # review -> review
    ("expired", ""),                                   # expired -> expired
    ("awaiting_payment", ""),                          # awaiting -> awaiting
    ("expired", "state = 'review', review_reason = 'late_payment', "),  # expired -> review
    ("pending", "state = 'review', review_reason = 'pending_payment_missing', "),  # pending -> review
])
def test_first_pointer_without_entering_confirmed_is_refused(head_db, start, state_sql):
    with closing(connect(head_db)) as c:
        if start == "review":
            assert to_review(c, "I1", (T2, 4, 5)) == "ok"
        elif start != "pending":
            tx(c, f"UPDATE donation_verifications SET state = '{start}' WHERE intent_id = 'I1'")
        before = snapshot(c)
        at, msg = failing_statement(c, *squat("I1", T1, state_sql))
        assert at == 2 and msg == "verification record and output claim disagree"  # the pointer update itself
        assert snapshot(c) == before and clean(c)


def test_first_pointer_rule_keeps_every_legitimate_confirmation(head_db):
    with closing(connect(head_db)) as c:
        # verifier: pending -> confirmed (and awaiting_payment -> confirmed)
        assert verifier_confirm(c, "I1", T1) == "ok"
        tx(c, "UPDATE donation_verifications SET state = 'awaiting_payment' WHERE intent_id = 'I2'")
        assert verifier_confirm(c, "I2", T2) == "ok"
        # operator: review -> confirmed, first pointer with a new operator claim
        assert to_review(c, "I3", (T3, 4, 1)) == "ok" and operator_accept(c, "I3", K3, (T3, 4, 1)) == "ok"
        # a claimed record leaves and re-enters confirmed with its pointer unchanged
        assert to_review(c, "I1", (T1, 4, 0), "confirmed_payment_missing") == "ok"
        assert operator_accept(c, "I1", K1, (T1, 4, 0), reuse=True) == "ok"
        assert to_review(c, "I2", (T2, 4, 0), "confirmed_payment_not_final") == "ok"
        assert operator_decline(c, "I2", K2) == "ok"
        assert c.execute("SELECT intent_id, state, claimed_txid IS NOT NULL FROM donation_verifications "
                         "WHERE intent_id IN ('I1','I2','I3') ORDER BY 1").fetchall() == [
            ("I1", "confirmed", 1), ("I2", "expired", 1), ("I3", "confirmed", 1)]
        assert clean(c)


# --- audit fix L3: each identity CHECK is the deciding guard of its own test --------------------------
# Provenance must PASS for a claim's CHECK to decide: the attempt carries the same malformed value
# (attempt identities are value-checked only, so an external writer can store one).

CLAIM_CHECKS = {
    "ck_voc_txid": (T1.encode(), 4, 0),
    "ck_voc_pool": (T1, 3, 0),
    "ck_voc_index": (T1, 4, 2**31 + 1),
}


@pytest.mark.parametrize("check", sorted(CLAIM_CHECKS))
def test_claim_identity_check_decides_when_provenance_passes(head_db, check):
    txid, pool, index = CLAIM_CHECKS[check]
    with closing(connect(head_db)) as c:
        insert_minimal(c, "verification_attempts", {
            "attempt_id": "bad", "intent_id": "I1", "triggered_by": "sweep", "started_at": TS, "base_version": 1,
            "finished_at": TS, "outcome": "applied", "status": "confirmed", "verified_at": TS, "txid": txid,
            "output_pool": pool, "output_index": index, "transition_from": "pending", "transition_to": "confirmed"})
        before = snapshot(c)
        at, msg = failing_statement(c, ("INSERT INTO verification_output_claims VALUES (?, ?, ?, 'I1', 'verifier', "
                                        "'bad', NULL, ?)", (txid, pool, index, TS)))
        assert at == 0 and msg == f"CHECK constraint failed: {check}"
        assert snapshot(c) == before


# An acceptance is compared with the record's seen_* output, which U-12 keeps well typed, so the
# acceptance trigger always refuses a malformed value first. Its CHECKs are the guard of last resort
# for a writer that dropped that trigger: these tests drop it to let each CHECK decide.

ACCEPTANCE_CHECKS = {
    "ck_voa_key_hash": ("Z" * 64, T1, 4, 0),
    "ck_voa_txid": (K1, T1.encode(), 4, 0),
    "ck_voa_pool": (K1, T1, 3, 0),
    "ck_voa_index": (K1, T1, 4, 1.5),
}


@pytest.mark.parametrize("check", sorted(ACCEPTANCE_CHECKS))
def test_acceptance_identity_check_decides_without_its_trigger(head_db, check):
    with closing(connect(head_db)) as c:
        assert to_review(c, "I1", (T1, 4, 0)) == "ok"
        c.execute("DROP TRIGGER tg_voa_insert")
        at, msg = failing_statement(c, (ACCEPTANCE, (ACCEPTANCE_CHECKS[check][0], "I1", *ACCEPTANCE_CHECKS[check][1:])))
        assert at == 0 and msg == f"CHECK constraint failed: {check}"
        assert c.execute("SELECT count(*) FROM verification_operator_acceptances").fetchone() == (0,)


def test_acceptance_trigger_refuses_malformed_values_first(head_db):
    """With the trigger in place, the same values are refused by the trigger."""
    with closing(connect(head_db)) as c:
        assert to_review(c, "I1", (T1, 4, 0)) == "ok"
        for check, (key, *ident) in ACCEPTANCE_CHECKS.items():
            at, msg = failing_statement(c, (ACCEPTANCE, (key, "I1", *ident)))
            # a bad key with the correct output passes the trigger, so its CHECK decides
            expected = "CHECK constraint failed: ck_voa_key_hash" if check == "ck_voa_key_hash" else "operator acceptance invalid"
            assert at == 0 and msg == expected, check


# --- audit fix L4: a record inserted as confirmed --------------------------------------------------


def test_record_inserted_as_confirmed_without_method_or_pointer_is_refused(tmp_path):
    p = tmp_path / "insert.db"
    m.upgrade_database(url(p), "head")
    seed(p, intents=("I1", "I5"))
    with closing(connect(p)) as c:
        c.execute("DELETE FROM donation_verifications WHERE intent_id = 'I5'")  # intent exists, no record yet
        insert = ("INSERT INTO donation_verifications (intent_id, state, version, created_at, updated_at) "
                  "VALUES ('I5', ?, 1, ?, ?)")
        at, msg = failing_statement(c, (insert, ("confirmed", TS, TS)))
        assert at == 0 and msg == "verification record and output claim disagree"  # tg_dv_claim_insert
        # control: the identical row as pending is accepted, so no other constraint was involved
        assert failing_statement(c, (insert, ("pending", TS, TS))) == (None, "ok")


# --- audit fix L1: confirmed is entered only from the service's source states ----------------------
# Transition graph traced from app/services/verification/state.py ALLOWED and every writer
# (service.recheck/_apply, expire_if_due, resolve_review; intents.py inserts awaiting_payment):
# into confirmed only (awaiting_payment|pending -> confirmed, verifier, wallet_verified) and
# (review -> confirmed, operator, operator_reviewed).


@pytest.mark.parametrize("start", ["expired", "review"])
def test_verifier_method_cannot_confirm_from_other_states(head_db, start):
    with closing(connect(head_db)) as c:
        if start == "review":
            assert to_review(c, "I1", (T1, 4, 0), "late_payment") == "ok"
        else:
            tx(c, "UPDATE donation_verifications SET state = 'expired' WHERE intent_id = 'I1'")
        before = snapshot(c)
        stmts = []
        confirm_through_claim(lambda sql, args: stmts.append((sql, args)), "I1", txid=T1, ts=TS)
        at, msg = failing_statement(c, *stmts)
        assert at == 2 and msg == "verification record and output claim disagree"  # the record update
        assert snapshot(c) == before


@pytest.mark.parametrize("start", ["awaiting_payment", "pending"])
def test_verifier_method_confirms_from_its_source_states(head_db, start):
    with closing(connect(head_db)) as c:
        tx(c, f"UPDATE donation_verifications SET state = '{start}' WHERE intent_id = 'I1'")
        assert verifier_confirm(c, "I1", T1) == "ok"


def test_operator_method_cannot_confirm_from_outside_review(head_db):
    """A request is bound to a record in review; leaving review and confirming in the same
    transaction (possible only for a raw writer) is refused at the record update."""
    with closing(connect(head_db)) as c:
        assert to_review(c, "I1", (T1, 4, 3)) == "ok"
        before = snapshot(c)
        at, msg = failing_statement(
            c, (ACCEPTANCE, (K1, "I1", T1, 4, 3)), (REQUEST, (K1, "I1", 1, 2, "confirmed", 3, TS)),
            (OPERATOR_CLAIM, (T1, 4, 3, "I1", K1, TS)),
            "UPDATE donation_verifications SET state = 'pending' WHERE intent_id = 'I1'",
            (OPERATOR_CONFIRM, (3, T1, 4, 3, "operator_reviewed", "I1")))
        assert at == 4 and msg == "verification record and output claim disagree"
        assert snapshot(c) == before
