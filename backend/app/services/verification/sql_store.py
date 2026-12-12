"""SQL-backed verification store (Phase E2.2). SQLite only.

Persists what `InMemoryVerificationStore` keeps in memory, in the tables created by
`migrations/versions/0002_verification_state.py`:

    VerificationRecord -> donation_verifications
    Attempt            -> verification_attempts
    AuditEntry         -> verification_events      (internal; not the public audit chain)
    idempotency        -> verification_operator_requests (SHA-256 of the key only)

`transaction()` yields a unit of work with the same attribute surface the service already uses
(`records`, `attempts`, `audit.append`, `idempotency`, `claim`, `claimed_by_other`), so the
verification rules in `service.py` / `state.py` run unchanged. Guarantees:

* Every transaction starts with `BEGIN IMMEDIATE` (`db.create_verification_engine`): the write
  lock is held from the first read, so read-check-write is atomic across threads and processes.
* Every UPDATE of a record is a compare-and-set on `row_revision`; a lost race raises
  `StoreConflict` and rolls the whole transaction back.
* A locked or busy database raises `VerificationBusy` (503 through the router's default mapping).
  Nothing is written.
* Every value is validated against the contract and the service's code registries BEFORE any
  SQL is sent; free text cannot reach the database.
* Output claims are NOT persisted in E2.2 (they are Phase E2.3). The store therefore:
  - refuses a non-persistent claim registry unless `allow_volatile_claims=True` (tests only);
  - never lets an operator move an intent from `review` to `confirmed`
    (`OperatorAcceptanceUnavailable`), because a supplied or seen identity is not proof of
    uniqueness without a persistent, atomic claim.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DatabaseError as DBAPIDatabaseError
from sqlalchemy.exc import IntegrityError, OperationalError

from ...db import create_verification_engine
from ...models import DonationVerification, VerificationAttempt, VerificationEvent, VerificationOperatorRequest
from . import state as _state
from .claims import ClaimRegistry
from .contract import (
    MAX_BLOCK_HEIGHT,
    MAX_OUTPUT_INDEX,
    POOL_IRONWOOD,
    REASON_CODES,
    OutputIdentity,
    Retry,
    VerificationResult,
    VerifierStatus,
)
from .idempotency import idempotency_key_problem
from .service import SERVICE_CODES, Outcome, OutputClaimsUnavailable, VerificationBusy, VerificationStoreUnavailable
from .state import VState
from .store import Attempt, AuditEntry, VerificationRecord

DV = DonationVerification.__table__
VA = VerificationAttempt.__table__
VE = VerificationEvent.__table__
VOR = VerificationOperatorRequest.__table__


# --- errors ---------------------------------------------------------------------------------------


class StoreConflict(VerificationBusy):
    """A compare-and-set on `row_revision` (or on an unfinished attempt) matched no row."""

    code = "verification_busy"


# The service refuses operator acceptance itself (`OutputClaimsUnavailable`) before touching the
# store. The flush check below is a second, independent line of defence that raises the same error.
OperatorAcceptanceUnavailable = OutputClaimsUnavailable


class InvalidStoreValue(ValueError):
    """A value failed validation before being written. Indicates a bug; nothing was written."""


# --- validation -----------------------------------------------------------------------------------

_TXID = re.compile(r"[0-9a-f]{64}")
_SCHEMA = re.compile(r"sha256:[0-9a-f]{64}")
_ID = re.compile(r"[A-Za-z0-9_-]{1,36}")
_REVIEW_CODES = frozenset(v for k, v in vars(_state).items() if k.startswith("REVIEW_") and isinstance(v, str))
_REJECTED_CODES = frozenset(c for c, (s, _) in REASON_CODES.items() if s is VerifierStatus.REJECTED)
REVIEW_REASONS = _REVIEW_CODES | _REJECTED_CODES
EVENT_REASONS = REVIEW_REASONS | frozenset(REASON_CODES) | {"intent_expired"}
OUTCOMES = frozenset({"applied", "no_change", "stale_discarded", "reader_error", "result_invalid", "not_attempted"})
TRIGGERS = frozenset({"donor", "operator", "sweep"})
METHODS = frozenset({"wallet_verified", "operator_reviewed"})


def _fail(what: str) -> None:
    raise InvalidStoreValue(f"refusing to store invalid {what}")


def _check_id(value: str | None, what: str, *, required: bool = True) -> None:
    if value is None:
        if required:
            _fail(what)
        return
    if type(value) is not str or not _ID.fullmatch(value):
        _fail(what)


def _check_aware(value: datetime | None, what: str, *, required: bool = False) -> None:
    if value is None:
        if required:
            _fail(what)
        return
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        _fail(what)


def _check_int(value: int | None, lo: int, hi: int, what: str) -> None:
    if value is not None and (type(value) is not int or not lo <= value <= hi):
        _fail(what)


def _check_identity(identity: OutputIdentity | None, what: str) -> None:
    if identity is None:
        return
    if not (isinstance(identity, tuple) and len(identity) == 3):
        _fail(what)
    txid, pool, index = identity
    if type(txid) is not str or not _TXID.fullmatch(txid) or pool != POOL_IRONWOOD:
        _fail(what)
    _check_int(index, 0, MAX_OUTPUT_INDEX, what)


def _check_result(r: VerificationResult) -> None:
    """Second line of defence: the parser already enforced contract v1 shape rules."""
    if not isinstance(r.status, VerifierStatus) or r.reason not in REASON_CODES:
        _fail("verifier result code")
    status, retry = REASON_CODES[r.reason]
    if r.status is not status or r.retry is not retry:
        _fail("verifier result status/retry")
    _check_aware(r.verified_at, "result verified_at", required=True)
    if r.schema_version is not None and not _SCHEMA.fullmatch(r.schema_version):
        _fail("schema fingerprint")
    if r.txid is not None and not _TXID.fullmatch(r.txid):
        _fail("result txid")
    if (r.output_pool is None) != (r.output_index is None) or (r.output_pool is not None and r.txid is None):
        _fail("result output identity")
    if r.output_pool is not None:
        _check_identity((r.txid, r.output_pool, r.output_index), "result output identity")
    _check_int(r.mined_height, 1, MAX_BLOCK_HEIGHT, "mined height")
    _check_int(r.confirmations, 0, MAX_BLOCK_HEIGHT, "confirmations")


def _check_record(rec: VerificationRecord) -> None:
    _check_id(rec.intent_id, "intent id")
    if not isinstance(rec.state, VState):
        _fail("state")
    _check_int(rec.version, 0, 2**62, "version")
    _check_identity(rec.seen_identity, "seen identity")
    _check_identity(rec.claimed_identity, "claimed identity")
    _check_int(rec.seen_mined_height, 1, MAX_BLOCK_HEIGHT, "seen mined height")
    if rec.confirmation_method is not None and rec.confirmation_method not in METHODS:
        _fail("confirmation method")
    if rec.review_reason is not None and rec.review_reason not in REVIEW_REASONS:
        _fail("review reason")
    if rec.state is VState.REVIEW and rec.review_reason is None:
        _fail("review without reason")
    _check_int(rec.consecutive_retryable, 0, 2**31, "retry counter")
    for name in ("last_result_at", "next_check_after", "in_flight_since", "last_attempt_finished_at"):
        _check_aware(getattr(rec, name), name)
    _check_id(rec.in_flight_attempt_id, "in-flight attempt id", required=False)
    _check_id(rec.last_attempt_id, "last attempt id", required=False)
    if (rec.in_flight_attempt_id is None) != (rec.in_flight_since is None):
        _fail("in-flight pair")
    if type(rec.auto_paused) is not bool:
        _fail("auto_paused")
    if rec.last_result is not None:
        _check_result(rec.last_result)


def _check_attempt(a: Attempt) -> None:
    _check_id(a.attempt_id, "attempt id")
    _check_id(a.intent_id, "attempt intent id")
    if a.trigger not in TRIGGERS:
        _fail("attempt trigger")
    _check_aware(a.started_at, "attempt started_at", required=True)
    _check_int(a.base_version, 0, 2**62, "attempt base version")
    _check_aware(a.finished_at, "attempt finished_at")
    if (a.finished_at is None) != (a.outcome is None):
        _fail("attempt finished/outcome pair")
    if a.outcome is not None and a.outcome not in OUTCOMES:
        _fail("attempt outcome")
    if a.result is not None:
        _check_result(a.result)
        if (a.status, a.reason, a.retry, a.output_identity) != (
                a.result.status.value, a.result.reason, a.result.retry, a.result.output_identity):
            _fail("attempt result summary")
    elif a.status is not None:
        _fail("attempt status without result")  # a status needs its verified_at
    elif a.reason is not None:
        if a.reason not in SERVICE_CODES or a.retry is not SERVICE_CODES[a.reason]:
            _fail("attempt service code")
    _check_identity(a.output_identity, "attempt output identity")
    if a.transition is not None:
        src, dst = a.transition
        VState(src), VState(dst)


def _check_event(e: AuditEntry) -> None:
    _check_aware(e.at, "event time", required=True)
    _check_id(e.intent_id, "event intent id")
    if e.actor not in ("verifier", "clock", "operator"):
        _fail("event actor")
    if e.action not in ("verification.transition", "verification.review_resolved"):
        _fail("event action")
    VState(e.from_state), VState(e.to_state)
    if e.reason is not None and e.reason not in EVENT_REASONS:
        _fail("event reason")


def idempotency_key_hash(key: str) -> str:
    """SHA-256 of the operator's idempotency key. Only this is stored (decision U4)."""
    if idempotency_key_problem(key) is not None:
        _fail("idempotency key")  # hashing a weak key would not make it strong
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


# --- row <-> dataclass ----------------------------------------------------------------------------


def _identity(txid, pool, index) -> OutputIdentity | None:
    return None if txid is None else (txid, pool, index)


def _split(identity: OutputIdentity | None) -> tuple:
    return (None, None, None) if identity is None else identity


def _result_from_row(row) -> VerificationResult | None:
    if row is None or row.status is None:
        return None
    return VerificationResult(
        status=VerifierStatus(row.status), reason=row.reason, retry=Retry(row.retry),
        verified_at=row.verified_at, schema_version=row.schema_version, txid=row.txid,
        output_pool=row.output_pool, output_index=row.output_index,
        mined_height=row.mined_height, confirmations=row.confirmations,
    )


def _attempt_from_row(row) -> Attempt:
    result = _result_from_row(row)
    return Attempt(
        attempt_id=row.attempt_id, intent_id=row.intent_id, trigger=row.triggered_by,
        started_at=row.started_at, base_version=row.base_version, finished_at=row.finished_at,
        outcome=row.outcome, status=row.status, reason=row.reason,
        retry=Retry(row.retry) if row.retry is not None else None,
        transition=None if row.transition_from is None else (row.transition_from, row.transition_to),
        output_identity=_identity(row.txid, row.output_pool, row.output_index),
        result=result,
    )


def _attempt_values(a: Attempt) -> dict:
    r = a.result
    txid, pool, index = _split(a.output_identity)
    return dict(
        attempt_id=a.attempt_id, intent_id=a.intent_id, triggered_by=a.trigger,
        started_at=a.started_at, base_version=a.base_version, finished_at=a.finished_at,
        outcome=a.outcome, status=a.status, reason=a.reason,
        retry=a.retry.value if a.retry is not None else None,
        txid=txid, output_pool=pool, output_index=index,
        mined_height=r.mined_height if r else None, confirmations=r.confirmations if r else None,
        schema_version=r.schema_version if r else None, verified_at=r.verified_at if r else None,
        transition_from=a.transition[0] if a.transition else None,
        transition_to=a.transition[1] if a.transition else None,
    )


def _record_values(rec: VerificationRecord) -> dict:
    s_txid, s_pool, s_index = _split(rec.seen_identity)
    c_txid, c_pool, c_index = _split(rec.claimed_identity)
    return dict(
        state=rec.state.value, version=rec.version,
        seen_txid=s_txid, seen_output_pool=s_pool, seen_output_index=s_index,
        seen_mined_height=rec.seen_mined_height,
        claimed_txid=c_txid, claimed_output_pool=c_pool, claimed_output_index=c_index,
        confirmation_method=rec.confirmation_method, review_reason=rec.review_reason,
        last_result_at=rec.last_result_at, consecutive_retryable=rec.consecutive_retryable,
        next_check_after=rec.next_check_after, auto_paused=rec.auto_paused,
        in_flight_attempt_id=rec.in_flight_attempt_id, in_flight_since=rec.in_flight_since,
        last_attempt_id=rec.last_attempt_id, last_attempt_finished_at=rec.last_attempt_finished_at,
    )


def _busy(exc: OperationalError) -> bool:
    text = str(exc.orig if exc.orig is not None else exc).lower()
    return "locked" in text or "busy" in text


def _unavailable(exc: DBAPIDatabaseError) -> VerificationBusy | VerificationStoreUnavailable:
    """Locked or busy: retry later. Anything else (cannot open, not a database, disk I/O): the store
    is unavailable. Neither carries the driver message, which can contain a file path."""
    if isinstance(exc, OperationalError) and _busy(exc):
        return VerificationBusy()
    return VerificationStoreUnavailable()


def _rollback_quietly(conn) -> None:
    try:
        conn.rollback()
    except DBAPIDatabaseError:
        pass  # the connection is unusable; closing it discards the transaction


# --- unit of work ---------------------------------------------------------------------------------


class _Records:
    """`st.records`: loads rows on first access, remembers the loaded copy and row_revision."""

    def __init__(self, conn: Connection):
        self._conn = conn
        self.loaded: dict[str, tuple[VerificationRecord, VerificationRecord, int, str | None]] = {}
        self.new: dict[str, VerificationRecord] = {}

    def _load(self, intent_id: str) -> VerificationRecord | None:
        if intent_id in self.new:
            return self.new[intent_id]
        if intent_id in self.loaded:
            return self.loaded[intent_id][0]
        row = self._conn.execute(sa.select(DV).where(DV.c.intent_id == intent_id)).first()
        if row is None:
            return None
        last_result = None
        if row.last_result_attempt_id is not None:
            last_result = _result_from_row(
                self._conn.execute(sa.select(VA).where(VA.c.attempt_id == row.last_result_attempt_id)).first())
        rec = VerificationRecord(
            intent_id=row.intent_id, state=VState(row.state), version=row.version,
            seen_identity=_identity(row.seen_txid, row.seen_output_pool, row.seen_output_index),
            seen_mined_height=row.seen_mined_height,
            claimed_identity=_identity(row.claimed_txid, row.claimed_output_pool, row.claimed_output_index),
            confirmation_method=row.confirmation_method, review_reason=row.review_reason,
            last_result=last_result, last_result_at=row.last_result_at,
            consecutive_retryable=row.consecutive_retryable, next_check_after=row.next_check_after,
            in_flight_attempt_id=row.in_flight_attempt_id, in_flight_since=row.in_flight_since,
            last_attempt_id=row.last_attempt_id, last_attempt_finished_at=row.last_attempt_finished_at,
            auto_paused=bool(row.auto_paused),
        )
        self.loaded[intent_id] = (rec, replace(rec), row.row_revision, row.last_result_attempt_id)
        return rec

    def get(self, intent_id: str, default=None):
        rec = self._load(intent_id)
        return default if rec is None else rec

    def __getitem__(self, intent_id: str) -> VerificationRecord:
        rec = self._load(intent_id)
        if rec is None:
            raise KeyError(intent_id)
        return rec

    def __contains__(self, intent_id: str) -> bool:
        return self._load(intent_id) is not None

    def __setitem__(self, intent_id: str, rec: VerificationRecord) -> None:
        if self._load(intent_id) is not None:
            raise InvalidStoreValue("a verification record is never replaced, only updated")
        if rec.intent_id != intent_id:
            _fail("record key")
        self.new[intent_id] = rec

    def setdefault(self, intent_id: str, default: VerificationRecord) -> VerificationRecord:
        rec = self._load(intent_id)
        if rec is None:
            self[intent_id] = default
            return default
        return rec


class _Attempts:
    """`st.attempts`."""

    def __init__(self, conn: Connection):
        self._conn = conn
        self.loaded: dict[str, tuple[Attempt, Attempt]] = {}
        self.new: dict[str, Attempt] = {}

    def _load(self, attempt_id: str) -> Attempt | None:
        if attempt_id in self.new:
            return self.new[attempt_id]
        if attempt_id in self.loaded:
            return self.loaded[attempt_id][0]
        row = self._conn.execute(sa.select(VA).where(VA.c.attempt_id == attempt_id)).first()
        if row is None:
            return None
        a = _attempt_from_row(row)
        self.loaded[attempt_id] = (a, replace(a))
        return a

    def get(self, attempt_id: str, default=None):
        a = self._load(attempt_id)
        return default if a is None else a

    def __getitem__(self, attempt_id: str) -> Attempt:
        a = self._load(attempt_id)
        if a is None:
            raise KeyError(attempt_id)
        return a

    def __setitem__(self, attempt_id: str, a: Attempt) -> None:
        if self._load(attempt_id) is not None or a.attempt_id != attempt_id:
            raise InvalidStoreValue("attempt ids are unique and never reused")
        self.new[attempt_id] = a


class _Events:
    """`st.audit`: append-only within a transaction."""

    def __init__(self):
        self.new: list[AuditEntry] = []

    def append(self, entry: AuditEntry) -> None:
        self.new.append(entry)


class _Idempotency:
    """`st.idempotency`: keyed by the raw key in memory; only its SHA-256 reaches the database."""

    def __init__(self, conn: Connection):
        self._conn = conn
        self.new: dict[str, tuple[tuple, Outcome]] = {}

    def get(self, key: str, default=None):
        h = idempotency_key_hash(key)
        if h in self.new:
            return self.new[h]
        row = self._conn.execute(sa.select(VOR).where(VOR.c.key_hash == h)).first()
        if row is None:
            return default
        params = (row.intent_id, bool(row.accept), row.expected_version)
        out = Outcome(row.intent_id, VState(row.result_state), row.result_version, row.outcome, row.reason)
        return params, out

    def __setitem__(self, key: str, value: tuple[tuple, Outcome]) -> None:
        h = idempotency_key_hash(key)
        if h in self.new or self.get(key) is not None:
            raise InvalidStoreValue("an idempotency key is recorded once")
        self.new[h] = value


class SqlUnitOfWork:
    def __init__(self, store: SqlVerificationStore, conn: Connection, claims):
        self._store, self._conn, self._claims = store, conn, claims
        self.records = _Records(conn)
        self.attempts = _Attempts(conn)
        self.audit = _Events()
        self.idempotency = _Idempotency(conn)

    # claims go through the (E2.2: test-only) registry session
    def claim(self, identity: OutputIdentity, intent_id: str) -> bool:
        return self._claims.claim(identity, intent_id)

    def claimed_by_other(self, identity: OutputIdentity | None, intent_id: str) -> bool:
        return self._claims.claimed_by_other(identity, intent_id)

    # -- flush ---------------------------------------------------------------------------------

    def flush(self) -> None:
        """Validate everything first, then write in foreign-key order. Any failure raises and the
        caller rolls the whole transaction back."""
        now = self._store.clock()
        changed_records = [(rec, rev, last_id) for rec, snap, rev, last_id in self.records.loaded.values()
                           if rec != snap]
        changed_attempts = [a for a, snap in self.attempts.loaded.values() if a != snap]

        # Operator acceptance is impossible without persistent, atomic claims (clarification 1).
        for rec, snap, _rev, _last in self.records.loaded.values():
            if snap.state is VState.REVIEW and rec.state is VState.CONFIRMED:
                raise OperatorAcceptanceUnavailable()

        for rec in self.records.new.values():
            _check_record(rec)
            if rec.state is VState.CONFIRMED and rec.confirmation_method == "operator_reviewed":
                raise OperatorAcceptanceUnavailable()
        for rec, _rev, _last in changed_records:
            _check_record(rec)
        for a in [*self.attempts.new.values(), *changed_attempts]:
            _check_attempt(a)
        for e in self.audit.new:
            _check_event(e)
        for h, (params, out) in self.idempotency.new.items():
            intent_id, accept, expected_version = params
            _check_id(intent_id, "idempotency intent id")
            if type(accept) is not bool or type(expected_version) is not int:
                _fail("idempotency parameters")
            if out.outcome != "operator_resolved" or out.state not in (VState.CONFIRMED, VState.EXPIRED):
                _fail("idempotency outcome")
            if out.reason is not None and out.reason not in REVIEW_REASONS:
                _fail("idempotency reason")

        c = self._conn
        for rec in self.records.new.values():
            c.execute(sa.insert(DV).values(intent_id=rec.intent_id, row_revision=0, created_at=now,
                                           updated_at=now, last_result_attempt_id=self._result_attempt(rec, None, None),
                                           **_record_values(rec)))
        for rec, rev, last_id in changed_records:
            snap = self.records.loaded[rec.intent_id][1]
            values = _record_values(rec)
            values["last_result_attempt_id"] = self._result_attempt(rec, snap, last_id)
            n = c.execute(sa.update(DV).where(DV.c.intent_id == rec.intent_id, DV.c.row_revision == rev)
                          .values(row_revision=rev + 1, updated_at=now, **values)).rowcount
            if n != 1:
                raise StoreConflict()
        # Attempts: finish/update loaded ones before inserting new ones (one running attempt
        # per intent is a unique index).
        for a in changed_attempts:
            n = c.execute(sa.update(VA).where(VA.c.attempt_id == a.attempt_id, VA.c.finished_at.is_(None))
                          .values(**_attempt_values(a))).rowcount
            if n != 1:
                raise StoreConflict()
        for a in self.attempts.new.values():
            # An attempt still running here had its lease expire (the service only starts a new
            # attempt then): mark it superseded so its late reply is still recorded as stale.
            c.execute(sa.update(VA).where(VA.c.intent_id == a.intent_id, VA.c.finished_at.is_(None),
                                          VA.c.superseded_at.is_(None), VA.c.attempt_id != a.attempt_id)
                      .values(superseded_at=a.started_at))
            c.execute(sa.insert(VA).values(**_attempt_values(a)))
        for e in self.audit.new:
            c.execute(sa.insert(VE).values(intent_id=e.intent_id, at=e.at, actor=e.actor, action=e.action,
                                           from_state=e.from_state, to_state=e.to_state, reason=e.reason))
        for h, ((intent_id, accept, expected_version), out) in self.idempotency.new.items():
            c.execute(sa.insert(VOR).values(key_hash=h, intent_id=intent_id, accept=accept,
                                            expected_version=expected_version, result_state=out.state.value,
                                            result_version=out.version, outcome=out.outcome, reason=out.reason,
                                            created_at=now))

    @staticmethod
    def _result_attempt(rec: VerificationRecord, snap: VerificationRecord | None, last_id: str | None) -> str | None:
        """The attempt whose result is `rec.last_result`. The service sets `last_result` and
        `last_attempt_id` together when it applies a result."""
        if rec.last_result is None:
            return None
        if snap is not None and rec.last_result == snap.last_result:
            return last_id
        return rec.last_attempt_id


# --- store ----------------------------------------------------------------------------------------


class SqlVerificationStore:
    """Persistent verification state. NOT complete before Phase E2.3: claims are not persisted,
    so `persistent` is False and operator acceptance is refused. Nothing under `app/` constructs
    this store; `app.state.verification_service` stays None in production."""

    def __init__(self, database_url: str, *, claims: ClaimRegistry, allow_volatile_claims: bool = False,
                 busy_timeout_ms: int = 5000, clock: Callable[[], datetime] = lambda: datetime.now(UTC)):
        if not claims.persistent and not allow_volatile_claims:
            raise ValueError(
                "SqlVerificationStore refuses a non-persistent claim registry: claims would be lost on "
                "restart while verification state survives. Persistent claims are Phase E2.3. "
                "Tests may pass allow_volatile_claims=True.")
        self.claims_registry = claims
        self.clock = clock
        self._engine = create_verification_engine(database_url, busy_timeout_ms=busy_timeout_ms)

    @property
    def persistent(self) -> bool:
        return bool(self.claims_registry.persistent)

    # Operator acceptance needs claims stored in the same database transaction (Phase E2.3).
    supports_operator_acceptance = False

    def dispose(self) -> None:
        self._engine.dispose()

    @contextmanager
    def transaction(self) -> Iterator[SqlUnitOfWork]:
        try:
            conn = self._engine.connect()
        except DBAPIDatabaseError as exc:
            raise _unavailable(exc) from None
        try:
            try:
                conn.begin()  # BEGIN IMMEDIATE (engine begin event)
            except DBAPIDatabaseError as exc:
                raise _unavailable(exc) from None
            # Registry lock is taken only after the database lock: always the same order.
            with self.claims_registry.session() as staged:
                uow = SqlUnitOfWork(self, conn, staged)
                try:
                    yield uow
                    uow.flush()
                    conn.commit()
                except IntegrityError:
                    conn.rollback()
                    raise  # a constraint caught a bug: fail loudly, never retry blindly
                except DBAPIDatabaseError as exc:
                    _rollback_quietly(conn)
                    raise _unavailable(exc) from None
                except BaseException:
                    conn.rollback()
                    raise
                # Only after COMMIT, and still under the registry lock, so the next transaction
                # (which takes the registry lock after its BEGIN IMMEDIATE) always sees it.
                # Discarded on rollback.
                self.claims_registry.publish(staged)
        finally:
            conn.close()

    # -- read-only inspection (tests and operations) ------------------------------------------

    def _read(self, statement):
        with self._engine.connect() as conn:
            return conn.execute(statement).fetchall()

    @property
    def records(self) -> dict[str, VerificationRecord]:
        out = {}
        with self.transaction() as st:
            for (intent_id,) in st._conn.execute(sa.select(DV.c.intent_id)).fetchall():
                out[intent_id] = replace(st.records[intent_id])
        return out

    @property
    def attempts(self) -> dict[str, Attempt]:
        return {r.attempt_id: _attempt_from_row(r) for r in self._read(sa.select(VA).order_by(VA.c.started_at))}

    @property
    def audit(self) -> list[AuditEntry]:
        return [AuditEntry(r.at, r.actor, r.action, r.intent_id, r.from_state, r.to_state, r.reason)
                for r in self._read(sa.select(VE).order_by(VE.c.id))]

    @property
    def claims(self) -> dict[OutputIdentity, str]:
        return self.claims_registry.snapshot()
