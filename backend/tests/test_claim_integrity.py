"""E2.3.1 audit fixes M2 and L5: foreign-key enforcement, the fail-closed claim-integrity check,
and the classification of locked versus unreadable databases.

Temporary synthetic SQLite databases only. "External writer" below means a program that opens
the file with SQLite's default `foreign_keys = OFF` (as the sqlite3 shell does). The check
DETECTS what such a writer left behind; nothing here can stop it from writing.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db as app_db
from app import db_admin
from app import migrations as m
from app.main import create_app
from tests.conftest import make_settings
from tests.test_output_claims_schema import (
    ACCEPTANCE, INTENTS, K1, T1, TS, connect, seed, sha, to_review, url, verifier_confirm,
)

SECRETS = (T1, K1, "I1", "I2")  # synthetic identities that must never appear in an error


@pytest.fixture
def head_db(tmp_path) -> Path:
    p = tmp_path / "test.db"  # the name make_settings uses, so the app can start on it
    m.upgrade_database(url(p), "head")
    seed(p)
    return p


def external_writer(p: Path) -> sqlite3.Connection:
    c = sqlite3.connect(p, isolation_level=None)
    assert c.execute("PRAGMA foreign_keys").fetchone() == (0,)  # SQLite's default
    return c


def orphan_claim(p: Path) -> None:
    """An applied attempt and its claim, committed without the record pointer the deferred
    foreign key requires (possible only with foreign keys off)."""
    with closing(external_writer(p)) as c:
        c.execute("INSERT INTO verification_attempts (attempt_id, intent_id, triggered_by, started_at, base_version, "
                  "finished_at, outcome, status, verified_at, txid, output_pool, output_index, transition_from, "
                  "transition_to) VALUES ('a1', 'I1', 'sweep', ?, 0, ?, 'applied', 'confirmed', ?, ?, 4, 0, 'pending', "
                  "'confirmed')", (TS, TS, TS, T1))
        c.execute("INSERT INTO verification_output_claims VALUES (?, 4, 0, 'I1', 'verifier', 'a1', NULL, ?)", (T1, TS))


def orphan_acceptance(p: Path) -> None:
    """An acceptance committed without its operator request (deferred foreign key)."""
    with closing(connect(p)) as c:
        assert to_review(c, "I2", (T1, 4, 3)) == "ok"
    with closing(external_writer(p)) as c:
        c.execute(ACCEPTANCE, (K1, "I2", T1, 4, 3))


def assert_safe(text: str, p: Path) -> None:
    for s in SECRETS:
        assert s not in text
    assert str(p.parent) not in text and "[SQL" not in text and "parameters" not in text


# --- connections enable foreign keys ---------------------------------------------------------------


def test_application_and_store_connections_enforce_foreign_keys(head_db):
    engine = app_db.init_engine(url(head_db))
    try:
        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
    finally:
        engine.dispose()
    store_engine = app_db.create_verification_engine(url(head_db))
    try:
        with store_engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
    finally:
        store_engine.dispose()


def test_administrative_read_connections_enable_foreign_keys(head_db):
    with closing(m.read_only_connection(head_db)) as c:
        assert c.execute("PRAGMA foreign_keys").fetchone() == (1,)


def test_migration_runner_is_the_documented_exception_and_checks_after_each_step(head_db):
    """Migrations run with foreign keys OFF (SQLite cannot switch it inside the one migration
    transaction, and batch table rebuilds need it off); `PRAGMA foreign_key_check` runs after
    every step instead and rolls the run back on any violation."""
    engine = m.migration_engine(url(head_db))
    try:
        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 0
    finally:
        engine.dispose()
    # The compensating check is behavioural and tested in
    # tests/test_migrations.py::test_revision_leaving_foreign_key_violation_is_rolled_back.
    assert callable(m.check_foreign_keys_after_step)


def test_application_writes_cannot_commit_an_orphan_claim(head_db):
    """With foreign keys on (every application connection) the deferred key refuses at COMMIT."""
    with closing(connect(head_db)) as c:
        c.execute("BEGIN IMMEDIATE")
        c.execute("INSERT INTO verification_attempts (attempt_id, intent_id, triggered_by, started_at, base_version, "
                  "finished_at, outcome, status, verified_at, txid, output_pool, output_index, transition_from, "
                  "transition_to) VALUES ('a1', 'I1', 'sweep', ?, 0, ?, 'applied', 'confirmed', ?, ?, 4, 0, 'pending', "
                  "'confirmed')", (TS, TS, TS, T1))
        c.execute("INSERT INTO verification_output_claims VALUES (?, 4, 0, 'I1', 'verifier', 'a1', NULL, ?)", (T1, TS))
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
            c.execute("COMMIT")
        c.execute("ROLLBACK")
        assert c.execute("SELECT count(*) FROM verification_output_claims").fetchone() == (0,)


# --- the integrity check -----------------------------------------------------------------------------


def test_clean_database_passes_startup_and_admin_check(head_db, capsys):
    with closing(connect(head_db)) as c:
        assert verifier_confirm(c, "I1", T1) == "ok"
    m.check_claim_integrity(url(head_db))
    assert m.ensure_schema(url(head_db)).kind == "current"
    assert db_admin.main(["check"], database_url=url(head_db)) == 0
    assert "claim integrity: no foreign-key violations" in capsys.readouterr().out
    with TestClient(create_app(make_settings(head_db.parent))) as client:
        assert client.get("/api/health").status_code == 200


@pytest.mark.parametrize("make, table", [(orphan_claim, "verification_output_claims"),
                                         (orphan_acceptance, "verification_operator_acceptances")])
def test_orphan_rows_are_detected_and_refused_everywhere(head_db, make, table, capsys):
    make(head_db)
    before = sha(head_db)
    with pytest.raises(m.SchemaError) as err:
        m.check_claim_integrity(url(head_db))
    assert err.value.code == "claim_integrity_violation" and f"{table}: 1" in str(err.value)
    assert_safe(str(err.value), head_db)
    # startup refuses (ensure_schema, and the real application lifespan)
    with pytest.raises(m.SchemaError) as err:
        m.ensure_schema(url(head_db))
    assert err.value.code == "claim_integrity_violation"
    with pytest.raises(m.SchemaError) as err:
        with TestClient(create_app(make_settings(head_db.parent))):
            pass
    assert err.value.code == "claim_integrity_violation"
    # the administrative check refuses
    assert db_admin.main(["check"], database_url=url(head_db)) == 1
    out = capsys.readouterr().out
    assert "REFUSED [claim_integrity_violation]" in out
    assert_safe(out, head_db)
    assert sha(head_db) == before  # detection never writes


def test_check_runs_on_a_database_behind_head(tmp_path, capsys):
    """`db_admin check` on a 0002 database (no claim tables yet) passes."""
    p = tmp_path / "behind.db"
    m.upgrade_database(url(p), "0002_verification_state")
    assert db_admin.main(["check"], database_url=url(p)) == 0
    assert "state: behind" in capsys.readouterr().out


# --- locked versus unreadable ----------------------------------------------------------------------


@pytest.fixture
def short_reads(monkeypatch):
    monkeypatch.setattr(m, "READ_TIMEOUT_S", 0.05)


@pytest.fixture
def locked(head_db):
    """Another connection holds an EXCLUSIVE lock: readers get SQLITE_BUSY."""
    c = sqlite3.connect(head_db, isolation_level=None)
    c.execute("BEGIN EXCLUSIVE")
    yield head_db
    c.execute("ROLLBACK")
    c.close()


@pytest.mark.parametrize("call", [
    lambda u: m.inspect_state(u),
    lambda u: m.ensure_schema(u),
    lambda u: m.check_claim_integrity(u),
    lambda u: m.plan_downgrade(u, "0002_verification_state"),
])
def test_a_locked_database_is_reported_as_locked(locked, short_reads, call):
    with pytest.raises(m.SchemaError) as err:
        call(url(locked))
    assert err.value.code == "database_locked"
    text = str(err.value)
    assert "Restore" not in text and "OperationalError" not in text and "database is locked" not in text
    assert_safe(text, locked)


def test_a_locked_database_is_reported_as_locked_by_the_upgrade_preflight(tmp_path, short_reads, monkeypatch):
    p = tmp_path / "behind.db"
    m.upgrade_database(url(p), "0002_verification_state")
    real = m.inspect_state
    holder = {}

    def inspect_then_lock(*a, **k):  # the state is read first; the lock arrives before the checks run
        state = real(*a, **k)
        holder["c"] = sqlite3.connect(p, isolation_level=None)
        holder["c"].execute("BEGIN EXCLUSIVE")
        return state

    monkeypatch.setattr(m, "inspect_state", inspect_then_lock)
    try:
        with pytest.raises(m.SchemaError) as err:
            m.upgrade_preflight(url(p))
    finally:
        holder["c"].execute("ROLLBACK")
        holder["c"].close()
    assert err.value.code == "database_locked" and "Restore" not in str(err.value)


def test_admin_commands_report_a_locked_database(locked, short_reads, capsys):
    for command in (["status"], ["check"], ["upgrade"], ["downgrade", "--to", "0002_verification_state"]):
        assert db_admin.main(command, database_url=url(locked)) == 1
        out = capsys.readouterr().out
        assert "REFUSED [database_locked]" in out and "Restore" not in out, command


def test_an_unreadable_file_is_still_unreadable(tmp_path, short_reads):
    p = tmp_path / "garbage.db"
    p.write_bytes(b"this is not an SQLite database" * 200)
    for call in (m.inspect_state, m.upgrade_preflight, m.ensure_schema):
        with pytest.raises(m.SchemaError) as err:
            call(url(p))
        assert err.value.code == "database_unreadable", call.__name__
        assert "DatabaseError" in str(err.value) and "file is not a database" not in str(err.value)
    with pytest.raises(m.SchemaError) as err:
        m.check_claim_integrity(url(p))
    assert err.value.code == "database_unreadable"


def test_lock_classification_uses_the_sqlite_error_code():
    busy = sqlite3.OperationalError("anything")
    busy.sqlite_errorname = "SQLITE_BUSY_SNAPSHOT"
    assert m.is_locked_error(busy)
    corrupt = sqlite3.DatabaseError("file is not a database")
    corrupt.sqlite_errorname = "SQLITE_NOTADB"
    assert not m.is_locked_error(corrupt)
    assert m.is_locked_error(sqlite3.OperationalError("database is locked"))  # older drivers: message


assert len(INTENTS) >= 2  # the fixtures above use I1 and I2
