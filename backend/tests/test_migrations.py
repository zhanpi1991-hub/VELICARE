"""Phase E2.1: schema migrations, startup enforcement, adoption, foreign keys, batch mode.

Every database here is a fresh temporary file under pytest's tmp_path. The real demo database is
never opened (see the guard in conftest.py, which is itself tested at the bottom of this file).
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import textwrap
from contextlib import closing
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

import app.models  # noqa: F401
from app import db_admin
from app import migrations as m
from app.db import Base
from app.main import create_app
from tests.conftest import DEMO_DB, make_settings, targets_demo_db

BACKEND = Path(__file__).resolve().parent.parent

# SHA-256 of each table's CREATE TABLE text as `Base.metadata.create_all` produced it before E2.1
# (commit 35ab2be). The demo database created by that code has exactly this schema. The baseline
# migration must reproduce it byte for byte, now and after any later model change.
FROZEN_BASELINE_DDL = {
    "audit_events": "039fe3dfbc7870fedf011ae92cb425c5af34ff60a6cf8acdfeb4218157644a42",
    "campaign_updates": "45ef85182ad9cd0778eec2d69b717284aff2191e11f9bcd436780922d1d0bec9",
    "campaigns": "d430424b3e8d763df4595935e23095a7cd00e8ece6663802dd533375ca75250a",
    "credential_records": "c21f9d82107927b0a4849ec8f25f92c3010d20b4e32fb7d6408714f23cb5bbb8",
    "donation_intents": "f82ab8a6d71cd2166898570e68491c6e2057cc43e01bcc8638fd351ad59d6edc",
    "organizations": "44bffe7df6105637966d2880a6cf3555eca6eed82589f2a593a36667cf54401a",
    "presentation_challenges": "3aef65213ad1f5aa89bed778f845782cece44844d4caef0a33652297e63a8e9a",
}

# Phase E2.2: SHA-256 of the objects revision 0002_verification_state creates (frozen with it).
VERIFICATION_REVISION = "0002_verification_state"
FROZEN_0002_DDL = {
    "donation_verifications": "5c0e5b769766797ec07ea416035a71a764b153c2b225f34b73df53de09331871",
    "tg_dv_created_height_fixed": "0897f3860882f862424e6980cc2a74165e4aec7999f8c1f3d0eff10da4ae804c",
    "verification_attempts": "39128cb64c220a0f69d9b538febd848db1aa95290b0909c34ac3bcfca70733d1",
    "verification_events": "d3374e10d6cb1b285902e687c72ab1ff85d65c9e9f79a2b532cd1d4f8b0f3ad5",
    "verification_operator_requests": "c6c0f727673c8902d8541b5bd0030dcdb047e0b2163eaebe59c9741a3973b713",
}
# Phase E2.3.1: SHA-256 of the objects revision 0003_output_claims creates (frozen with it).
CLAIMS_REVISION = "0003_output_claims"
FROZEN_0003_DDL = {
    "tg_dv_claim_insert": "ef3fbcd2c472d2f6355601924b743189cc55c43e2e09b4236e4adaa54a25d201",
    "tg_dv_claim_update": "4d9bba2bae72a4bf806f60a1e051842ee24a303872d7884e47b3a9f495b51bbb",
    "tg_dv_identity_insert": "b41d22a4cb4aa3d5bcd0b43d5f067d43d1d340549f511774f40db85d44cda751",
    "tg_dv_identity_update": "6d620e1a714b88a32e6f02c3eb5de70bfc56fb1f8791305583c606c83c6412af",
    "tg_va_claim_frozen": "06d3c0886d6da7ba5b0754359ada7ecca02c10d238afc1b4275406cda609e5bc",
    "tg_va_claim_kept": "2a049b69d84a74d56b9af53a6af3d716bfc04b3333ad0c377a93efed50008f57",
    "tg_voa_insert": "223e1026dc25fed0e62269908759c4bf369c2ea4cc3fea9f15793dd5010fcf13",
    "tg_voa_no_delete": "aa6e9d7542744f34f6d4b2ab8aa63df4a2fe08c6bab54ad19cb1a0275d1311a6",
    "tg_voa_no_update": "94e43788bbe850efbc45b6f8dee4ec3aba66315582e8aaca4359682040c2bd72",
    "tg_voc_no_delete": "e8cc993b9467dddc26d5ce7d732d4b4e0e1e8de3496bdb1dc9ef41e98b79e713",
    "tg_voc_no_update": "8602772dfc6726b2a8ba54dd190d6f622426e48abb54a71e7d604e53cf6a683e",
    "tg_voc_provenance": "dfedc51e10081c6de6a1632c4bf0bb303546f2bfd28ca206d8212818f9f67efc",
    "tg_vor_insert": "059cfd3e562cfd7cb7beb187f2d51e004c73cfd2ad383d322dc7ba23569d682c",
    "tg_vor_no_delete": "cf4fe712ac6a3585591d43e4622a365b7262caa9421516176da7554a10806121",
    "tg_vor_no_update": "4f283e9c602c48914e2828d09f2b881f10ed6f0e0b079df665039f4bb0d9ea15",
    "verification_operator_acceptances": "a6f55551de6bfd8f1825da0331bab68420b4fecc057ddb54a73a74a350ff6dd5",
    "verification_output_claims": "0670d83a91e614b36019484f427b9d34e4bc9fcc0d100373d0c6c10822fc6005",
}
# Phase E2.3.3 (Gate 1): SHA-256 of the objects revision 0004_operator_acceptance creates or
# rebuilds (frozen with it). verification_events carries its NEW (0004) definition here; the 0002
# hash above remains the frozen definition at revisions 0002-0003. Values are computed from a
# fresh head database in the disposable verification checkout and recorded here verbatim.
OPERATOR_ACCEPTANCE_REVISION = "0004_operator_acceptance"
FROZEN_0004_DDL = {
    "tg_vo_acceptance_audit_delete": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_acceptance_audit_insert": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_acceptance_audit_update": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_attempt_acceptance_delete": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_attempt_acceptance_update": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_credential_delete": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_credential_insert": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_credential_revoked_event": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_credential_rotated_event": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_credential_update": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_event_operator_insert": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_identity_bootstrap_event": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_identity_delete": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_identity_insert": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_identity_lifecycle_event": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_identity_update": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_lifecycle_event_credential_state": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_lifecycle_event_delete": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_lifecycle_event_identity_state": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_lifecycle_event_insert": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_lifecycle_event_rotation": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_lifecycle_event_update": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_request_acceptance_audit_insert": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_verification_event_delete": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "tg_vo_verification_event_update": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "verification_events": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "verification_operator_acceptance_audit": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "verification_operator_credentials": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "verification_operator_identities": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
    "verification_operator_identity_events": "TO_BE_COMPUTED_IN_DISPOSABLE_CHECKOUT",
}
HEAD = m.head_revision()


# --- helpers -----------------------------------------------------------------------------------


def url_for(path: Path) -> str:
    return f"sqlite:///{path.as_posix()}"


def fingerprint(path: Path):
    st = path.stat()
    return hashlib.sha256(path.read_bytes()).hexdigest(), st.st_size, st.st_mtime_ns


def ro(path: Path) -> sqlite3.Connection:
    return m.read_only_connection(path)


def tables(path: Path) -> list[str]:
    with closing(ro(path)) as c:
        return m.user_tables(c)


def version_rows(path: Path) -> list[str]:
    with closing(ro(path)) as c:
        if m.VERSION_TABLE not in m.user_tables(c):
            return []
        return [r[0] for r in c.execute(f"SELECT version_num FROM {m.VERSION_TABLE}")]


def write(path: Path, *statements: str, foreign_keys: bool = False) -> None:
    """Direct synthetic writes to a temporary test database."""
    with closing(sqlite3.connect(path)) as c:
        c.execute(f"PRAGMA foreign_keys = {'ON' if foreign_keys else 'OFF'}")
        for s in statements:
            c.execute(s)
        c.commit()


SYNTHETIC_ROWS = (
    "INSERT INTO organizations VALUES ('org-synthetic','Synthetic Org','https://example.invalid','Nowhere',"
    "'GLOBAL','synthetic','unverified',NULL,NULL,NULL,0)",
    "INSERT INTO campaigns (id, organization_id, title, summary, category, region, countries, listing_type,"
    " source_status, accepts_veilcare_donations) VALUES ('camp-synthetic','org-synthetic','Synthetic','s',"
    "'water','Nowhere','GLOBAL','demonstration','demonstration_only',1)",
    "INSERT INTO campaign_updates (campaign_id, date, kind, title, body, is_demo) VALUES "
    "('camp-synthetic','2026-12-12','update','t','b',1)",
    "INSERT INTO donation_intents (id, campaign_id, amount_zat, network, mode, reference, status, created_at,"
    " expires_at, confirmed_at, confirmation_method, receipt_token_hash) VALUES ('intent-synthetic',"
    "'camp-synthetic',1000,'testnet','simulated','SYNTHREF0001','confirmed','2026-12-12 00:00:00',"
    "'2026-12-12 01:00:00','2026-12-12 00:10:00','simulation','" + "0" * 64 + "')",
    "INSERT INTO audit_events (at, actor, action, subject_type, subject_id, detail, prev_hash, hash) VALUES "
    "('2026-12-12 00:00:00','system','seed.loaded','dataset','initial','synthetic','" + "0" * 64 + "','" + "1" * 64 + "')",
)


@pytest.fixture
def fresh_db(tmp_path) -> Path:
    path = tmp_path / "fresh.db"
    m.upgrade_database(url_for(path), "head")
    return path


@pytest.fixture
def legacy_db(tmp_path) -> Path:
    """A synthetic database shaped like one created before E2.1: the baseline schema (proved equal
    to the old create_all output by FROZEN_BASELINE_DDL) with no version table, plus a few rows."""
    path = tmp_path / "legacy" / "veilcare.db"
    path.parent.mkdir()
    m.upgrade_database(url_for(path), m.BASELINE_REVISION)
    write(path, f"DROP TABLE {m.VERSION_TABLE}", *SYNTHETIC_ROWS, foreign_keys=True)
    assert m.inspect_state(url_for(path)).kind == "unversioned"
    return path


def script_dir_with(tmp_path: Path, revisions: dict[str, str]) -> Path:
    """A copy of the real migrations folder plus test-only revisions (never shipped). In a
    revision body, `__HEAD__` stands for the real head, so test revisions always chain onto it."""
    target = tmp_path / "migrations_copy"
    shutil.copytree(m.MIGRATIONS_DIR, target, ignore=shutil.ignore_patterns("__pycache__"))
    for name, body in revisions.items():
        body = textwrap.dedent(body).replace("__HEAD__", HEAD)
        (target / "versions" / f"{name}.py").write_text(body, encoding="utf-8")
    return target


# --- baseline and fresh databases -----------------------------------------------------------


def test_head_is_single_and_known():
    assert m.head_revision() == OPERATOR_ACCEPTANCE_REVISION
    assert m.known_revisions() == {m.BASELINE_REVISION, VERIFICATION_REVISION, CLAIMS_REVISION,
                                   OPERATOR_ACCEPTANCE_REVISION}


def test_baseline_ddl_is_frozen(fresh_db):
    with closing(ro(fresh_db)) as c:
        ddl = dict(c.execute("SELECT name, sql FROM sqlite_master WHERE type IN ('table','trigger') "
                             "AND name != 'alembic_version'"))
    hashes = {n: hashlib.sha256(s.encode()).hexdigest() for n, s in ddl.items()}
    assert {n: h for n, h in hashes.items() if n in FROZEN_BASELINE_DDL} == FROZEN_BASELINE_DDL
    assert {n: h for n, h in hashes.items() if n not in FROZEN_BASELINE_DDL} == \
        FROZEN_0002_DDL | FROZEN_0003_DDL | FROZEN_0004_DDL


def test_revision_0002_alone_is_still_frozen(tmp_path):
    """0003 adds objects only: at 0002 the database is exactly what 0002 created."""
    path = tmp_path / "at_0002.db"
    m.upgrade_database(url_for(path), VERIFICATION_REVISION)
    with closing(ro(path)) as c:
        ddl = dict(c.execute("SELECT name, sql FROM sqlite_master WHERE type IN ('table','trigger') "
                             "AND name != 'alembic_version'"))
    hashes = {n: hashlib.sha256(s.encode()).hexdigest() for n, s in ddl.items()}
    assert {n: h for n, h in hashes.items() if n not in FROZEN_BASELINE_DDL} == FROZEN_0002_DDL


def test_revision_0003_alone_is_still_frozen(tmp_path):
    """0004 rebuilds verification_events only when it runs: at 0003 the database is exactly what
    revisions 0002 and 0003 created (verification_events still has its frozen 0002 definition)."""
    path = tmp_path / "at_0003.db"
    m.upgrade_database(url_for(path), CLAIMS_REVISION)
    with closing(ro(path)) as c:
        ddl = dict(c.execute("SELECT name, sql FROM sqlite_master WHERE type IN ('table','trigger') "
                             "AND name != 'alembic_version'"))
    hashes = {n: hashlib.sha256(s.encode()).hexdigest() for n, s in ddl.items()}
    assert {n: h for n, h in hashes.items() if n not in FROZEN_BASELINE_DDL} == FROZEN_0002_DDL | FROZEN_0003_DDL


def test_fresh_migration_schema_equals_create_all(tmp_path, fresh_db):
    reference = tmp_path / "create_all.db"
    engine = create_engine(url_for(reference))
    Base.metadata.create_all(engine)
    engine.dispose()
    with closing(ro(fresh_db)) as a, closing(ro(reference)) as b:
        assert m.diff_snapshots(m.schema_snapshot(b), m.schema_snapshot(a)) == []
        assert m.schema_snapshot(a) == m.schema_snapshot(b)


def test_compare_metadata_reports_no_drift(fresh_db):
    engine = create_engine(url_for(fresh_db))
    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn, opts={"compare_type": True})
        assert compare_metadata(ctx, Base.metadata) == []
    engine.dispose()


def test_fresh_database_is_versioned_at_head(fresh_db):
    assert version_rows(fresh_db) == [HEAD]
    state = m.inspect_state(url_for(fresh_db))
    assert state.kind == "current" and state.revision == state.head


def test_ensure_schema_creates_missing_and_empty_databases(tmp_path):
    missing = tmp_path / "missing.db"
    assert m.ensure_schema(url_for(missing)).kind == "current"
    empty = tmp_path / "empty.db"
    empty.touch()
    assert m.ensure_schema(url_for(empty)).kind == "current"
    with closing(sqlite3.connect(tmp_path / "no_tables.db")) as c:
        c.execute("PRAGMA user_version = 0")  # creates a valid file with no tables
        c.commit()
    assert m.ensure_schema(url_for(tmp_path / "no_tables.db")).kind == "current"


def test_ensure_schema_is_idempotent_and_read_only_at_head(fresh_db):
    before = fingerprint(fresh_db)
    assert m.ensure_schema(url_for(fresh_db)).kind == "current"
    assert m.ensure_schema(url_for(fresh_db)).kind == "current"
    assert fingerprint(fresh_db) == before


def test_app_starts_and_seeds_on_fresh_database(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as client:
        assert client.get("/api/health").json()["status"] == "ok"
        assert len(client.get("/api/campaigns").json()) > 0
    assert version_rows(tmp_path / "test.db") == [HEAD]


def test_baseline_cannot_be_downgraded(fresh_db):
    from alembic import command

    with pytest.raises(RuntimeError, match="cannot be downgraded"):
        command.downgrade(m.alembic_config(url_for(fresh_db)), "base")
    # one transaction for the whole run: 0002's, 0003's and 0004's (empty) tables were not dropped either
    assert version_rows(fresh_db) == [HEAD]
    assert len(tables(fresh_db)) == 18


# --- startup enforcement ---------------------------------------------------------------------


def test_startup_refuses_unversioned_database_without_writing(tmp_path, legacy_db):
    before = fingerprint(legacy_db)
    settings = make_settings(tmp_path, database_url=url_for(legacy_db))
    with pytest.raises(m.SchemaError) as exc:
        with TestClient(create_app(settings)):
            pass
    assert exc.value.code == "database_not_adopted"
    assert "adopt-baseline" in exc.value.next_action
    assert str(tmp_path) not in str(exc.value) and legacy_db.as_posix() not in str(exc.value)
    assert fingerprint(legacy_db) == before
    assert m.VERSION_TABLE not in tables(legacy_db)


def test_startup_refuses_database_behind_head(tmp_path, fresh_db):
    scripts = script_dir_with(tmp_path, {"9001_test_noop": '''
        revision = "9001_test_noop"
        down_revision = "__HEAD__"
        def upgrade():
            pass
        def downgrade():
            pass
    '''})
    before = fingerprint(fresh_db)
    with pytest.raises(m.SchemaError) as exc:
        m.ensure_schema(url_for(fresh_db), script_location=scripts)
    assert exc.value.code == "database_behind" and "upgrade --confirm" in exc.value.next_action
    assert fingerprint(fresh_db) == before


@pytest.mark.parametrize("rows, code", [
    (["zzzz_unknown_revision"], "database_revision_unknown"),
    ([m.BASELINE_REVISION, "zzzz_second_row"], "version_table_invalid"),
    ([], "version_table_invalid"),
])
def test_startup_refuses_unknown_or_malformed_versions(fresh_db, rows, code):
    write(fresh_db, f"DELETE FROM {m.VERSION_TABLE}",
          *[f"INSERT INTO {m.VERSION_TABLE} VALUES ('{r}')" for r in rows])
    before = fingerprint(fresh_db)
    with pytest.raises(m.SchemaError) as exc:
        m.ensure_schema(url_for(fresh_db))
    assert exc.value.code == code
    assert fingerprint(fresh_db) == before


def test_startup_refuses_unreadable_file(tmp_path):
    path = tmp_path / "garbage.db"
    path.write_bytes(b"this is not an sqlite database" * 200)
    before = fingerprint(path)
    with pytest.raises(m.SchemaError) as exc:
        m.ensure_schema(url_for(path))
    assert exc.value.code == "database_unreadable"
    assert fingerprint(path) == before


@pytest.mark.parametrize("url", [
    "postgresql+psycopg://user@localhost/veilcare",
    "sqlite://",
    "sqlite:///:memory:",
    "sqlite:///file:x.db?mode=ro&uri=true",
    "not a url",
])
def test_non_file_sqlite_urls_are_refused(url):
    with pytest.raises(m.SchemaError) as exc:
        m.ensure_schema(url)
    assert exc.value.code == "unsupported_database"


def test_pre_e2_1_startup_path_still_works_on_adopted_database(legacy_db):
    """Rollback safety: older code ran create_all + seed; the extra version table is ignored."""
    assert m.adopt_baseline(url_for(legacy_db), confirm=True).performed
    engine = create_engine(url_for(legacy_db))
    Base.metadata.create_all(engine)
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM organizations")).scalar() == 1
    engine.dispose()
    assert version_rows(legacy_db) == [m.BASELINE_REVISION]


# --- adoption --------------------------------------------------------------------------------


def test_adoption_dry_run_changes_nothing(legacy_db):
    before = fingerprint(legacy_db)
    result = m.adopt_baseline(url_for(legacy_db), confirm=False)
    assert not result.performed and result.report.ok
    assert fingerprint(legacy_db) == before
    assert not (legacy_db.parent / "backups").exists()


def test_adoption_backs_up_stamps_and_preserves_data(tmp_path, legacy_db):
    with closing(ro(legacy_db)) as c:
        schema_before, counts_before = m.schema_snapshot(c), m.row_counts(c)
    result = m.adopt_baseline(url_for(legacy_db), confirm=True)
    assert result.performed
    assert version_rows(legacy_db) == [m.BASELINE_REVISION]
    with closing(ro(legacy_db)) as c:
        assert m.schema_snapshot(c) == schema_before
        assert m.row_counts(c) == counts_before
    backup = legacy_db.parent / "backups" / result.backup.file_name
    assert backup.is_file() and hashlib.sha256(backup.read_bytes()).hexdigest() == result.backup.sha256
    with closing(ro(backup)) as c:
        assert m.VERSION_TABLE not in m.user_tables(c) and m.row_counts(c) == counts_before
    manifest = (legacy_db.parent / "backups" / "manifest.txt").read_text(encoding="utf-8")
    assert result.backup.file_name in manifest and str(tmp_path) not in manifest
    # adopted at the baseline, it is now behind the code: startup refuses until it is upgraded
    with pytest.raises(m.SchemaError) as exc:
        with TestClient(create_app(make_settings(tmp_path, database_url=url_for(legacy_db)))):
            pass
    assert exc.value.code == "database_behind"
    m.upgrade_database(url_for(legacy_db), "head")
    with closing(ro(legacy_db)) as c:
        assert m.row_counts(c) == counts_before | {t: 0 for t in
                                                   FROZEN_0002_DDL | FROZEN_0003_DDL | FROZEN_0004_DDL
                                                   if not t.startswith("tg_")}
    with TestClient(create_app(make_settings(tmp_path, database_url=url_for(legacy_db)))) as client:
        assert client.get("/api/health").status_code == 200


def test_adoption_refuses_twice(legacy_db):
    m.adopt_baseline(url_for(legacy_db), confirm=True)
    before = fingerprint(legacy_db)
    with pytest.raises(m.SchemaError) as exc:
        m.adopt_baseline(url_for(legacy_db), confirm=True)
    assert exc.value.code == "already_versioned"
    assert fingerprint(legacy_db) == before


def test_adoption_refuses_fresh_database(tmp_path):
    with pytest.raises(m.SchemaError) as exc:
        m.adopt_baseline(url_for(tmp_path / "none.db"), confirm=True)
    assert exc.value.code == "nothing_to_adopt"
    assert not (tmp_path / "none.db").exists()


SCHEMA_TAMPERING = {
    "extra_column": ["ALTER TABLE campaigns ADD COLUMN extra TEXT"],
    "extra_index": ["CREATE INDEX ix_extra ON donation_intents (status)"],
    "extra_table": ["CREATE TABLE extra (id INTEGER PRIMARY KEY)"],
    "missing_unique": [
        "CREATE TABLE t AS SELECT * FROM credential_records", "DROP TABLE credential_records",
        "CREATE TABLE credential_records (jti VARCHAR(64) NOT NULL, credential_type VARCHAR(80) NOT NULL, "
        "issued_at DATETIME NOT NULL, expires_at DATETIME NOT NULL, revoked BOOLEAN NOT NULL)",
        "DROP TABLE t",
    ],
    "changed_type": [
        "DROP TABLE presentation_challenges",
        "CREATE TABLE presentation_challenges (nonce TEXT NOT NULL, audience VARCHAR(200) NOT NULL, "
        "purpose VARCHAR(80) NOT NULL, created_at DATETIME NOT NULL, used BOOLEAN NOT NULL, PRIMARY KEY (nonce))",
    ],
}


@pytest.mark.parametrize("case", sorted(SCHEMA_TAMPERING))
def test_adoption_refuses_schema_differences(legacy_db, case):
    write(legacy_db, *SCHEMA_TAMPERING[case])
    before = fingerprint(legacy_db)
    with pytest.raises(m.SchemaError) as exc:
        m.adopt_baseline(url_for(legacy_db), confirm=True)
    assert exc.value.code == "adoption_preflight_failed" and "schema" in str(exc.value)
    assert fingerprint(legacy_db) == before
    assert m.VERSION_TABLE not in tables(legacy_db)
    assert not (legacy_db.parent / "backups").exists()


def test_adoption_refuses_foreign_key_violation_without_showing_data(legacy_db):
    write(legacy_db, "INSERT INTO campaign_updates (campaign_id, date, kind, title, body, is_demo) VALUES "
                     "('no-such-campaign','2026-12-12','update','SECRET-TITLE','SECRET-BODY',1)")
    before = fingerprint(legacy_db)
    with pytest.raises(m.SchemaError) as exc:
        m.adopt_baseline(url_for(legacy_db), confirm=True)
    message = str(exc.value)
    assert exc.value.code == "adoption_preflight_failed" and "campaign_updates (1)" in message
    assert "SECRET" not in message and "no-such-campaign" not in message
    assert fingerprint(legacy_db) == before and m.VERSION_TABLE not in tables(legacy_db)


def test_adoption_refuses_corrupted_file(legacy_db):
    data = legacy_db.read_bytes()
    legacy_db.write_bytes(data[: len(data) // 2])
    before = fingerprint(legacy_db)
    with pytest.raises(m.SchemaError) as exc:
        m.adopt_baseline(url_for(legacy_db), confirm=True)
    assert exc.value.code in ("database_unreadable", "adoption_preflight_failed")
    assert fingerprint(legacy_db) == before


def test_adoption_stops_if_backup_fails(legacy_db):
    (legacy_db.parent / "backups").write_text("a file where the backups folder should be")
    before = fingerprint(legacy_db)
    with pytest.raises(m.SchemaError) as exc:
        m.adopt_baseline(url_for(legacy_db), confirm=True)
    assert exc.value.code == "backup_failed"
    assert fingerprint(legacy_db) == before and m.VERSION_TABLE not in tables(legacy_db)


def test_adoption_refuses_locked_database(legacy_db):
    holder = sqlite3.connect(legacy_db, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")  # another process holding the write lock
    try:
        with pytest.raises(m.SchemaError) as exc:
            m.adopt_baseline(url_for(legacy_db), confirm=True, busy_timeout_ms=200)
        assert exc.value.code == "database_locked" and "Stop the backend" in exc.value.next_action
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert m.VERSION_TABLE not in tables(legacy_db)


def test_backups_are_never_overwritten(legacy_db, monkeypatch):
    class FrozenDatetime:
        @staticmethod
        def now(tz=None):
            return datetime(2026, 12, 12, 0, 0, 0, tzinfo=tz)

    monkeypatch.setattr(m, "datetime", FrozenDatetime)
    first = m.backup_database(url_for(legacy_db), label="manual")
    with pytest.raises(m.SchemaError) as exc:
        m.backup_database(url_for(legacy_db), label="manual")
    assert exc.value.code == "backup_failed"
    assert hashlib.sha256((legacy_db.parent / "backups" / first.file_name).read_bytes()).hexdigest() == first.sha256


def test_backup_of_missing_database_leaves_nothing_behind(tmp_path, capsys):
    url = url_for(tmp_path / "missing.db")
    with pytest.raises(m.SchemaError) as exc:
        m.backup_database(url, label="manual")
    assert exc.value.code == "database_missing"
    for argv in (["backup"], ["backup", "--confirm"]):
        code, out = run_admin(capsys, *argv, url=url)
        assert code == 1 and "REFUSED [database_missing]" in out
    assert list(tmp_path.iterdir()) == []


def test_unopenable_database_path_is_explained(tmp_path):
    with pytest.raises(m.SchemaError) as exc:
        m.ensure_schema(url_for(tmp_path / "no" / "such" / "folder" / "x.db"))
    assert exc.value.code == "database_unavailable" and "folder" in exc.value.next_action
    assert str(tmp_path) not in str(exc.value)


# --- foreign keys (decision D1) ------------------------------------------------------------


def test_application_connections_enforce_foreign_keys(tmp_path):
    from app.db import get_engine, session_factory
    from app.models import DonationIntent

    with TestClient(create_app(make_settings(tmp_path))):
        with get_engine().connect() as conn:
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        db = session_factory()()
        try:
            db.add(DonationIntent(
                id="intent-orphan", campaign_id="no-such-campaign", amount_zat=1, network="testnet",
                mode="simulated", reference="ORPHANREF001", status="awaiting_payment",
                created_at=datetime(2026, 12, 12), expires_at=datetime(2026, 12, 12, 1),
                receipt_token_hash="0" * 64))
            with pytest.raises(IntegrityError):
                db.commit()
        finally:
            db.rollback()
            db.close()


def test_enforcement_does_not_repair_existing_rows(tmp_path, fresh_db):
    """Turning enforcement on checks new writes only; an orphan stored earlier stays and is found."""
    write(fresh_db, *SYNTHETIC_ROWS[:2],
          "INSERT INTO campaign_updates (campaign_id, date, kind, title, body, is_demo) VALUES "
          "('no-such-campaign','2026-12-12','update','t','b',1)")
    with TestClient(create_app(make_settings(tmp_path, database_url=url_for(fresh_db)))) as client:
        assert client.get("/api/health").status_code == 200
    with closing(ro(fresh_db)) as c:
        assert m.foreign_key_violations(c) == [("campaign_updates", 1, "campaigns")]


def test_migration_connections_keep_foreign_keys_off(fresh_db):
    engine = m.migration_engine(url_for(fresh_db))
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 0
    engine.dispose()


# --- SQLite batch-mode compatibility (test-only revisions, never shipped) ------------------


BATCH_REVISION = '''
    import sqlalchemy as sa
    from alembic import op

    revision = "9001_test_batch"
    down_revision = "__HEAD__"

    def upgrade():
        with op.batch_alter_table("donation_intents", recreate="always") as batch:
            batch.create_check_constraint("ck_test_txid_lowercase", "txid IS NULL OR txid = lower(txid)")
        op.create_index("ux_test_txid", "donation_intents", ["txid"], unique=True)
        op.create_index("ix_test_operator_events", "audit_events", ["actor"],
                        sqlite_where=sa.text("actor = 'operator'"))

    def downgrade():
        op.drop_index("ix_test_operator_events", table_name="audit_events")
        op.drop_index("ux_test_txid", table_name="donation_intents")
        with op.batch_alter_table("donation_intents", recreate="always") as batch:
            batch.drop_constraint("ck_test_txid_lowercase", type_="check")
'''


def _adopted_synthetic(tmp_path: Path, scripts: Path) -> Path:
    path = tmp_path / "batch.db"
    m.upgrade_database(url_for(path), m.BASELINE_REVISION, script_location=scripts)
    write(path, *SYNTHETIC_ROWS, foreign_keys=True)
    return path


def test_batch_mode_recreates_table_and_keeps_constraints(tmp_path):
    scripts = script_dir_with(tmp_path, {"9001_test_batch": BATCH_REVISION})
    path = _adopted_synthetic(tmp_path, scripts)
    with closing(ro(path)) as c:
        rows_before = c.execute("SELECT * FROM donation_intents").fetchall()
    m.upgrade_database(url_for(path), "head", script_location=scripts)
    assert version_rows(path) == ["9001_test_batch"]
    with closing(ro(path)) as c:
        assert c.execute("SELECT * FROM donation_intents").fetchall() == rows_before
        assert m.foreign_key_violations(c) == []
        assert ("campaigns",) in {(r[2],) for r in c.execute("PRAGMA foreign_key_list(donation_intents)")}
        partial = c.execute("SELECT sql FROM sqlite_master WHERE name='ix_test_operator_events'").fetchone()[0]
        assert "WHERE" in partial
    base = ("INSERT INTO donation_intents (id, campaign_id, amount_zat, network, mode, reference, status,"
            " created_at, expires_at, txid, receipt_token_hash) VALUES ('{id}','camp-synthetic',1,'testnet',"
            "'testnet_manual','{ref}','awaiting_payment','2026-12-12','2026-12-12',{txid},'" + "0" * 64 + "')")
    write(path, base.format(id="n1", ref="R1", txid="NULL"), base.format(id="n2", ref="R2", txid="NULL"),
          foreign_keys=True)  # several NULL txids are allowed by the unique index
    for statement, reason in [
        (base.format(id="d1", ref="SYNTHREF0001", txid="NULL"), "UNIQUE(reference) survived the table copy"),
        (base.format(id="u1", ref="R3", txid="'" + "A" * 64 + "'"), "CHECK lowercase"),
        (base.format(id="f1", ref="R4", txid="NULL").replace("'camp-synthetic'", "'no-such-campaign'"), "FK"),
    ]:
        with pytest.raises(sqlite3.IntegrityError):
            write(path, statement, foreign_keys=True)
    write(path, base.format(id="t1", ref="R5", txid="'" + "a" * 64 + "'"), foreign_keys=True)
    with pytest.raises(sqlite3.IntegrityError):
        write(path, base.format(id="t2", ref="R6", txid="'" + "a" * 64 + "'"), foreign_keys=True)


def test_batch_revision_downgrades_cleanly(tmp_path):
    from alembic import command

    scripts = script_dir_with(tmp_path, {"9001_test_batch": BATCH_REVISION})
    path = _adopted_synthetic(tmp_path, scripts)
    with closing(ro(path)) as c:
        before = m.schema_snapshot(c)
    m.upgrade_database(url_for(path), "head", script_location=scripts)
    command.downgrade(m.alembic_config(url_for(path), script_location=scripts), m.BASELINE_REVISION)
    assert version_rows(path) == [m.BASELINE_REVISION]
    with closing(ro(path)) as c:
        after = m.schema_snapshot(c)
    # Structure (columns, indexes, foreign keys) is identical. The stored CREATE TABLE text is not:
    # after a batch copy SQLite quotes the table name, and the order of the constraint clauses
    # can differ between runs. So text equality is only meaningful for the frozen baseline.
    assert before["tables"] == after["tables"]
    assert m.diff_snapshots(before, after) == ["different definition of table donation_intents"]
    assert after["objects"]["table:donation_intents"].startswith('CREATE TABLE "donation_intents"')


def test_revision_leaving_foreign_key_violation_is_rolled_back(tmp_path):
    scripts = script_dir_with(tmp_path, {"9001_test_orphan": '''
        import sqlalchemy as sa
        from alembic import op
        revision = "9001_test_orphan"
        down_revision = "__HEAD__"
        def upgrade():
            op.create_table("test_marker", sa.Column("id", sa.Integer, primary_key=True))
            op.execute("INSERT INTO campaign_updates (campaign_id, date, kind, title, body, is_demo) "
                       "VALUES ('no-such-campaign','2026-12-12','update','t','b',1)")
        def downgrade():
            pass
    '''})
    path = _adopted_synthetic(tmp_path, scripts)
    before = fingerprint(path)
    with pytest.raises(m.SchemaError) as exc:
        m.upgrade_database(url_for(path), "head", script_location=scripts)
    assert exc.value.code == "foreign_key_violation"
    assert version_rows(path) == [m.BASELINE_REVISION]
    assert "test_marker" not in tables(path)
    with closing(ro(path)) as c:
        assert m.foreign_key_violations(c) == []
    assert fingerprint(path)[0] == before[0]


def test_failing_revision_rolls_back_its_ddl(tmp_path):
    scripts = script_dir_with(tmp_path, {"9001_test_fails": '''
        import sqlalchemy as sa
        from alembic import op
        revision = "9001_test_fails"
        down_revision = "__HEAD__"
        def upgrade():
            op.create_table("test_half_done", sa.Column("id", sa.Integer, primary_key=True))
            op.add_column("campaigns", sa.Column("test_extra", sa.Text))
            raise RuntimeError("synthetic failure halfway through a migration")
        def downgrade():
            pass
    '''})
    path = _adopted_synthetic(tmp_path, scripts)
    with closing(ro(path)) as c:
        before = m.schema_snapshot(c)
    with pytest.raises(RuntimeError, match="synthetic failure"):
        m.upgrade_database(url_for(path), "head", script_location=scripts)
    assert version_rows(path) == [m.BASELINE_REVISION]
    with closing(ro(path)) as c:
        assert m.schema_snapshot(c) == before


# --- db_admin command ------------------------------------------------------------------------


def run_admin(capsys, *argv, url):
    code = db_admin.main(list(argv), database_url=url)
    return code, capsys.readouterr().out


def test_admin_status_and_check_are_read_only(capsys, legacy_db):
    before = fingerprint(legacy_db)
    code, out = run_admin(capsys, "status", url=url_for(legacy_db))
    assert code == 0 and "state: unversioned" in out and "refuse to start" in out
    code, out = run_admin(capsys, "check", url=url_for(legacy_db))
    assert code == 0 and "Preflight passed" in out
    assert fingerprint(legacy_db) == before
    assert str(legacy_db.parent) not in out and "veilcare.db" in out


def test_admin_write_commands_require_confirm(capsys, legacy_db):
    before = fingerprint(legacy_db)
    for command in ("backup", "adopt-baseline"):
        code, out = run_admin(capsys, command, url=url_for(legacy_db))
        assert code == 0 and "--confirm" in out
    assert fingerprint(legacy_db) == before
    assert not (legacy_db.parent / "backups").exists()


def test_admin_adopt_then_upgrade_and_refusals(capsys, legacy_db):
    code, out = run_admin(capsys, "upgrade", "--confirm", url=url_for(legacy_db))
    assert code == 1 and "REFUSED [database_not_adopted]" in out
    code, out = run_admin(capsys, "adopt-baseline", "--confirm", url=url_for(legacy_db))
    assert code == 0 and "adopted at revision 0001_baseline" in out and "backup: veilcare-" in out
    code, out = run_admin(capsys, "adopt-baseline", "--confirm", url=url_for(legacy_db))
    assert code == 1 and "REFUSED [already_versioned]" in out
    code, out = run_admin(capsys, "upgrade", "--confirm", url=url_for(legacy_db))
    assert code == 0 and f"from 0001_baseline to {HEAD}" in out
    code, out = run_admin(capsys, "upgrade", "--confirm", url=url_for(legacy_db))
    assert code == 0 and "Nothing to do" in out
    assert str(legacy_db.parent) not in out


def test_admin_upgrade_applies_pending_revision_after_backup(capsys, tmp_path, fresh_db, monkeypatch):
    scripts = script_dir_with(tmp_path, {"9001_test_noop": '''
        revision = "9001_test_noop"
        down_revision = "__HEAD__"
        def upgrade():
            pass
        def downgrade():
            pass
    '''})
    monkeypatch.setattr(m, "MIGRATIONS_DIR", scripts)
    code, out = run_admin(capsys, "upgrade", url=url_for(fresh_db))
    assert code == 0 and "would back it up" in out and version_rows(fresh_db) == [HEAD]
    code, out = run_admin(capsys, "upgrade", "--confirm", url=url_for(fresh_db))
    assert code == 0 and "to 9001_test_noop" in out
    assert version_rows(fresh_db) == ["9001_test_noop"]
    assert any((fresh_db.parent / "backups").glob(f"fresh-*-pre-upgrade-{HEAD}.db"))


def test_admin_rejects_unknown_command(capsys):
    assert db_admin.main(["drop-everything"], database_url="sqlite:///unused.db") == 2


# --- configuration, pins and safety ----------------------------------------------------------


def test_dependency_pins_are_exact_and_installed():
    lines = {line.split("==")[0].strip().lower(): line.strip()
             for line in (BACKEND / "requirements.txt").read_text(encoding="utf-8").splitlines()
             if "==" in line and not line.startswith("#")}
    assert lines["alembic"] == "alembic==1.20.1"
    assert lines["mako"] == "Mako==1.4.3"
    assert lines["markupsafe"] == "MarkupSafe==3.0.4"
    assert (version("alembic"), version("Mako"), version("MarkupSafe")) == ("1.20.1", "1.4.3", "3.0.4")


def test_no_alembic_ini_and_env_requires_programmatic_url():
    assert not (BACKEND / "alembic.ini").exists()
    env = (m.MIGRATIONS_DIR / "env.py").read_text(encoding="utf-8")
    assert "veilcare_database_url" in env and "sqlite:///" not in env


def test_demo_database_guard_blocks_every_access_path():
    assert targets_demo_db(DEMO_DB) and targets_demo_db(str(DEMO_DB))
    assert targets_demo_db(DEMO_DB.as_uri() + "?mode=ro")
    with pytest.raises(RuntimeError, match="demo database"):
        sqlite3.connect(DEMO_DB.as_uri() + "?mode=ro", uri=True)
    with pytest.raises(RuntimeError, match="demo database"):
        sqlite3.connect(DEMO_DB)
    if DEMO_DB.exists():
        with pytest.raises(RuntimeError, match="demo database"):
            m.inspect_state(url_for(DEMO_DB))
    engine = create_engine(url_for(DEMO_DB))
    with pytest.raises(Exception, match="demo database"):
        engine.connect()
    engine.dispose()


def test_default_settings_never_point_tests_at_the_demo_database():
    from app.config import get_settings

    assert not targets_demo_db(m.sqlite_path(get_settings().database_url))
