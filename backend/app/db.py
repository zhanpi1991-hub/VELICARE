from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import NullPool


class Base(DeclarativeBase):
    pass


_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def _enable_sqlite_foreign_keys(dbapi_connection, _record) -> None:
    """E2.1 decision D1: SQLite enforces the foreign keys the models declare, on every
    application connection. Runs at connect time, outside any transaction (SQLite ignores this
    pragma inside one). It checks new writes only; rows already stored are not re-validated
    (see `python -m app.db_admin check`). Transaction handling is otherwise unchanged until E2.4."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys = ON")
    cursor.close()


def init_engine(database_url: str) -> Engine:
    global _engine, _SessionLocal
    is_sqlite = database_url.startswith("sqlite")
    connect_args = {"check_same_thread": False} if is_sqlite else {}
    _engine = create_engine(database_url, connect_args=connect_args, future=True)
    if is_sqlite:
        event.listen(_engine, "connect", _enable_sqlite_foreign_keys)
    _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)
    return _engine


def get_engine() -> Engine:
    assert _engine is not None, "init_engine() must be called first"
    return _engine


def get_db() -> Iterator[Session]:
    assert _SessionLocal is not None, "init_engine() must be called first"
    db = _SessionLocal()
    try:
        yield db
    finally:
        db.close()


def session_factory() -> sessionmaker[Session]:
    assert _SessionLocal is not None
    return _SessionLocal


def immediate_sqlite_engine(database_url: str, *, foreign_keys: bool, busy_timeout_ms: int) -> Engine:
    """An SQLite engine whose transactions all start with `BEGIN IMMEDIATE`.

    The driver's own transaction handling is switched off (`isolation_level = None`), so the
    begin event below is the only place a transaction starts: the write lock is taken before
    anything is read, and read-check-write sequences inside one transaction are atomic across
    threads and processes. This does not depend on Python's `sqlite3` default, which changes
    in 3.16. Used by migrations (foreign keys off) and by the verification store (on). The web
    application's own engine (`init_engine`) is NOT built this way until E2.4."""
    if make_url(database_url).get_backend_name() != "sqlite":
        raise ValueError("only SQLite is supported")
    timeout_ms = int(busy_timeout_ms)
    engine = create_engine(
        database_url,
        poolclass=NullPool,
        connect_args={"check_same_thread": False, "timeout": timeout_ms / 1000},
    )

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection, _record):
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        cursor.execute(f"PRAGMA foreign_keys = {'ON' if foreign_keys else 'OFF'}")
        cursor.execute(f"PRAGMA busy_timeout = {timeout_ms}")
        cursor.close()

    @event.listens_for(engine, "begin")
    def _on_begin(connection):
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


def create_verification_engine(database_url: str, *, busy_timeout_ms: int = 5000) -> Engine:
    """Engine for the persistent verification store only (Phase E2.2): `BEGIN IMMEDIATE`
    transactions with foreign keys enforced."""
    return immediate_sqlite_engine(database_url, foreign_keys=True, busy_timeout_ms=busy_timeout_ms)
