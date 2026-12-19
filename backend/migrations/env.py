"""Alembic environment for VEILCARE (Phase E2.1). SQLite only.

Supported Alembic commands are run through `app.migrations` or `app.db_admin`, which supply the
database URL programmatically and establish a private execution context. Direct Alembic invocation
is rejected before opening the migration engine. There is deliberately no `alembic.ini`, so no
file can hold a database URL.

Each run (upgrade, stamp, or downgrade) is ONE SQLite transaction started with `BEGIN IMMEDIATE`:
* the write lock is taken before anything is read, so a running backend cannot write midway;
* if any step fails, every change of the run is rolled back, DDL included;
* foreign-key enforcement is OFF during the run (batch mode recreates tables, and SQLite cannot
  change the setting inside a transaction), so `PRAGMA foreign_key_check` runs after every
  revision step and a violation aborts the whole run.
"""

from __future__ import annotations

from alembic import context

import app.models  # noqa: F401  (registers every table on Base.metadata)
from app.db import Base
from app.migrations import (
    BUSY_TIMEOUT_MS,
    _validate_migration_execution,
    check_foreign_keys_after_step,
    migration_engine,
)

config = context.config

if context.is_offline_mode():
    raise RuntimeError("Offline (SQL script) mode is not supported for VEILCARE migrations.")

database_url = config.attributes.get("veilcare_database_url")
if not database_url:
    raise RuntimeError(
        "No database URL supplied. Run migrations through `python -m app.db_admin`, "
        "not the alembic command-line tool."
    )

operation = config.attributes.get("veilcare_migration_operation")
target = config.attributes.get("veilcare_migration_target")
try:
    actual_target = context.get_revision_argument()
except Exception:
    actual_target = None
_validate_migration_execution(config, operation, database_url, target, actual_target)

engine = migration_engine(database_url, busy_timeout_ms=config.attributes.get("veilcare_busy_timeout_ms", BUSY_TIMEOUT_MS))
try:
    with engine.connect() as connection, connection.begin():
        context.configure(
            connection=connection,
            target_metadata=Base.metadata,
            render_as_batch=True,
            compare_type=True,
            transactional_ddl=True,
            on_version_apply=[check_foreign_keys_after_step],
        )
        context.run_migrations()
finally:
    engine.dispose()
