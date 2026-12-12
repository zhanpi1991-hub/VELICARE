from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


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
