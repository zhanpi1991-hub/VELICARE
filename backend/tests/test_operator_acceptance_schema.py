"""Phase E2.3.3 Gate 1: revision 0004_operator_acceptance (schema only).

Every test uses its own temporary SQLite database built from the real migrations, with synthetic
rows only. Gate 1 adds no application behavior: these tests prove the DATABASE enforces the
approved 0004 schema (identity/credential lifecycle, lifecycle evidence, acceptance audit and
event-link guards, fail-closed upgrade preflight, §10 downgrade refusals and exact 0003
restoration) whatever code writes to it. Acceptance behavior itself (Gates 2+) is not exercised;
production acceptance stays disabled. Nothing here touches a wallet, key, real transaction,
network or the demo database.
"""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from app import db_admin
from app import migrations as m
from tests.verification_sql import insert_minimal

V3, V4 = "0003_output_claims", "0004_operator_acceptance"
OPERATOR_TABLES = ("verification_operator_identities", "verification_operator_credentials",
                   "verification_operator_identity_events", "verification_operator_acceptance_audit")
TS = "2026-08-15 12:00:00.000000"          # existing tables' timestamp format (UTCDateTime)
TS20 = "2026-08-15T12:00:00Z"              # strict UTC20 format of the 0004 tables
TS20B = "2026-08-15T13:00:00Z"

OP1 = "11111111-1111-4111-8111-111111111111"
OP2 = "22222222-2222-4222-8222-222222222222"
CRED1 = "33333333-3333-4333-8333-333333333333"
CRED2 = "44444444-4444-4444-8444-444444444444"
CRED3 = "55555555-5555-4555-8555-555555555555"
DIGEST1, DIGEST2, DIGEST3 = "a" * 64, "b" * 64, "c" * 64
T1 = "ab" * 32
K1 = "1" * 64


def url(p: Path) -> str:
    return f"sqlite:///{p.as_posix()}"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def connect(p: Path) -> sqlite3.Connection:
    c = sqlite3.connect(p, isolation_level=None)
    c.execute("PRAGMA foreign_keys = ON")
    return c


def tx(c: sqlite3.Connection, *statements) -> str:
    """One BEGIN IMMEDIATE transaction: 'ok' or the refusal message (rolled back completely).

    Each statement is either a SQL string or a `(sql, args)` pair; for convenience a lone
    `tx(c, sql, args)` call (SQL string followed by one args tuple) is also accepted."""
    if len(statements) == 2 and isinstance(statements[0], str) and isinstance(statements[1], tuple):
        statements = ((statements[0], statements[1]),)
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


def clean(c: sqlite3.Connection) -> bool:
    return (c.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            and c.execute("PRAGMA foreign_key_check").fetchall() == [])


def seed(p: Path, intents=("I1",)) -> None:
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
    p = tmp_path / "head.db"
    m.upgrade_database(url(p), "head")
    seed(p)
    return p


@pytest.fixture
def v3_db(tmp_path) -> Path:
    p = tmp_path / "at_0003.db"
    m.upgrade_database(url(p), V3)
    seed(p)
    return p


def version_of(p: Path) -> str:
    with closing(m.read_only_connection(p)) as c:
        return c.execute("SELECT version_num FROM alembic_version").fetchone()[0]


IDENTITY = ("INSERT INTO verification_operator_identities (operator_id, status, acceptance_capability) "
            "VALUES (?, 'active', 1)")
CREDENTIAL = ("INSERT INTO verification_operator_credentials "
              "(credential_id, operator_id, credential_digest, created_at, revoked_at, replaces_credential_id) "
              "VALUES (?, ?, ?, ?, ?, ?)")


def bootstrap_identity(c: sqlite3.Connection) -> str:
    return tx(c, (IDENTITY, (OP1,)))


def to_review(c: sqlite3.Connection, iid="I1", seen=(T1, 4, 3)) -> str:
    return tx(c, ("UPDATE donation_verifications SET state = 'review', version = version + 1, "
                  "review_reason = 'pending_payment_missing', seen_txid = ?, seen_output_pool = ?, "
                  "seen_output_index = ? WHERE intent_id = ?", (*seen, iid)))


# ===================================================================================================
# 1. The 0004 schema at head
# ===================================================================================================


def test_fresh_head_has_the_0004_objects(head_db):
    assert version_of(head_db) == V4
    with closing(m.read_only_connection(head_db)) as c:
        for t in OPERATOR_TABLES:
            assert t in m.user_tables(c)
        cols = [r[1] for r in c.execute("PRAGMA table_info(verification_events)")]
        assert cols[-1] == "operator_request_hash"
        indexes = dict(c.execute("SELECT name, sql FROM sqlite_master WHERE type = 'index'"))
        assert "WHERE revoked_at IS NULL" in indexes["ux_vo_one_active_credential"]
        assert "WHERE replaces_credential_id IS NOT NULL" in indexes["ux_vo_replacement_pair"]
        assert "WHERE operator_request_hash IS NOT NULL" in indexes["ux_ve_operator_request_hash"]
        assert "WHERE identity_lifecycle_revision IS NOT NULL" in indexes["ux_vo_identity_event_revision"]
        assert indexes["ux_vo_credential_digest"].upper().startswith("CREATE UNIQUE INDEX")
        assert c.execute("SELECT count(*) FROM sqlite_master WHERE name = 'ix_ve_intent'").fetchone() == (1,)
        # exactly the 25 Gate 1 triggers (GLOB, not LIKE: in LIKE '_' is a wildcard and would
        # also match the 0003 tg_voa_*/tg_vor_*/tg_voc_* triggers)
        gate1_triggers = {r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND name GLOB 'tg_vo_*'")}
        assert len(gate1_triggers) == 25
        for name in ("tg_vo_identity_insert", "tg_vo_credential_insert", "tg_vo_acceptance_audit_insert",
                     "tg_vo_request_acceptance_audit_insert", "tg_vo_event_operator_insert",
                     "tg_vo_attempt_acceptance_update", "tg_vo_lifecycle_event_insert"):
            assert name in gate1_triggers
        audit_sql = c.execute("SELECT sql FROM sqlite_master WHERE name = 'verification_operator_acceptance_audit'"
                              ).fetchone()[0]
        assert "REFERENCES verification_operator_acceptances" in audit_sql
        assert "REFERENCES verification_operator_requests" in audit_sql
        events_sql = c.execute("SELECT sql FROM sqlite_master WHERE name = 'verification_events'").fetchone()[0]
        assert "fk_ve_operator_request_hash" in events_sql
        assert "REFERENCES verification_operator_requests" in events_sql
        assert clean(c)


def test_upgrade_0003_to_0004_preserves_rows_and_reaches_the_exact_head_schema(v3_db):
    with closing(connect(v3_db)) as c:
        assert tx(c, "INSERT INTO verification_events (intent_id, at, actor, action, from_state, to_state, reason) "
                     f"VALUES ('I1', '{TS}', 'verifier', 'verification.transition', 'pending', 'review', NULL)") == "ok"
        before_events = c.execute("SELECT * FROM verification_events ORDER BY id").fetchall()
        before_records = c.execute("SELECT * FROM donation_verifications ORDER BY intent_id").fetchall()
    m.upgrade_database(url(v3_db), V4)
    assert version_of(v3_db) == V4
    with closing(m.read_only_connection(v3_db)) as c:
        assert m.diff_snapshots(m.revision_snapshot(V4), m.schema_snapshot(c)) == []
        after_events = c.execute("SELECT * FROM verification_events ORDER BY id").fetchall()
        assert [row[:8] for row in after_events] == before_events  # every value kept, NULL link added
        assert [row[8] for row in after_events] == [None]
        assert c.execute("SELECT * FROM donation_verifications ORDER BY intent_id").fetchall() == before_records
        assert c.execute("SELECT count(*) FROM sqlite_master WHERE name = 'ix_ve_intent'").fetchone() == (1,)
        assert clean(c)


# ===================================================================================================
# 2. Fail-closed upgrade preflight
# ===================================================================================================


def test_upgrade_refuses_unknown_triggers_on_verification_events(v3_db):
    with closing(connect(v3_db)) as c:
        c.execute("CREATE TRIGGER tg_manual_probe BEFORE UPDATE ON verification_events "
                  "BEGIN SELECT RAISE(ABORT, 'probe'); END")
    report = m.upgrade_preflight(url(v3_db))
    assert not report.ok
    assert report.problems == {"unexpected_verification_events_triggers": ["tg_manual_probe"]}
    assert report.refusal.code == "upgrade_refused_reconciliation_required"
    before = sha(v3_db)
    with pytest.raises(m.SchemaError) as err:
        m.upgrade_database(url(v3_db), "head")
    assert err.value.code == "upgrade_refused_reconciliation_required"
    assert sha(v3_db) == before and version_of(v3_db) == V3  # untouched: trigger kept, nothing created
    with closing(m.read_only_connection(v3_db)) as c:
        assert c.execute("SELECT count(*) FROM sqlite_master WHERE name = 'tg_manual_probe'").fetchone() == (1,)
        assert [t for t in OPERATOR_TABLES if t in m.user_tables(c)] == []


def test_upgrade_refuses_existing_0004_objects(v3_db):
    with closing(connect(v3_db)) as c:
        c.execute("CREATE TABLE verification_operator_identities (x)")
    report = m.upgrade_preflight(url(v3_db))
    assert not report.ok
    assert report.problems.get("existing_operator_acceptance_objects") == ["verification_operator_identities"]
    with pytest.raises(m.SchemaError) as err:
        m.upgrade_database(url(v3_db), "head")
    assert err.value.code == "upgrade_refused_reconciliation_required"
    assert version_of(v3_db) == V3
    with closing(m.read_only_connection(v3_db)) as c:
        assert [r[1] for r in c.execute("PRAGMA table_info(verification_operator_identities)")] == ["x"]


def test_induced_mid_0004_failure_rolls_back_to_the_exact_0003_schema(v3_db, tmp_path):
    """A failure after the new tables and the verification_events rebuild (but before the
    triggers) aborts the whole migration transaction: the database is exactly at 0003 again."""
    import shutil

    scripts = tmp_path / "scripts"
    shutil.copytree(m.MIGRATIONS_DIR, scripts, ignore=shutil.ignore_patterns("__pycache__"))
    f = scripts / "versions" / "0004_operator_acceptance.py"
    text = f.read_text(encoding="utf-8")
    needle = "    for statement in TRIGGERS:"
    assert text.count(needle) == 1
    f.write_text(text.replace(needle, '    raise RuntimeError("synthetic mid-0004 failure")\n' + needle),
                 encoding="utf-8")
    with pytest.raises(RuntimeError, match="synthetic mid-0004 failure"):
        m.upgrade_database(url(v3_db), "head", script_location=scripts)
    assert version_of(v3_db) == V3
    with closing(m.read_only_connection(v3_db)) as c:
        assert m.schema_snapshot(c) == m.revision_snapshot(V3)
        assert [t for t in OPERATOR_TABLES if t in m.user_tables(c)] == []
        assert clean(c)


def test_trigger_written_after_the_preflight_still_aborts_the_upgrade(v3_db, monkeypatch):
    real_backup = m.backup_database

    def backup_then_trigger(*a, **k):
        record = real_backup(*a, **k)
        with closing(connect(v3_db)) as c:
            c.execute("CREATE TRIGGER tg_manual_late BEFORE UPDATE ON verification_events "
                      "BEGIN SELECT RAISE(ABORT, 'late'); END")
        return record

    monkeypatch.setattr(m, "backup_database", backup_then_trigger)
    assert db_admin.main(["upgrade", "--confirm"], database_url=url(v3_db)) == 1
    assert version_of(v3_db) == V3
    with closing(m.read_only_connection(v3_db)) as c:
        assert [t for t in OPERATOR_TABLES if t in m.user_tables(c)] == []
        assert clean(c)


# ===================================================================================================
# 3. Identity and credential lifecycle (schema-level evidence)
# ===================================================================================================


def test_identity_bootstrap_lifecycle_and_permanence(head_db):
    with closing(connect(head_db)) as c:
        assert bootstrap_identity(c) == "ok"
        events = c.execute("SELECT action, actor, identity_lifecycle_revision FROM "
                           "verification_operator_identity_events ORDER BY rowid").fetchall()
        assert events == [("first_operator_bootstrapped", "local_admin", 0)]

        # exactly one identity, bootstrapped active with capability at revision 0
        assert "identity bootstrap invalid" in tx(c, (IDENTITY, (OP2,)))
        assert "identity bootstrap invalid" in tx(
            c, "INSERT INTO verification_operator_identities VALUES ('66666666-6666-4666-8666-666666666666', "
               "'disabled', 0, 0)")

        # a status/capability change without the revision bump is not a lifecycle transition
        assert "identity lifecycle transition invalid" in tx(
            c, "UPDATE verification_operator_identities SET status = 'disabled', acceptance_capability = 0 "
               "WHERE operator_id = ?", (OP1,))

        assert tx(c, "UPDATE verification_operator_identities SET status = 'disabled', acceptance_capability = 0, "
                     "lifecycle_revision = 1 WHERE operator_id = ?", (OP1,)) == "ok"
        assert tx(c, "UPDATE verification_operator_identities SET status = 'active', acceptance_capability = 1, "
                     "lifecycle_revision = 2 WHERE operator_id = ?", (OP1,)) == "ok"
        assert tx(c, "UPDATE verification_operator_identities SET status = 'revoked', acceptance_capability = 0, "
                     "lifecycle_revision = 3 WHERE operator_id = ?", (OP1,)) == "ok"
        # revoked is terminal: no automatic reactivation, ever
        assert "identity lifecycle transition invalid" in tx(
            c, "UPDATE verification_operator_identities SET status = 'active', acceptance_capability = 1, "
               "lifecycle_revision = 4 WHERE operator_id = ?", (OP1,))
        assert "identity records are permanent" in tx(
            c, "DELETE FROM verification_operator_identities WHERE operator_id = ?", (OP1,))

        actions = [r[0] for r in c.execute("SELECT action FROM verification_operator_identity_events ORDER BY rowid")]
        assert actions == ["first_operator_bootstrapped", "identity_disabled", "identity_enabled", "identity_revoked"]
        # lifecycle evidence is append-only (even a same-value update: the trigger is unconditional)
        assert "lifecycle evidence immutable" in tx(
            c, "UPDATE verification_operator_identity_events SET at = at")
        assert "lifecycle evidence immutable" in tx(c, "DELETE FROM verification_operator_identity_events")
        assert clean(c)


def test_credential_lifecycle_rotation_and_permanence(head_db):
    with closing(connect(head_db)) as c:
        assert bootstrap_identity(c) == "ok"
        # created_at is strict UTC20 text
        msg = tx(c, (CREDENTIAL, (CRED1, OP1, DIGEST1, "2026-08-15 12:00:00", None, None)))
        assert "ck_vo_cred_created" in msg

        assert tx(c, (CREDENTIAL, (CRED1, OP1, DIGEST1, TS20, None, None))) == "ok"
        assert c.execute("SELECT lifecycle_revision, revoked_at FROM verification_operator_credentials "
                         "WHERE credential_id = ?", (CRED1,)).fetchone() == (0, None)
        # one active credential per operator
        assert "credential insertion invalid" in tx(c, (CREDENTIAL, (CRED2, OP1, DIGEST2, TS20, None, None)))

        # revocation bumps the revision and writes its evidence; reactivation is impossible
        assert tx(c, "UPDATE verification_operator_credentials SET revoked_at = ?, lifecycle_revision = 1 "
                     "WHERE credential_id = ?", (TS20B, CRED1)) == "ok"
        assert "credential lifecycle immutability invalid" in tx(
            c, "UPDATE verification_operator_credentials SET revoked_at = NULL, lifecycle_revision = 2 "
               "WHERE credential_id = ?", (CRED1,))
        assert "credential lifecycle immutability invalid" in tx(
            c, "UPDATE verification_operator_credentials SET credential_digest = ? WHERE credential_id = ?",
            (DIGEST3, CRED1))

        # rotation names the revoked predecessor; a second rotation to the same predecessor is refused
        assert tx(c, (CREDENTIAL, (CRED2, OP1, DIGEST2, TS20B, None, CRED1))) == "ok"
        assert "credential insertion invalid" in tx(c, (CREDENTIAL, (CRED3, OP1, DIGEST3, TS20B, None, CRED1)))
        # digests are unique across generations
        assert tx(c, "UPDATE verification_operator_credentials SET revoked_at = ?, lifecycle_revision = 1 "
                     "WHERE credential_id = ?", (TS20B, CRED2)) == "ok"
        assert "UNIQUE" in tx(c, (CREDENTIAL, (CRED3, OP1, DIGEST1, TS20B, None, CRED2)))

        assert "credential records are permanent" in tx(
            c, "DELETE FROM verification_operator_credentials WHERE credential_id = ?", (CRED2,))
        events = c.execute("SELECT action, credential_id, related_credential_id FROM "
                           "verification_operator_identity_events ORDER BY rowid").fetchall()
        assert ("credential_revoked", CRED1, None) in events
        assert ("credential_rotated", CRED1, CRED2) in events
        assert ("credential_revoked", CRED2, None) in events
        assert clean(c)


def test_null_revision_bypass_is_refused(head_db):
    """Regression for the NULL-semantics bypass: a NULL identity revision must not satisfy the
    `IS 0` bootstrap shape (a plain `= 0` comparison on NULL yields NULL and would pass)."""
    with closing(connect(head_db)) as c:
        assert bootstrap_identity(c) == "ok"
        stmt = ("INSERT INTO verification_operator_identity_events (event_id, operator_id, credential_id, "
                "related_credential_id, identity_lifecycle_revision, credential_lifecycle_revision, actor, action, at) "
                "VALUES (?, ?, NULL, NULL, NULL, NULL, 'local_admin', 'first_operator_bootstrapped', ?)")
        msg = tx(c, (stmt, ("9" * 32, OP1, TS20)))
        assert "lifecycle event shape invalid" in msg or "ck_voe_shape" in msg
        assert c.execute("SELECT count(*) FROM verification_operator_identity_events").fetchone() == (1,)


# ===================================================================================================
# 4. The 0004 write guards that exist before any acceptance behavior (Gates 2+)
# ===================================================================================================

ACCEPTANCE = ("INSERT INTO verification_operator_acceptances (key_hash, intent_id, accepted_txid, "
              "accepted_output_pool, accepted_output_index) VALUES (?, ?, ?, ?, ?)")
REQUEST = ("INSERT INTO verification_operator_requests (key_hash, intent_id, accept, expected_version, "
           "result_state, result_version, outcome, reason, created_at) "
           "VALUES (?, ?, ?, ?, ?, ?, 'operator_resolved', NULL, ?)")
AUDIT = ("INSERT INTO verification_operator_acceptance_audit (key_hash, operator_id, credential_id, "
         "source_attempt_id) VALUES (?, ?, ?, ?)")


def test_acceptance_requests_and_operator_events_need_the_0004_chain(head_db):
    with closing(connect(head_db)) as c:
        assert bootstrap_identity(c) == "ok"
        assert tx(c, (CREDENTIAL, (CRED1, OP1, DIGEST1, TS20, None, None))) == "ok"
        assert to_review(c) == "ok"
        v = c.execute("SELECT version FROM donation_verifications WHERE intent_id = 'I1'").fetchone()[0]

        # an audit row that does not match the acceptance/record/attempt/credential is refused
        msg = tx(c, (ACCEPTANCE, (K1, "I1", T1, 4, 3)), (AUDIT, (K1, OP1, CRED1, "no-such-attempt")))
        assert "acceptance audit invalid" in msg

        # an accepting request without its audit row is refused by the 0004 guard
        msg = tx(c, (ACCEPTANCE, (K1, "I1", T1, 4, 3)), (REQUEST, (K1, "I1", 1, v, "confirmed", v + 1, TS)))
        assert "acceptance request audit missing" in msg

        # a decline needs no acceptance or audit row (its attribution is deliberately non-unique)
        assert tx(c, (REQUEST, (K1, "I1", 0, v, "expired", v + 1, TS)),
                  ("UPDATE donation_verifications SET state = 'expired', version = ? WHERE intent_id = 'I1'",
                   (v + 1,))) == "ok"

        # the matching decline event (NULL link, NULL reason) is accepted; other operator events are not
        decline_event = ("INSERT INTO verification_events (intent_id, at, actor, action, from_state, to_state, "
                         "reason, operator_request_hash) VALUES ('I1', ?, 'operator', 'verification.review_resolved', "
                         "'review', 'expired', NULL, NULL)", (TS,))
        assert tx(c, decline_event) == "ok"
        bogus = ("INSERT INTO verification_events (intent_id, at, actor, action, from_state, to_state, reason, "
                 "operator_request_hash) VALUES ('I1', ?, 'operator', 'verification.transition', 'review', "
                 "'expired', NULL, NULL)", (TS,))
        assert "operator verification event invalid" in tx(c, bogus)
        linked = ("INSERT INTO verification_events (intent_id, at, actor, action, from_state, to_state, reason, "
                  "operator_request_hash) VALUES ('I1', ?, 'operator', 'verification.review_resolved', 'review', "
                  "'confirmed', NULL, ?)", (TS, "f" * 64))
        assert "operator verification event invalid" in tx(c, linked)
        # control: a verifier event with no link is untouched by the 0004 guards
        verifier = ("INSERT INTO verification_events (intent_id, at, actor, action, from_state, to_state, reason) "
                    "VALUES ('I1', ?, 'verifier', 'verification.transition', 'pending', 'review', NULL)", (TS,))
        assert tx(c, verifier) == "ok"
        # an unlinked event may still be updated, but it can never gain a link after the fact
        assert "verification event immutable" in tx(
            c, "UPDATE verification_events SET operator_request_hash = ? WHERE actor = 'verifier'", ("f" * 64,))
        assert clean(c)


# ===================================================================================================
# 5. Downgrade (spec §10)
# ===================================================================================================


def test_empty_downgrade_restores_the_exact_0003_schema(tmp_path):
    p = tmp_path / "empty.db"
    m.upgrade_database(url(p), "head")
    result = m.downgrade_database(url(p), V3, confirm=True)
    assert result.performed and set(result.plan.tables) == set(OPERATOR_TABLES)
    assert version_of(p) == V3
    with closing(m.read_only_connection(p)) as c:
        assert m.diff_snapshots(m.revision_snapshot(V3), m.schema_snapshot(c)) == []
        assert m.schema_snapshot(c) == m.revision_snapshot(V3)
        cols = [r[1] for r in c.execute("PRAGMA table_info(verification_events)")]
        assert "operator_request_hash" not in cols
        assert c.execute("SELECT count(*) FROM sqlite_master WHERE name = 'ix_ve_intent'").fetchone() == (1,)
        assert c.execute("SELECT count(*) FROM sqlite_master WHERE name = 'ux_ve_operator_request_hash'"
                         ).fetchone() == (0,)
        assert clean(c)
    m.upgrade_database(url(p), "head")  # and back up again
    assert m.inspect_state(url(p)).kind == "current"


def test_downgrade_refused_while_identity_history_exists(head_db):
    with closing(connect(head_db)) as c:
        assert bootstrap_identity(c) == "ok"
    before = sha(head_db)
    for target in (V3, m.BASELINE_REVISION):
        for confirm in (False, True):
            with pytest.raises(m.SchemaError) as err:
                m.downgrade_database(url(head_db), target, confirm=confirm)
            assert err.value.code == "downgrade_refused_data_present"
    assert sha(head_db) == before and not (head_db.parent / "backups").exists()


def test_migration_downgrade_refuses_acceptance_history(head_db):
    """§10 at the migration level: an acceptance written with triggers off (an external writer)
    still blocks the 0004 downgrade before any DDL, even though the planner's table list alone
    would not name the acceptances table."""
    from alembic import command

    with closing(connect(head_db)) as c:
        saved = c.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' "
                          "AND name != 'tg_dv_created_height_fixed' ORDER BY rowid").fetchall()
        c.execute("PRAGMA foreign_keys = OFF")
        for name, _sql in saved:
            c.execute(f"DROP TRIGGER {name}")
        c.execute(ACCEPTANCE, (K1, "I1", T1, 4, 3))
        for _name, sql in saved:
            c.execute(sql)
        c.execute("PRAGMA foreign_keys = ON")
    before = sha(head_db)
    with pytest.raises(RuntimeError, match="cannot be downgraded"):
        command.downgrade(m.alembic_config(url(head_db)), V3)
    assert version_of(head_db) == V4 and sha(head_db) == before
    with closing(m.read_only_connection(head_db)) as c:
        assert set(OPERATOR_TABLES) <= set(m.user_tables(c))
