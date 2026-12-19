from __future__ import annotations

from collections.abc import Iterator
from contextvars import ContextVar, Token
from typing import TYPE_CHECKING, NoReturn

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Connection, Engine, RootTransaction, make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import NullPool

if TYPE_CHECKING:
    from .services.verification.sql_store import SqlUnitOfWork, SqlVerificationStore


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


class SharedTransactionBusy(RuntimeError):
    """A serialized SQLite write could not acquire or retain its lock."""

    code = "database_busy"
    retryable = True


def _is_sqlite_busy(error: BaseException) -> bool:
    if not isinstance(error, OperationalError):
        return False
    original = error.orig
    code = getattr(original, "sqlite_errorcode", None)
    if isinstance(code, int) and code & 0xFF in {5, 6}:
        return True
    message = str(original).lower()
    return "locked" in message or "busy" in message


def _raise_shared_busy() -> NoReturn:
    try:
        raise SharedTransactionBusy("database write is busy; retry the command")
    except SharedTransactionBusy as error:
        error.__cause__ = None
        error.__context__ = None
        raise


class _BorrowedSession(Session):
    """Session that may stage ORM work but cannot resolve manager-owned transactions."""

    def commit(self) -> None:
        raise RuntimeError("the shared transaction manager owns commit")

    def rollback(self) -> None:
        raise RuntimeError("the shared transaction manager owns rollback")

    def close(self) -> None:
        raise RuntimeError("the shared transaction manager owns session close")

    def begin(self, nested: bool = False):
        raise RuntimeError("nested session transactions are not permitted")

    def begin_nested(self):
        raise RuntimeError("nested session transactions are not permitted")

    def _manager_commit(self) -> None:
        Session.commit(self)

    def _manager_rollback(self) -> None:
        Session.rollback(self)

    def _manager_close(self) -> None:
        Session.close(self)


class SharedTransactionManager:
    """Own one immediate SQLite transaction and lend its connection to persistence layers."""

    def __init__(self, database_url: str, *, busy_timeout_ms: int = 5000):
        self._engine = immediate_sqlite_engine(
            database_url,
            foreign_keys=True,
            busy_timeout_ms=busy_timeout_ms,
        )
        self._active: ContextVar[bool] = ContextVar(f"shared_transaction_active_{id(self)}", default=False)
        self._disposed = False

    def write(self) -> _SharedWriteContext:
        if self._disposed:
            raise RuntimeError("shared transaction manager is disposed")
        return _SharedWriteContext(self)

    def dispose(self) -> None:
        if self._active.get():
            raise RuntimeError("cannot dispose a manager with an active transaction")
        if not self._disposed:
            self._engine.dispose()
            self._disposed = True


class _SharedWriteContext:
    """A single-use context whose manager owns the root transaction and all resources."""

    def __init__(self, manager: SharedTransactionManager):
        self._manager = manager
        self._connection: Connection | None = None
        self._root: RootTransaction | None = None
        self._session: _BorrowedSession | None = None
        self._uow = None
        self._active_token: Token[bool] | None = None
        self._entered = False
        self._closed = False

    @property
    def connection(self) -> Connection:
        self._require_active()
        return self._connection

    @property
    def session(self) -> Session:
        self._require_active()
        return self._session

    def verification_uow(self, store: SqlVerificationStore) -> SqlUnitOfWork:
        self._require_active()
        if self._uow is not None:
            raise RuntimeError("only one verification UOW may be borrowed per transaction")
        from .services.verification.sql_store import SqlUnitOfWork

        self._uow = SqlUnitOfWork(store, self._connection)
        return self._uow

    def __enter__(self) -> _SharedWriteContext:
        if self._entered or self._manager._active.get():
            raise RuntimeError("nested or repeated shared transactions are not permitted")
        if self._manager._disposed:
            raise RuntimeError("shared transaction manager is disposed")
        self._entered = True
        self._active_token = self._manager._active.set(True)
        try:
            self._connection = self._manager._engine.connect()
            self._root = self._connection.begin()
            self._session = _BorrowedSession(
                bind=self._connection,
                autoflush=False,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            )
            return self
        except BaseException as error:
            self._rollback()
            self._close()
            if _is_sqlite_busy(error):
                _raise_shared_busy()
            raise

    def __exit__(self, exc_type, exc, tb) -> bool:
        try:
            if exc is not None:
                self._rollback()
                if _is_sqlite_busy(exc):
                    _raise_shared_busy()
                return False
            try:
                self._commit()
            except BaseException as error:
                self._rollback()
                if _is_sqlite_busy(error):
                    _raise_shared_busy()
                raise
            return False
        finally:
            self._close()

    def _require_active(self) -> None:
        if not self._entered or self._closed or self._connection is None or self._root is None:
            raise RuntimeError("shared transaction context is not active")

    def _commit(self) -> None:
        self._require_active()
        self._session.flush()
        if self._uow is not None:
            self._uow.flush()
        if self._session.in_transaction():
            self._session._manager_commit()
        self._root.commit()

    def _rollback(self) -> None:
        if self._session is not None and self._session.in_transaction():
            try:
                self._session._manager_rollback()
            except BaseException:
                pass
        if self._root is not None and self._root.is_active:
            try:
                self._root.rollback()
            except BaseException:
                pass

    def _close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._session is not None:
                self._session._manager_close()
        finally:
            try:
                if self._connection is not None:
                    self._connection.close()
            finally:
                if self._active_token is not None:
                    self._manager._active.reset(self._active_token)
