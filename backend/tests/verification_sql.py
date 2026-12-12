"""Shared fixtures for running verification tests against `SqlVerificationStore` (Phase E2.2).

Temporary synthetic SQLite databases only: a session-wide template is migrated to head with one
synthetic organization and campaign, and every test gets its own copy. Import the fixtures into a
test module (`from tests.verification_sql import sql_db, template_db`) to use them.
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from app.migrations import upgrade_database
from app.services.verification.claims import InMemoryClaimRegistry
from app.services.verification.idempotency import idempotency_key_problem, new_idempotency_key
from app.services.verification.intents import InMemoryIntentSource, IntentRecord
from app.services.verification.sql_store import SqlVerificationStore

VERIFICATION_TABLES = ("donation_verifications", "verification_attempts", "verification_events",
                       "verification_operator_requests")


def insert_minimal(conn: sqlite3.Connection, table: str, values: dict) -> None:
    """Insert a synthetic row, filling any other NOT NULL column without a default."""
    row = dict(values)
    for _cid, name, ctype, notnull, default, pk in conn.execute(f'PRAGMA table_info("{table}")'):
        if name not in row and notnull and default is None and not pk:
            row[name] = 0 if "INT" in ctype.upper() or "BOOL" in ctype.upper() else "synthetic"
    cols = ", ".join(f'"{c}"' for c in row)
    conn.execute(f'INSERT INTO "{table}" ({cols}) VALUES ({", ".join("?" * len(row))})', list(row.values()))


@pytest.fixture(scope="session")
def template_db(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("e22-template") / "template.db"
    upgrade_database(f"sqlite:///{path.as_posix()}", "head")
    with closing(sqlite3.connect(path)) as conn, conn:  # commit, then close
        insert_minimal(conn, "organizations", {"id": "synthetic-org"})
        insert_minimal(conn, "campaigns", {"id": "synthetic-campaign", "organization_id": "synthetic-org"})
    return path


@pytest.fixture
def sql_db(template_db, tmp_path) -> Path:
    path = tmp_path / "verification.db"
    shutil.copyfile(template_db, path)
    return path


class SqlBackedIntents(InMemoryIntentSource):
    """Synthetic intents that also exist as `donation_intents` rows, as the foreign keys require.

    The service reads the in-memory `IntentRecord`. The row only anchors the foreign keys, so its
    `reference` column is derived from the intent id (tests may reuse one reference for several
    synthetic intents, while the column is UNIQUE)."""

    def __init__(self, db: Path, intents=()):
        super().__init__()
        self.db = db
        for i in intents:
            self.add(i)

    def add(self, i: IntentRecord) -> None:
        row_reference = "T" + hashlib.sha256(i.intent_id.encode()).hexdigest()[:31]
        with closing(sqlite3.connect(self.db)) as conn, conn:  # commit, then close
            insert_minimal(conn, "donation_intents", {
                "id": i.intent_id, "campaign_id": "synthetic-campaign", "amount_zat": i.amount_zat,
                "network": "testnet", "mode": i.mode, "reference": row_reference,
                "status": "awaiting_payment", "created_at": i.expires_at.isoformat(),
                "expires_at": i.expires_at.isoformat(), "receipt_token_hash": "0" * 64,
            })
        super().add(i)


def make_sql_store(db: Path, registry=None, **kw) -> SqlVerificationStore:
    """TEST ONLY: uses the volatile in-memory claim registry."""
    return SqlVerificationStore(f"sqlite:///{db.as_posix()}", claims=registry or InMemoryClaimRegistry(),
                                allow_volatile_claims=True, **kw)


def rows(db: Path, sql: str, *args) -> list[tuple]:
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def counts(db: Path) -> dict[str, int]:
    return {t: rows(db, f'SELECT count(*) FROM "{t}"')[0][0] for t in VERIFICATION_TABLES}


def fresh_key() -> str:
    """A cryptographically random idempotency key (`secrets.token_urlsafe(32)`). Regenerates in the
    roughly 3-in-10-million case that a random key trips one of the low-entropy heuristics, so no
    test can fail by chance."""
    while True:
        k = new_idempotency_key()
        if idempotency_key_problem(k) is None:
            return k
