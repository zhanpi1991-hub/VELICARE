"""Schema versioning for VEILCARE (Phase E2.1). SQLite only (E2 decision Q11).

What this module guarantees:
* Startup (`ensure_schema`) creates a brand-new database from the migrations, and otherwise only
  READS: a database that is not exactly at the code's head revision makes startup refuse, with
  the next step to take. Startup never upgrades, stamps or adopts an existing database.
* Writes to an existing database happen only through the explicit, confirmed commands in
  `app.db_admin` (adopt-baseline, upgrade), each preceded by a verified backup.
* Every inspection of an existing database opens it read-only (`mode=ro`).
* Messages name a database by file name only, never by full path.

See docs/architecture/E2_1_IMPLEMENTATION_PLAN.md and docs/architecture/E2_OPERATIONS.md.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
from contextlib import closing
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock, get_ident

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import OperationalError

from .db import immediate_sqlite_engine

BACKEND_DIR = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = BACKEND_DIR / "migrations"
BASELINE_REVISION = "0001_baseline"
VERSION_TABLE = "alembic_version"
BUSY_TIMEOUT_MS = 5000
OPERATIONS_DOC = "docs/architecture/E2_OPERATIONS.md"


class SchemaError(RuntimeError):
    """A database is not in a state this code can use, or a command refused to act.

    `code` is stable for tests and tooling; `next_action` tells the operator what to do."""

    def __init__(self, code: str, message: str, next_action: str):
        self.code = code
        self.next_action = next_action
        super().__init__(f"[{code}] {message} Next step: {next_action}")


# ---------------------------------------------------------------------------------------------
# Paths and connections
# ---------------------------------------------------------------------------------------------


def sqlite_path(database_url: str) -> Path:
    """The database file behind a `sqlite:///` URL. Anything else is refused."""
    try:
        url = make_url(database_url)
    except Exception:
        raise SchemaError("unsupported_database", "The database URL could not be parsed.",
                          "Set VEILCARE_DATABASE_URL to a sqlite:/// file URL.") from None
    if url.get_backend_name() != "sqlite":
        raise SchemaError("unsupported_database",
                          "Only SQLite is supported (E2 decision Q11); PostgreSQL and other engines are untested.",
                          "Set VEILCARE_DATABASE_URL to a sqlite:/// file URL.")
    database = url.database or ""
    if not database or database == ":memory:" or database.startswith("file:") or url.query:
        raise SchemaError("unsupported_database",
                          "In-memory, URI-style or parameterised SQLite URLs cannot be version-checked.",
                          "Use a plain sqlite:///path/to/file.db URL.")
    return Path(database).resolve()


def display_name(path: Path) -> str:
    return path.name


# How long a read waits for another connection's lock before `database_locked` (the driver's
# default; tests shorten it).
READ_TIMEOUT_S = 5.0


def read_only_connection(path: Path) -> sqlite3.Connection:
    """Open an EXISTING database read-only. SQLite refuses every write on this connection."""
    if not path.is_file():
        raise SchemaError("database_missing", f"Database '{display_name(path)}' does not exist.",
                          "Check VEILCARE_DATABASE_URL.")
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=READ_TIMEOUT_S)
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA foreign_keys = ON")  # explicit; a read-only connection never writes anyway
    return conn


def is_locked_error(exc: BaseException) -> bool:
    """SQLite reports another connection holding a lock as SQLITE_BUSY / SQLITE_LOCKED (any
    extended code). The driver's message is used only as a fallback for older drivers."""
    name = getattr(exc, "sqlite_errorname", None) or ""
    if name.startswith(("SQLITE_BUSY", "SQLITE_LOCKED")):
        return True
    return isinstance(exc, sqlite3.OperationalError) and any(w in str(exc).lower() for w in ("locked", "busy"))


def locked_error(name: str) -> SchemaError:
    return SchemaError("database_locked", f"Database '{name}' is in use by another process. Nothing was changed.",
                       "Stop the backend (and any other program using the database), then retry.")


def read_error(exc: sqlite3.DatabaseError, name: str, *, message: str, next_action: str) -> SchemaError:
    """A read failure: `database_locked` when another connection holds a lock (retry later; the
    file is fine), otherwise `database_unreadable` with the caller's text. Never driver text."""
    if is_locked_error(exc):
        return locked_error(name)
    return SchemaError("database_unreadable", message, next_action)


def migration_engine(database_url: str, *, busy_timeout_ms: int = BUSY_TIMEOUT_MS) -> Engine:
    """Engine used only to run migrations and stamps (never by the web application).

    * the driver's legacy transaction handling is switched off and every transaction starts with
      `BEGIN IMMEDIATE`, so DDL is transactional and the write lock is taken up front;
    * foreign-key enforcement is OFF while migrating (see migrations/env.py); integrity is checked
      explicitly after every revision step instead (`check_foreign_keys_after_step`)."""
    sqlite_path(database_url)  # refuse anything but a plain SQLite file
    return immediate_sqlite_engine(database_url, foreign_keys=False, busy_timeout_ms=busy_timeout_ms)


def check_foreign_keys_after_step(*, ctx, step, heads, run_args) -> None:
    """Alembic `on_version_apply` hook: runs inside the migration transaction, after each step.
    Enabling enforcement does not check rows already stored, so this explicit check is what
    keeps a migration from leaving dangling references."""
    rows = ctx.connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if rows:
        tables = sorted({r[0] for r in rows})
        raise SchemaError(
            "foreign_key_violation",
            f"Revision step {step} would leave {len(rows)} foreign-key violation(s) in {', '.join(tables)}; "
            "the whole run was rolled back.",
            "Fix the migration (or the data, with an approved procedure) and run it again.",
        )


def alembic_config(database_url: str, *, script_location: Path | None = None,
                   busy_timeout_ms: int = BUSY_TIMEOUT_MS) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(script_location or MIGRATIONS_DIR).replace("%", "%%"))
    cfg.attributes["veilcare_database_url"] = database_url
    cfg.attributes["veilcare_busy_timeout_ms"] = busy_timeout_ms
    return cfg


def _script(script_location: Path | None = None) -> ScriptDirectory:
    cfg = Config()
    cfg.set_main_option("script_location", str(script_location or MIGRATIONS_DIR).replace("%", "%%"))
    return ScriptDirectory.from_config(cfg)


def head_revision(script_location: Path | None = None) -> str:
    heads = _script(script_location).get_heads()
    if len(heads) != 1:
        raise SchemaError("migration_heads_invalid", f"Expected one migration head, found {len(heads)}.",
                          "Merge or fix the migration scripts before starting.")
    return heads[0]


def known_revisions(script_location: Path | None = None) -> set[str]:
    return {r.revision for r in _script(script_location).walk_revisions()}


# ---------------------------------------------------------------------------------------------
# State inspection (read-only)
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DatabaseState:
    # missing | empty | unversioned | current | behind | unknown | invalid_version_table
    kind: str
    name: str
    revision: str | None
    head: str

    @property
    def fresh(self) -> bool:
        return self.kind in ("missing", "empty")


def user_tables(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def inspect_state(database_url: str, *, script_location: Path | None = None) -> DatabaseState:
    path = sqlite_path(database_url)
    head = head_revision(script_location)
    name = display_name(path)
    if not path.exists():
        return DatabaseState("missing", name, None, head)
    if path.stat().st_size == 0:
        return DatabaseState("empty", name, None, head)
    try:
        with closing(read_only_connection(path)) as conn:
            tables = user_tables(conn)
            if not tables:
                return DatabaseState("empty", name, None, head)
            if VERSION_TABLE not in tables:
                return DatabaseState("unversioned", name, None, head)
            rows = [r[0] for r in conn.execute(f"SELECT version_num FROM {VERSION_TABLE}")]
    except sqlite3.DatabaseError as exc:
        raise read_error(exc, name, message=f"Database '{name}' could not be read as SQLite ({type(exc).__name__}).",
                         next_action="Restore it from a verified backup; do not start the backend on it.") from None
    if len(rows) != 1:
        return DatabaseState("invalid_version_table", name, None, head)
    revision = rows[0]
    if revision == head:
        kind = "current"
    elif revision in known_revisions(script_location):
        kind = "behind"
    else:
        kind = "unknown"
    return DatabaseState(kind, name, revision, head)


def refusal_for(state: DatabaseState) -> SchemaError | None:
    """The error startup raises for `state`, or None if the backend may start."""
    if state.kind == "current" or state.fresh:
        return None
    if state.kind == "unversioned":
        return SchemaError(
            "database_not_adopted",
            f"Database '{state.name}' was created before schema migrations and has no schema version. "
            "The backend will not start on it, and has not changed it.",
            "Stop the backend, then run `python -m app.db_admin adopt-baseline` to check it, and "
            f"`python -m app.db_admin adopt-baseline --confirm` to back it up and adopt it ({OPERATIONS_DOC}).",
        )
    if state.kind == "behind":
        return SchemaError(
            "database_behind",
            f"Database '{state.name}' is at revision {state.revision}; this code needs {state.head}. "
            "The backend never upgrades a database by itself.",
            f"Stop the backend and run `python -m app.db_admin upgrade --confirm` ({OPERATIONS_DOC}).",
        )
    if state.kind == "unknown":
        return SchemaError(
            "database_revision_unknown",
            f"Database '{state.name}' is at revision {state.revision}, which this code does not know "
            "(it may have been upgraded by newer code).",
            "Run the code version that matches the database, or restore the backup taken before the upgrade.",
        )
    return SchemaError(
        "version_table_invalid",
        f"Database '{state.name}' has a malformed {VERSION_TABLE} table (it must hold exactly one row).",
        "Restore it from a verified backup; do not edit the version table by hand.",
    )


# ---------------------------------------------------------------------------------------------
# Startup
# ---------------------------------------------------------------------------------------------


def upgrade_database(database_url: str, target: str = "head", *, script_location: Path | None = None,
                     busy_timeout_ms: int = BUSY_TIMEOUT_MS) -> None:
    """Run migrations up to one canonical target revision.

    `target` must be a known revision ID, or `head`/`heads` when the migration graph has exactly
    one head. Relative selectors, revision ranges, branch-qualified aliases, and multi-target
    expressions are unsupported. When the graph has multiple heads, specify a canonical revision
    ID. Downgrades require a known earlier revision; `base` is not a supported downgrade target.
    Callers decide when this is allowed (see module docstring).
    """
    try:
        _run_alembic("upgrade", database_url, target, script_location=script_location,
                     busy_timeout_ms=busy_timeout_ms)
    except OperationalError as exc:
        raise _locked_or_reraise(exc, sqlite_path(database_url)) from None


def ensure_schema(database_url: str, *, script_location: Path | None = None) -> DatabaseState:
    """Called by the application at startup.

    * missing or empty database -> create it from the migrations (a new database only);
    * at head -> nothing to do;
    * anything else -> raise SchemaError; the database is not written to."""
    state = inspect_state(database_url, script_location=script_location)
    if state.fresh:
        upgrade_database(database_url, "head", script_location=script_location)
        state = inspect_state(database_url, script_location=script_location)
        if state.kind != "current":  # pragma: no cover - would be a migration bug
            raise SchemaError("fresh_init_failed", "A new database did not reach the head revision.",
                              "Delete the new, empty database file and report the problem.")
        check_claim_integrity(database_url)
        return state
    error = refusal_for(state)
    if error:
        raise error
    check_claim_integrity(database_url)
    return state


# ---------------------------------------------------------------------------------------------
# Claim integrity (Phase E2.3.1). The links between output claims, operator acceptances,
# records and operator requests are foreign keys, two of them DEFERRED (checked at COMMIT).
# SQLite enforces foreign keys only on connections that set `PRAGMA foreign_keys = ON`; its
# default is OFF. Every connection this application opens to write sets it, but another program
# (for example the sqlite3 shell) may not, and could commit an orphan claim or acceptance. This
# check DETECTS such rows already in the file, at startup and in `db_admin check`; it cannot
# prevent a later write by such a program.
# ---------------------------------------------------------------------------------------------

CLAIM_INTEGRITY_TABLES = ("verification_output_claims", "verification_operator_acceptances")


def claim_integrity_violations(conn: sqlite3.Connection) -> dict[str, int]:
    """{table: number of foreign-key violations} for the claim tables that exist. Counts only:
    never row contents, identities or key hashes."""
    present = set(user_tables(conn))
    out = {}
    for table in CLAIM_INTEGRITY_TABLES:
        if table in present:
            n = len(conn.execute(f"PRAGMA foreign_key_check({_q(table)})").fetchall())
            if n:
                out[table] = n
    return out


def check_claim_integrity(database_url: str) -> None:
    """Raise `claim_integrity_violation` (fail closed) if any claim or acceptance row breaks a
    foreign key. Read-only."""
    path = sqlite_path(database_url)
    name = display_name(path)
    try:
        with closing(read_only_connection(path)) as conn:
            found = claim_integrity_violations(conn)
    except sqlite3.DatabaseError as exc:
        raise read_error(exc, name, message=f"Database '{name}' could not be read ({type(exc).__name__}).",
                         next_action="Restore it from a verified backup.") from None
    if found:
        detail = ", ".join(f"{t}: {n}" for t, n in sorted(found.items()))
        raise SchemaError(
            "claim_integrity_violation",
            f"Database '{name}' has output claims or operator acceptances that break a foreign key ({detail}). "
            "A program that writes without foreign-key enforcement may have changed it. The backend does not start "
            "on it and nothing was changed.",
            f"Do not edit the rows. Run `python -m app.db_admin check`, investigate, and restore a verified backup "
            f"taken before the change ({OPERATIONS_DOC}).")


# ---------------------------------------------------------------------------------------------
# Schema comparison, integrity and backups (used by db_admin)
# ---------------------------------------------------------------------------------------------


def _q(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def schema_snapshot(conn: sqlite3.Connection, *, exclude: tuple[str, ...] = (VERSION_TABLE,)) -> dict:
    """Everything that defines the schema: object SQL text, columns, indexes and foreign keys."""
    objects = {}
    for type_, name, table, sql in conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"):
        if table not in exclude:
            objects[f"{type_}:{name}"] = sql
    tables = {}
    for name in sorted(k.split(":", 1)[1] for k in objects if k.startswith("table:")):
        indexes = []
        for row in conn.execute(f"PRAGMA index_list({_q(name)})"):
            cols = tuple(c[2] for c in conn.execute(f"PRAGMA index_info({_q(row[1])})"))
            indexes.append((row[1], row[2], row[3], row[4], cols))
        tables[name] = {
            "columns": [tuple(r) for r in conn.execute(f"PRAGMA table_info({_q(name)})")],
            "indexes": sorted(indexes),
            "foreign_keys": sorted(tuple(r) for r in conn.execute(f"PRAGMA foreign_key_list({_q(name)})")),
        }
    return {"objects": objects, "tables": tables}


def diff_snapshots(expected: dict, actual: dict) -> list[str]:
    """Human-readable differences (names only, never data)."""
    out = []
    exp_o, act_o = expected["objects"], actual["objects"]
    for key in sorted(set(exp_o) - set(act_o)):
        out.append(f"missing {key.replace(':', ' ')}")
    for key in sorted(set(act_o) - set(exp_o)):
        out.append(f"unexpected {key.replace(':', ' ')}")
    for key in sorted(set(exp_o) & set(act_o)):
        if exp_o[key] != act_o[key]:
            out.append(f"different definition of {key.replace(':', ' ')}")
    for table in sorted(set(expected["tables"]) & set(actual["tables"])):
        for part in ("columns", "indexes", "foreign_keys"):
            if expected["tables"][table][part] != actual["tables"][table][part]:
                out.append(f"different {part.replace('_', ' ')} in table {table}")
    return out


def revision_snapshot(revision: str, script_location: Path | None = None) -> dict:
    """Schema of `revision`, built in a throwaway database outside the project."""
    with tempfile.TemporaryDirectory(prefix="veilcare-schema-") as tmp:
        path = Path(tmp) / "schema.db"
        upgrade_database(f"sqlite:///{path.as_posix()}", revision, script_location=script_location)
        with closing(read_only_connection(path)) as conn:
            return schema_snapshot(conn)


def baseline_snapshot(script_location: Path | None = None) -> dict:
    """Schema of `0001_baseline`, built in a throwaway database outside the project."""
    return revision_snapshot(BASELINE_REVISION, script_location)


def foreign_key_violations(conn: sqlite3.Connection) -> list[tuple[str, int | None, str]]:
    """(table, rowid, referenced table) for every violation. Never row contents."""
    return [(r[0], r[1], r[2]) for r in conn.execute("PRAGMA foreign_key_check")]


def row_counts(conn: sqlite3.Connection, *, exclude: tuple[str, ...] = (VERSION_TABLE,)) -> dict[str, int]:
    return {t: conn.execute(f"SELECT count(*) FROM {_q(t)}").fetchone()[0]
            for t in user_tables(conn) if t not in exclude}


@dataclass
class PreflightReport:
    name: str
    integrity_ok: bool
    integrity_detail: str
    fk_violations: list[tuple[str, int | None, str]] = field(default_factory=list)
    schema_differences: list[str] = field(default_factory=list)
    row_counts: dict[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.integrity_ok and not self.fk_violations and not self.schema_differences

    def problems(self) -> list[str]:
        out = []
        if not self.integrity_ok:
            out.append(f"integrity check failed ({self.integrity_detail})")
        if self.fk_violations:
            by_table: dict[str, int] = {}
            for table, _rowid, _parent in self.fk_violations:
                by_table[table] = by_table.get(table, 0) + 1
            out.append("foreign-key violations: " + ", ".join(f"{t} ({n})" for t, n in sorted(by_table.items())))
        out.extend(f"schema: {d}" for d in self.schema_differences)
        return out


def preflight(database_url: str, *, script_location: Path | None = None) -> PreflightReport:
    """Read-only checks before adoption. Writes nothing; repairs nothing."""
    path = sqlite_path(database_url)
    name = display_name(path)
    expected = baseline_snapshot(script_location)
    try:
        with closing(read_only_connection(path)) as conn:
            result = conn.execute("PRAGMA integrity_check").fetchall()
            integrity_ok = result == [("ok",)]
            detail = "ok" if integrity_ok else f"{len(result)} problem(s) reported"
            if not integrity_ok:
                return PreflightReport(name, False, detail)
            return PreflightReport(
                name, True, detail,
                fk_violations=foreign_key_violations(conn),
                schema_differences=diff_snapshots(expected, schema_snapshot(conn)),
                row_counts=row_counts(conn),
            )
    except sqlite3.DatabaseError as exc:
        return PreflightReport(name, False, f"unreadable: {type(exc).__name__}")


@dataclass(frozen=True)
class BackupRecord:
    file_name: str
    sha256: str
    row_counts: dict[str, int]


@dataclass(frozen=True)
class _VerifiedBackup:
    database_identity: str
    backup_path: str
    backup_digest: str


@dataclass(frozen=True)
class _MigrationExecution:
    config: Config
    operation: str
    database_identity: str
    target_revision: str
    owner_thread: int
    backup_receipt_identity: tuple[str, str] | None


_ACTIVE_MIGRATION_EXECUTION: ContextVar[object | None] = ContextVar(
    "veilcare_active_migration_execution", default=None)
_MIGRATION_EXECUTIONS: dict[object, _MigrationExecution] = {}
_MIGRATION_EXECUTIONS_LOCK = Lock()
_VERIFIED_BACKUP_RECEIPTS: dict[object, _VerifiedBackup] = {}


def _migration_database_identity(database_url: str) -> str:
    return os.path.normcase(str(sqlite_path(database_url)))


def _migration_target(operation: str, target: str, script_location: Path | None) -> str:
    if operation not in {"upgrade", "downgrade", "stamp"}:
        raise SchemaError("migration_operation_unsupported", "The migration operation is not supported.",
                          "Use the supported upgrade, stamp, or confirmed downgrade command.")
    if not isinstance(target, str) or not target or target != target.strip():
        raise SchemaError("migration_target_invalid", "The migration target must be one revision.",
                          "Name one known revision or the single head revision.")
    heads = _script(script_location).get_heads()
    if target in {"head", "heads"}:
        if len(heads) != 1:
            raise SchemaError("migration_heads_invalid", f"Expected one migration head, found {len(heads)}.",
                              "Merge or fix the migration scripts before running migrations.")
        return heads[0]
    if target not in known_revisions(script_location):
        raise SchemaError("migration_target_invalid", f"'{target}' is not a canonical migration revision.",
                          "Name one known revision or the single head revision.")
    return target


def _consume_verified_backup_receipt(receipt: object, database_identity: str) -> tuple[str, str]:
    try:
        with _MIGRATION_EXECUTIONS_LOCK:
            verified = _VERIFIED_BACKUP_RECEIPTS.get(receipt)
            if verified is not None and verified.database_identity == database_identity:
                _VERIFIED_BACKUP_RECEIPTS.pop(receipt)
    except TypeError:
        verified = None
    if verified is None or verified.database_identity != database_identity:
        raise SchemaError("migration_authorization_invalid",
                          "A verified backup receipt for this database is required.",
                          "Create a verified backup through the supported downgrade workflow.")

    backup_path = Path(verified.backup_path)
    if not backup_path.is_file() or _sha256(backup_path) != verified.backup_digest:
        raise SchemaError("migration_authorization_invalid",
                          "The verified backup is no longer available or has changed.",
                          "Create a new verified backup before downgrading.")
    return verified.backup_path, verified.backup_digest


def _discard_verified_backup_receipt(receipt: object) -> None:
    try:
        with _MIGRATION_EXECUTIONS_LOCK:
            _VERIFIED_BACKUP_RECEIPTS.pop(receipt, None)
    except TypeError:
        pass


def _run_alembic(operation: str, database_url: str, target: str, *,
                 script_location: Path | None = None, busy_timeout_ms: int = BUSY_TIMEOUT_MS,
                 receipt: object | None = None) -> None:
    if operation not in {"upgrade", "downgrade", "stamp"}:
        raise SchemaError("migration_operation_unsupported", "The migration operation is not supported.",
                          "Use the supported upgrade, stamp, or confirmed downgrade command.")
    if _ACTIVE_MIGRATION_EXECUTION.get() is not None:
        raise SchemaError("migration_nested_execution",
                          "Nested Alembic adapter execution is not supported.",
                          "Allow the active migration command to finish before starting another.")

    canonical_target = _migration_target(operation, target, script_location)
    database_identity = _migration_database_identity(database_url)
    if operation == "downgrade":
        if receipt is None:
            raise SchemaError("migration_authorization_invalid",
                              "A verified backup receipt is required for downgrade.",
                              "Run the supported confirmed downgrade command.")
        backup_identity = _consume_verified_backup_receipt(receipt, database_identity)
    else:
        if receipt is not None:
            raise SchemaError("migration_authorization_invalid",
                              "Backup receipts are valid only for downgrade execution.",
                              "Use the supported migration command.")
        backup_identity = None

    cfg = alembic_config(database_url, script_location=script_location, busy_timeout_ms=busy_timeout_ms)
    cfg.attributes["veilcare_migration_operation"] = operation
    cfg.attributes["veilcare_migration_target"] = canonical_target
    capability = object()
    execution = _MigrationExecution(
        config=cfg,
        operation=operation,
        database_identity=database_identity,
        target_revision=canonical_target,
        owner_thread=get_ident(),
        backup_receipt_identity=backup_identity,
    )
    with _MIGRATION_EXECUTIONS_LOCK:
        _MIGRATION_EXECUTIONS[capability] = execution
    context_token = _ACTIVE_MIGRATION_EXECUTION.set(capability)
    try:
        if operation == "upgrade":
            command.upgrade(cfg, canonical_target)
        elif operation == "downgrade":
            command.downgrade(cfg, canonical_target)
        else:
            command.stamp(cfg, canonical_target)
    finally:
        _ACTIVE_MIGRATION_EXECUTION.reset(context_token)
        with _MIGRATION_EXECUTIONS_LOCK:
            _MIGRATION_EXECUTIONS.pop(capability, None)


def _validate_migration_execution(config: object, operation: object, database_url: object,
                                  target: object, actual_target: object) -> None:
    capability = _ACTIVE_MIGRATION_EXECUTION.get()
    if capability is None:
        raise SchemaError(
            "migration_authorization_required",
            "Migrations must be invoked through a supported VEILCARE migration wrapper.",
            "Use the documented application or administrative migration command.",
        )

    with _MIGRATION_EXECUTIONS_LOCK:
        execution = _MIGRATION_EXECUTIONS.get(capability)
        if (execution is None or config is not execution.config
                or execution.owner_thread != get_ident()):
            raise SchemaError(
                "migration_authorization_invalid",
                "The migration execution context is missing, invalid, mismatched, or already used.",
                "Use the documented application or administrative migration command.",
            )
        _MIGRATION_EXECUTIONS.pop(capability)

    valid = (
        operation == execution.operation
        and isinstance(database_url, str)
        and isinstance(target, str)
        and target == execution.target_revision
        and isinstance(actual_target, str)
        and actual_target == execution.target_revision
    )
    if valid:
        try:
            valid = _migration_database_identity(database_url) == execution.database_identity
        except SchemaError:
            valid = False
    if valid and operation == "downgrade":
        valid = execution.backup_receipt_identity is not None
    elif valid:
        valid = execution.backup_receipt_identity is None

    if not valid:
        raise SchemaError(
            "migration_authorization_invalid",
            "The migration execution context is missing, invalid, mismatched, or already used.",
            "Use the documented application or administrative migration command.",
        )


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _create_verified_backup(database_url: str, *, label: str,
                            register_receipt: bool) -> tuple[BackupRecord, object | None]:
    """Create and verify a backup; optionally register a one-use private receipt."""
    path = sqlite_path(database_url)
    name = display_name(path)
    if not path.is_file():
        raise SchemaError("database_missing", f"Database '{name}' does not exist; there is nothing to back up.",
                          "Check VEILCARE_DATABASE_URL.")
    backups = path.parent / "backups"
    dest: Path | None = None
    created = False  # only a file this call created may be removed on failure
    try:
        backups.mkdir(exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        dest = backups / f"{path.stem}-{stamp}-{label}.db"
        with dest.open("xb"):
            pass  # claim the name; fails if it already exists, and an existing backup is never touched
        created = True
        with closing(read_only_connection(path)) as src, closing(sqlite3.connect(dest)) as dst:
            dst.execute("PRAGMA foreign_keys = ON")  # explicit; the page copy below does not re-check
            src.backup(dst)
            source_counts = row_counts(src)
        with closing(read_only_connection(dest)) as check:
            ok = (check.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                  and not foreign_key_violations(check) and row_counts(check) == source_counts)
        if not ok:
            raise RuntimeError("backup verification failed")
        record = BackupRecord(dest.name, _sha256(dest), source_counts)
        with (backups / "manifest.txt").open("a", encoding="utf-8", newline="\n") as manifest:
            manifest.write(f"{stamp}\t{record.file_name}\tsha256={record.sha256}\tsource={name}\t"
                           f"label={label}\trows={sum(source_counts.values())}\n")
        receipt = object() if register_receipt else None
        if receipt is not None:
            verified = _VerifiedBackup(
                database_identity=_migration_database_identity(database_url),
                backup_path=os.path.normcase(str(dest.resolve())),
                backup_digest=record.sha256,
            )
            with _MIGRATION_EXECUTIONS_LOCK:
                _VERIFIED_BACKUP_RECEIPTS[receipt] = verified
        return record, receipt
    except BaseException as exc:
        if created and dest is not None and dest.exists():
            dest.unlink()  # our own incomplete copy; the source was never written to
        if isinstance(exc, SchemaError) or not isinstance(exc, Exception):
            raise
        raise SchemaError("backup_failed",
                          f"Could not create a verified backup of '{name}' ({type(exc).__name__}). Nothing was changed.",
                          "Make sure the database folder is writable and has free space, then retry.") from None


def backup_database(database_url: str, *, label: str) -> BackupRecord:
    """Consistent, verified copy into `<db folder>/backups/`; returns reporting data only."""
    record, _ = _create_verified_backup(database_url, label=label, register_receipt=False)
    return record


def _verified_backup_for_downgrade(database_url: str, *, label: str) -> tuple[BackupRecord, object]:
    record, receipt = _create_verified_backup(database_url, label=label, register_receipt=True)
    assert receipt is not None
    return record, receipt


def _locked_or_reraise(exc: OperationalError, path: Path) -> SchemaError:
    """Explain an SQLite operational error from a migration or stamp run. The run's transaction
    was rolled back, so the database is as it was before the command."""
    text = str(exc.orig).lower() if exc.orig is not None else str(exc).lower()
    if "locked" in text or "busy" in text:
        return SchemaError("database_locked",
                           f"Database '{display_name(path)}' is in use by another process. Nothing was changed.",
                           "Stop the backend (and any other program using the database), then retry.")
    if "unable to open" in text:
        return SchemaError("database_unavailable",
                           f"Database '{display_name(path)}' could not be opened or created.",
                           "Check that the folder in VEILCARE_DATABASE_URL exists and is writable.")
    return SchemaError("migration_failed",
                       f"A migration on '{display_name(path)}' failed ({type(exc.orig or exc).__name__}); "
                       "its transaction was rolled back.",
                       "Run `python -m app.db_admin status`, and report the problem before retrying.")


@dataclass(frozen=True)
class AdoptionResult:
    name: str
    performed: bool
    report: PreflightReport
    backup: BackupRecord | None = None


def adopt_baseline(database_url: str, *, confirm: bool, script_location: Path | None = None,
                   busy_timeout_ms: int = BUSY_TIMEOUT_MS) -> AdoptionResult:
    """Mark an existing, pre-migration database as being at `0001_baseline`.

    Without `confirm` this is a read-only dry run. With `confirm`: verified backup, then one
    `BEGIN IMMEDIATE` transaction that creates `alembic_version` with one row, then read-only
    verification. No existing table or row is created, altered or deleted."""
    path = sqlite_path(database_url)
    name = display_name(path)
    state = inspect_state(database_url, script_location=script_location)
    if state.fresh:
        raise SchemaError("nothing_to_adopt", f"Database '{name}' does not exist or has no tables.",
                          "Start the backend: it creates a new database from the migrations.")
    if state.kind != "unversioned":
        raise SchemaError("already_versioned",
                          f"Database '{name}' already has a schema version ({state.revision or 'malformed'}).",
                          "Run `python -m app.db_admin status` to see what it needs.")
    report = preflight(database_url, script_location=script_location)
    if not report.ok:
        raise SchemaError("adoption_preflight_failed",
                          f"Database '{name}' cannot be adopted: " + "; ".join(report.problems()) + ". Nothing was changed.",
                          "Investigate these problems first; adoption never repairs data or schema.")
    if not confirm:
        return AdoptionResult(name, False, report)

    with closing(read_only_connection(path)) as conn:
        before = schema_snapshot(conn)
    backup = backup_database(database_url, label="pre-adoption")
    try:
        _run_alembic("stamp", database_url, BASELINE_REVISION, script_location=script_location,
                     busy_timeout_ms=busy_timeout_ms)
    except OperationalError as exc:
        raise _locked_or_reraise(exc, path) from None

    with closing(read_only_connection(path)) as conn:
        revision = [r[0] for r in conn.execute(f"SELECT version_num FROM {VERSION_TABLE}")]
        problems = []
        if revision != [BASELINE_REVISION]:
            problems.append("version row missing or wrong")
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            problems.append("integrity check failed")
        if row_counts(conn) != backup.row_counts:
            problems.append("row counts changed")
        if diff_snapshots(before, schema_snapshot(conn)):
            problems.append("existing schema changed")
    if problems:  # pragma: no cover - would mean stamping touched existing tables
        raise SchemaError("adoption_verification_failed",
                          f"Adoption of '{name}' could not be verified: {', '.join(problems)}.",
                          f"Stop, keep the backup {backup.file_name}, and restore it ({OPERATIONS_DOC}).")
    return AdoptionResult(name, True, report, backup)


# ---------------------------------------------------------------------------------------------
# Upgrade preflight (Phase E2.3.1). Read-only; run before the backup and the upgrade.
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class UpgradePreflight:
    name: str
    current: str | None
    head: str
    revision: str | None  # the next revision, whose checks ran (None: nothing pending or no checks)
    problems: dict[str, list[str]]  # category -> affected intent ids (or object names)
    descriptions: dict[str, str] = field(default_factory=dict)
    refusal: SchemaError | None = None

    @property
    def ok(self) -> bool:
        return not self.problems


def upgrade_preflight(database_url: str, *, script_location: Path | None = None) -> UpgradePreflight:
    """Run the next pending revision's own data checks (`upgrade_problems`) on a read-only
    connection. A revision re-runs the same checks inside its migration transaction, so a row
    written after this preflight still aborts the upgrade; later revisions run theirs there."""
    path = sqlite_path(database_url)
    state = inspect_state(database_url, script_location=script_location)
    if state.kind != "behind":
        return UpgradePreflight(state.name, state.revision, state.head, None, {})
    script = _script(script_location)
    following = [sc for sc in script.walk_revisions() if sc.down_revision == state.revision]
    if len(following) != 1:  # pragma: no cover - refused by head_revision for branched scripts
        raise SchemaError("migration_heads_invalid", "The migration scripts are not a single line.",
                          "Fix the migration scripts before upgrading.")
    nxt = following[0]
    check = getattr(nxt.module, "upgrade_problems", None)
    if check is None:
        return UpgradePreflight(state.name, state.revision, state.head, None, {})
    try:
        with closing(read_only_connection(path)) as conn:
            problems = check(lambda sql: conn.execute(sql).fetchall())
    except sqlite3.DatabaseError as exc:
        raise read_error(exc, state.name, message=f"Database '{state.name}' could not be read ({type(exc).__name__}).",
                         next_action="Restore it from a verified backup.") from None
    descriptions = {c: t for c, t, _sql in getattr(nxt.module, "PREFLIGHT_CHECKS", ())}
    refusal = nxt.module.refusal(problems) if problems else None
    return UpgradePreflight(state.name, state.revision, state.head, nxt.revision, problems, descriptions, refusal)


# ---------------------------------------------------------------------------------------------
# Downgrade (Phase E2.2, decision U8). Explicit only; startup never calls this.
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DowngradePlan:
    name: str
    current: str
    target: str
    steps: tuple[str, ...]  # revisions undone, newest first
    tables: tuple[str, ...]  # tables the steps drop; every one is empty


@dataclass(frozen=True)
class DowngradeResult:
    plan: DowngradePlan
    performed: bool
    backup: BackupRecord | None = None


def _downgrade_steps(current: str, target: str, script_location: Path | None) -> tuple[list, list[str]]:
    """Revision scripts from `current` down to (not including) `target`, and the tables they drop.
    Refuses anything that is not a plain linear path with declared, lossless downgrades."""
    script = _script(script_location)
    ancestors, rev = [], current
    while rev is not None:  # walk the whole chain first: an invalid target is never "unsafe"
        sc = script.get_revision(rev)
        rev = sc.down_revision if isinstance(sc.down_revision, str) else None
        ancestors.append(rev)
    if target not in ancestors:
        raise SchemaError("downgrade_target_invalid",
                          f"{target} is not an earlier revision of {current}. Nothing was changed.",
                          "Name an ancestor of the database's current revision.")
    steps, rev = [], current
    while rev != target:
        sc = script.get_revision(rev)
        if rev == BASELINE_REVISION or not isinstance(sc.down_revision, str):
            raise SchemaError("downgrade_unsafe",
                              f"Revision {rev} cannot be undone safely (the baseline, or not a single-parent step). "
                              "Nothing was changed.", f"Restore a verified backup instead ({OPERATIONS_DOC}).")
        declared = getattr(sc.module, "DOWNGRADE_TABLES", None)
        if not declared or not all(isinstance(t, str) for t in declared):
            raise SchemaError("downgrade_unsafe",
                              f"Revision {rev} does not declare which tables its downgrade drops, so data loss "
                              "cannot be ruled out. Nothing was changed.",
                              f"Restore a verified backup instead ({OPERATIONS_DOC}).")
        steps.append(sc)
        rev = sc.down_revision
    return steps, [t for sc in steps for t in sc.module.DOWNGRADE_TABLES]


def plan_downgrade(database_url: str, target: str, *, script_location: Path | None = None) -> DowngradePlan:
    """Read-only. Everything that must hold before a downgrade may run; raises SchemaError if not."""
    path = sqlite_path(database_url)
    name = display_name(path)
    state = inspect_state(database_url, script_location=script_location)
    if state.kind not in ("current", "behind"):
        raise refusal_for(state) or SchemaError(
            "nothing_to_downgrade", f"Database '{name}' does not exist or has no tables.", "Nothing to do.")
    if target == "base" or target not in known_revisions(script_location):
        raise SchemaError("downgrade_target_invalid",
                          f"'{target}' is not a revision that can be downgraded to. Nothing was changed.",
                          f"Name a known revision; the baseline ({BASELINE_REVISION}) is the lowest.")
    if target == state.revision:
        return DowngradePlan(name, state.revision, target, (), ())
    steps, tables = _downgrade_steps(state.revision, target, script_location)
    expected = revision_snapshot(state.revision, script_location)
    try:
        with closing(read_only_connection(path)) as conn:
            if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise SchemaError("downgrade_unsafe", f"Database '{name}' fails its integrity check. Nothing was changed.",
                                  f"Restore a verified backup ({OPERATIONS_DOC}).")
            if foreign_key_violations(conn):
                raise SchemaError("downgrade_unsafe", f"Database '{name}' has foreign-key violations. Nothing was changed.",
                                  f"Restore a verified backup ({OPERATIONS_DOC}).")
            if diff_snapshots(expected, schema_snapshot(conn)):
                raise SchemaError("downgrade_unsafe",
                                  f"Database '{name}' does not have the exact schema of {state.revision}, so a safe "
                                  "rollback cannot be established. Nothing was changed.",
                                  f"Investigate, or restore a verified backup ({OPERATIONS_DOC}).")
            counts = row_counts(conn)
    except sqlite3.DatabaseError as exc:
        raise read_error(exc, name, message=f"Database '{name}' could not be read ({type(exc).__name__}).",
                         next_action="Restore it from a verified backup.") from None
    occupied = [t for t in tables if counts.get(t, 0)]
    if occupied:
        raise SchemaError("downgrade_refused_data_present",
                          f"Downgrading '{name}' would drop {', '.join(occupied)}, which hold rows "
                          "(verification history or operator requests). Nothing was changed.",
                          f"Keep the current code, or restore the pre-upgrade backup ({OPERATIONS_DOC}).")
    return DowngradePlan(name, state.revision, target, tuple(sc.revision for sc in steps), tuple(tables))


def downgrade_database(database_url: str, target: str, *, confirm: bool, script_location: Path | None = None,
                       busy_timeout_ms: int = BUSY_TIMEOUT_MS) -> DowngradeResult:
    """Undo migrations down to `target`. Without `confirm`: read-only dry run. With `confirm`:
    the checks of `plan_downgrade`, a verified backup, one `BEGIN IMMEDIATE` transaction (in which
    each revision's own downgrade re-checks that its tables are empty, so a row written after the
    dry run still aborts everything), then read-only verification of version, schema and rows."""
    plan = plan_downgrade(database_url, target, script_location=script_location)
    if not confirm or not plan.steps:
        return DowngradeResult(plan, False)
    path = sqlite_path(database_url)
    backup, receipt = _verified_backup_for_downgrade(
        database_url, label=f"pre-downgrade-{plan.current}")
    try:
        _run_alembic("downgrade", database_url, target, script_location=script_location,
                     busy_timeout_ms=busy_timeout_ms, receipt=receipt)
    except OperationalError as exc:
        raise _locked_or_reraise(exc, path) from None
    except SchemaError:
        raise
    except Exception as exc:
        raise SchemaError("downgrade_failed",
                          f"The downgrade of '{plan.name}' was refused or failed ({type(exc).__name__}: "
                          f"{str(exc)[:200]}); its transaction was rolled back and the database is unchanged.",
                          f"The backup {backup.file_name} was kept. Run `python -m app.db_admin status`.") from None
    finally:
        _discard_verified_backup_receipt(receipt)

    expected = revision_snapshot(target, script_location)
    expected_rows = {t: n for t, n in backup.row_counts.items() if t not in plan.tables}
    with closing(read_only_connection(path)) as conn:
        problems = []
        if [r[0] for r in conn.execute(f"SELECT version_num FROM {VERSION_TABLE}")] != [target]:
            problems.append("version row missing or wrong")
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            problems.append("integrity check failed")
        if foreign_key_violations(conn):
            problems.append("foreign-key violations")
        if diff_snapshots(expected, schema_snapshot(conn)):
            problems.append(f"schema differs from {target}")
        if row_counts(conn) != expected_rows:
            problems.append("row counts changed")
    if problems:  # pragma: no cover - would be a migration bug
        raise SchemaError("downgrade_verification_failed",
                          f"Downgrade of '{plan.name}' could not be verified: {', '.join(problems)}.",
                          f"Stop, keep the backup {backup.file_name}, and restore it ({OPERATIONS_DOC}).")
    return DowngradeResult(plan, True, backup)
