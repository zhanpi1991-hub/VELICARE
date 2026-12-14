"""Verification service: turns reader results into donation verification state.

* Takes intent facts only from an `IntentSource` (persisted data), never from a request.
* Calls a `VerificationReader`; never opens a wallet database itself.
* Accepts only strictly valid version-1 results (`contract.parse_result`).
* Applies results through the pure state machine in `state.py`.
* Records every attempt separately from the intent's state: a failed attempt changes no state.
* Disabled unless `ServiceConfig.enabled` is True (default False).

E1: storage is `InMemoryVerificationStore` (not persistent). Nothing here writes the legacy
`donation_intents.status` column, so no real donation can be confirmed by this service.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from .contract import (
    MAX_BLOCK_HEIGHT,
    MAX_OUTPUT_INDEX,
    PINNED_SCHEMA_VERSION,
    POOL_IRONWOOD,
    ContractError,
    Retry,
    VerificationResult,
    VerifierStatus,
    parse_result,
)
from .idempotency import idempotency_key_problem
from .intents import IntentRecord, IntentSource, reference_memo, utcnow
from .reader import PriorObservation, ReaderError, ReaderRequest, VerificationReader
from .state import REVIEW_CONFIRMED_MOVED, REVIEW_PAYMENT_MOVED, Actor, VState, check_transition, decide
from .store import Attempt, AuditEntry, InMemoryVerificationStore, VerificationRecord

TRIGGERS = frozenset({"donor", "operator", "sweep"})

# Service-level attempt codes (not verifier codes). Retry class for each.
SERVICE_CODES: dict[str, Retry] = {
    "reader_unavailable": Retry.LATER,
    "reader_timeout": Retry.LATER,
    "reader_failed": Retry.LATER,
    "result_invalid": Retry.OPERATOR,
    "schema_version_unexpected": Retry.OPERATOR,
    "intent_created_height_unknown": Retry.OPERATOR,
    # Stored, but not a usable block height (corrupt or wrong type). Distinct from the verifier's
    # own `intent_created_height_invalid`. Never "repaired": an operator must look (fail closed).
    "intent_created_height_unusable": Retry.OPERATOR,
}


@dataclass(frozen=True)
class ServiceConfig:
    enabled: bool = False
    expected_schema_version: str = PINNED_SCHEMA_VERSION
    reader_timeout_s: float = 10.0
    attempt_lease: timedelta = timedelta(seconds=30)
    donor_cooldown: timedelta = timedelta(seconds=15)
    retry_base: timedelta = timedelta(seconds=30)
    retry_cap: timedelta = timedelta(minutes=10)


class VerificationError(Exception):
    code = "verification_error"


class VerificationDisabled(VerificationError):
    code = "verification_disabled"


class IntentNotFound(VerificationError):
    code = "intent_not_found"


class NotEligible(VerificationError):
    code = "not_wallet_verified_mode"


class NotInReview(VerificationError):
    code = "not_in_review"


class VersionConflict(VerificationError):
    code = "state_changed"


class OutputAlreadyClaimed(VerificationError):
    code = "output_already_claimed"


class IdempotencyConflict(VerificationError):
    code = "idempotency_key_reused"


class IdempotencyKeyInvalid(VerificationError, ValueError):
    """The key is not in the format documented in `idempotency.py`. The key is never echoed."""

    code = "idempotency_key_invalid"

    def __init__(self, problem: str):
        super().__init__(problem)
        self.problem = problem


class OutputIdentityRequired(VerificationError):
    """Operator acceptance needs one specific, well-formed output identity, seen by the verifier
    for this intent and not contradicted by its latest result (decision U5). Fails closed."""

    code = "output_identity_required"


class OutputClaimsUnavailable(VerificationError):
    """The store cannot claim an output persistently and atomically with the state change, so an
    operator may not confirm (clarification 1). The intent stays in review. Until Phase E2.3.3
    (the operator acceptance write path) this applies to every SQL-backed store."""

    code = "output_claims_unavailable"


class VerificationStoreUnavailable(VerificationError):
    """The verification database cannot be opened or read (missing, not a database, I/O error).
    Nothing was written. Fails closed: no reader call, no state change."""

    code = "verification_store_unavailable"


class VerificationStoreNotPersistent(VerificationStoreUnavailable):
    """The store does not keep verification state and output claims durably (`persistent` is not
    exactly True) and was not explicitly constructed as a test-only reference store
    (`test_only` exactly True). Such a store may not authorize any verification transition or
    operator acceptance (audit L3). Raised when the service is built and again before every
    write path, so swapping the store later cannot bypass it. Nothing is read or written."""

    code = "verification_store_not_persistent"


def require_durable_store(store) -> None:
    """The runtime persistence guard (audit L3). Accepts a store that declares `persistent is
    True` (the SQL store) or an in-memory reference store constructed with `test_only=True`
    (tests only; nothing under `app/` does so). Anything else, including a missing or merely
    truthy attribute, raises `VerificationStoreNotPersistent`. There is no fallback."""
    if getattr(store, "persistent", None) is True or getattr(store, "test_only", None) is True:
        return
    raise VerificationStoreNotPersistent()


class VerificationBusy(VerificationError):
    """The store was locked by another writer or changed underneath the transaction. Nothing
    was written; retry later."""

    code = "verification_busy"


LABEL_FORMAT = re.compile(r"[a-z0-9_.]+")


class VerificationIntegrityViolation(VerificationError):
    """The database refused a write: a constraint, foreign key or trigger caught something the
    service should never send (E2.3.2). The whole transaction was rolled back and nothing was
    written. Fails closed and is never retried automatically.

    Carries only fixed, data-free diagnostics: `kind` (the class of failure) and `constraint` (a
    label from a fixed list, e.g. `verification_output_claims.output`). Never the driver message,
    SQL, parameters, identities or paths. This base class is the UNEXPECTED kind: a failure the
    classifier does not recognise is never reported as a business conflict."""

    code = "verification_integrity_violation"
    kind = "unexpected"

    def __init__(self, constraint: str = "unknown"):
        # Labels are fixed identifiers in LABEL_FORMAT. Anything else is replaced, so no caller can
        # put free text (a value, a driver message) into the diagnostics by mistake (audit L2).
        if not isinstance(constraint, str) or not LABEL_FORMAT.fullmatch(constraint):
            constraint = "nonconforming_label"
        super().__init__(f"{self.kind}: {constraint}")
        self.constraint = constraint


class OutputClaimConflict(VerificationIntegrityViolation, OutputAlreadyClaimed):
    """The output is already claimed (the claims table's primary key refused a second claim).
    Also an `OutputAlreadyClaimed`, so callers handling that domain error handle this one."""

    code = "output_already_claimed"
    kind = "output_already_claimed"


class VerificationStateConflict(VerificationIntegrityViolation):
    """Duplicate or conflicting verification state: a unique key other than the output claim
    (a second record, attempt, running attempt, operator request, or a second claim for one
    intent)."""

    code = "verification_state_conflict"
    kind = "state_conflict"


class VerificationStateInvalid(VerificationIntegrityViolation):
    """Invalid or inconsistent persistence state: a CHECK, NOT NULL or foreign-key constraint, or
    one of the claim/record consistency triggers, refused the write."""

    code = "verification_state_invalid"
    kind = "invalid_state"


# Review reasons where the verifier has seen more than one candidate payment for the intent: an
# operator cannot accept "the" payment because there is no single one.
AMBIGUOUS_REVIEW_REASONS = frozenset({REVIEW_PAYMENT_MOVED, REVIEW_CONFIRMED_MOVED,
                                      "multiple_outputs_carry_reference"})


def acceptable_identity(rec: VerificationRecord) -> bool:
    """True only if the record names exactly one valid output an operator could accept."""
    ident = rec.seen_identity
    if ident is None or not isinstance(ident, tuple) or len(ident) != 3:
        return False
    txid, pool, index = ident
    if not (type(txid) is str and len(txid) == 64 and all(c in "0123456789abcdef" for c in txid)):
        return False
    if type(pool) is not int or pool != POOL_IRONWOOD:
        return False
    if type(index) is not int or not 0 <= index <= MAX_OUTPUT_INDEX:
        return False
    if rec.review_reason in AMBIGUOUS_REVIEW_REASONS:
        return False
    last = rec.last_result.output_identity if rec.last_result is not None else None
    return last is None or last == ident


@dataclass(frozen=True)
class Outcome:
    intent_id: str
    state: VState
    version: int
    # applied | no_change | stale_discarded | reader_error | result_invalid | not_attempted
    # | in_progress | cooldown | not_due | paused | operator_resolved
    outcome: str
    reason: str | None = None
    retry: Retry | None = None
    attempt_id: str | None = None


class VerificationService:
    def __init__(
        self,
        *,
        reader: VerificationReader,
        intents: IntentSource,
        store: InMemoryVerificationStore,
        config: ServiceConfig = ServiceConfig(),
        clock: Callable[[], datetime] = utcnow,
        new_id: Callable[[], str] = lambda: uuid.uuid4().hex,
    ):
        require_durable_store(store)  # fail at construction: no non-durable store is ever wired
        self.reader, self.intents, self.store = reader, intents, store
        self.config, self.clock, self.new_id = config, clock, new_id

    # -- reads -----------------------------------------------------------------------------

    def record(self, intent_id: str) -> VerificationRecord | None:
        with self.store.transaction() as st:
            r = st.records.get(intent_id)
            return replace(r) if r else None

    # -- recheck ---------------------------------------------------------------------------

    def recheck(self, intent_id: str, trigger: str) -> Outcome:
        if not self.config.enabled:
            raise VerificationDisabled()
        require_durable_store(self.store)
        if trigger not in TRIGGERS:
            raise ValueError("unknown trigger")
        intent = self.intents.get(intent_id)
        if intent is None:
            raise IntentNotFound()
        if not intent.eligible:
            raise NotEligible()

        now = self.clock()
        with self.store.transaction() as st:
            rec = st.records.get(intent_id)
            if rec is None:
                rec = st.records[intent_id] = VerificationRecord(intent_id, VState.AWAITING_PAYMENT)
            gate = self._gate(rec, trigger, now)
            if gate:
                return gate
            attempt = Attempt(self.new_id(), intent_id, trigger, now, rec.version)
            st.attempts[attempt.attempt_id] = attempt
            height = intent.created_height
            if height is None:
                return self._finish_failure(rec, attempt, "intent_created_height_unknown", now)
            if type(height) is not int or not 1 <= height <= MAX_BLOCK_HEIGHT:
                return self._finish_failure(rec, attempt, "intent_created_height_unusable", now)
            rec.in_flight_attempt_id, rec.in_flight_since = attempt.attempt_id, now
            rec.last_attempt_id = attempt.attempt_id
            request = self._request(intent, rec)

        text, failure = None, None
        try:
            text = self.reader.verify(request, timeout_s=self.config.reader_timeout_s)
        except ReaderError as e:
            failure = e.code if e.code in SERVICE_CODES else "reader_failed"
        except Exception:
            failure = "reader_failed"

        result: VerificationResult | None = None
        if failure is None:
            try:
                result = parse_result(text)
            except ContractError:
                failure = "result_invalid"
        if result is not None and result.schema_version not in (None, self.config.expected_schema_version):
            failure, result = "schema_version_unexpected", None

        done = self.clock()
        with self.store.transaction() as st:
            rec = st.records[intent_id]
            attempt = st.attempts[attempt.attempt_id]
            current = rec.in_flight_attempt_id == attempt.attempt_id
            if current:
                rec.in_flight_attempt_id = rec.in_flight_since = None
            if failure is not None:
                return self._finish_failure(rec, attempt, failure, done, update_record=current)
            return self._apply(st, intent, rec, attempt, result, done, current)

    def _gate(self, rec: VerificationRecord, trigger: str, now: datetime) -> Outcome | None:
        """Deduplication and pacing. Returns an Outcome when no new attempt should start."""
        if rec.in_flight_attempt_id and rec.in_flight_since + self.config.attempt_lease > now:
            return self._outcome(rec, "in_progress", attempt_id=rec.in_flight_attempt_id)
        if trigger == "operator":
            return None
        last = rec.last_attempt_finished_at
        if trigger == "donor" and last and last + self.config.donor_cooldown > now:
            return self._outcome(rec, "cooldown", attempt_id=rec.last_attempt_id)
        if trigger == "sweep":
            if rec.auto_paused:
                return self._outcome(rec, "paused", attempt_id=rec.last_attempt_id)
            if rec.next_check_after and now < rec.next_check_after:
                return self._outcome(rec, "not_due", attempt_id=rec.last_attempt_id)
        return None

    @staticmethod
    def _request(intent: IntentRecord, rec: VerificationRecord) -> ReaderRequest:
        prior = None
        if rec.seen_identity is not None:
            txid, pool, index = rec.seen_identity
            prior = PriorObservation(txid, pool, index, rec.seen_mined_height)
        return ReaderRequest(
            reference_memo=reference_memo(intent.reference),
            amount_zat=intent.amount_zat,
            expires_at=intent.expires_at,
            created_height=intent.created_height,
            prior=prior,
        )

    def _finish_failure(self, rec, attempt, code: str, now, *, update_record: bool = True) -> Outcome:
        attempt.finished_at, attempt.reason, attempt.retry = now, code, SERVICE_CODES[code]
        attempt.outcome = {
            "result_invalid": "result_invalid",
            "schema_version_unexpected": "result_invalid",
            "intent_created_height_unknown": "not_attempted",
            "intent_created_height_unusable": "not_attempted",
        }.get(code, "reader_error")
        if update_record:
            self._pace(rec, attempt.retry, now, failure=True)
            rec.last_attempt_id, rec.last_attempt_finished_at = attempt.attempt_id, now
        return self._outcome(rec, attempt.outcome, attempt.reason, attempt.retry, attempt.attempt_id)

    def _apply(self, st, intent, rec, attempt, result: VerificationResult, now, current: bool) -> Outcome:
        attempt.finished_at = now
        attempt.status, attempt.reason, attempt.retry = result.status.value, result.reason, result.retry
        attempt.output_identity = result.output_identity
        attempt.result = result
        stale = (
            not current
            or rec.version != attempt.base_version
            or (rec.last_result_at is not None and result.verified_at < rec.last_result_at)
        )
        if stale:
            attempt.outcome = "stale_discarded"
            return self._outcome(rec, "stale_discarded", result.reason, result.retry, attempt.attempt_id)

        decision = decide(
            rec.state,
            result,
            seen=rec.seen_identity,
            intent_expired=now > intent.expires_at,
            claimed_by_other=st.claimed_by_other(result.output_identity, rec.intent_id),
        )
        check_transition(rec.state, decision.new_state, Actor.VERIFIER)
        if decision.claim is not None and not st.claim(decision.claim, rec.intent_id):
            raise AssertionError("claim checked under the same lock")  # unreachable

        old = rec.state
        rec.last_result, rec.last_result_at = result, result.verified_at
        if decision.observe is not None:
            rec.seen_identity = decision.observe
            rec.seen_mined_height = result.mined_height
        if decision.changes(old):
            rec.state = decision.new_state
            rec.review_reason = decision.review_reason
            if decision.new_state is VState.CONFIRMED:
                rec.confirmation_method, rec.claimed_identity = "wallet_verified", decision.claim
            attempt.transition = (old.value, rec.state.value)
            st.audit.append(
                AuditEntry(now, Actor.VERIFIER.value, "verification.transition", rec.intent_id,
                           old.value, rec.state.value, decision.review_reason or result.reason)
            )
        rec.version += 1
        attempt.outcome = "applied" if decision.changes(old) else "no_change"
        self._pace(rec, result.retry, now, failure=result.status is VerifierStatus.ERROR)
        rec.last_attempt_id, rec.last_attempt_finished_at = attempt.attempt_id, now
        return self._outcome(rec, attempt.outcome, result.reason, result.retry, attempt.attempt_id)

    def _pace(self, rec: VerificationRecord, retry: Retry, now: datetime, *, failure: bool) -> None:
        """Schedule the next automatic check. Failures that may clear up (`later`) back off
        exponentially; normal polling outcomes (`pending`, `not_found`) use the base interval."""
        if retry is Retry.LATER and not failure:
            rec.consecutive_retryable = 0
            rec.next_check_after = now + self.config.retry_base
            rec.auto_paused = False
        elif retry is Retry.LATER:
            rec.consecutive_retryable += 1
            delay = self.config.retry_base * (2 ** min(rec.consecutive_retryable - 1, 16))
            rec.next_check_after = now + min(delay, self.config.retry_cap)
            rec.auto_paused = False
        else:
            rec.consecutive_retryable = 0
            rec.next_check_after = None
            rec.auto_paused = retry in (Retry.FIX_INPUT, Retry.OPERATOR)

    # -- clock expiry ----------------------------------------------------------------------

    def expire_if_due(self, intent_id: str) -> Outcome:
        """awaiting_payment -> expired once the wall clock passes the intent's expiry. A payment
        arriving later is moved to review by the next result, never confirmed."""
        if not self.config.enabled:
            raise VerificationDisabled()
        require_durable_store(self.store)
        intent = self.intents.get(intent_id)
        if intent is None:
            raise IntentNotFound()
        now = self.clock()
        with self.store.transaction() as st:
            rec = st.records.setdefault(intent_id, VerificationRecord(intent_id, VState.AWAITING_PAYMENT))
            if rec.state is VState.AWAITING_PAYMENT and now > intent.expires_at:
                check_transition(rec.state, VState.EXPIRED, Actor.CLOCK)
                rec.state, rec.version = VState.EXPIRED, rec.version + 1
                st.audit.append(AuditEntry(now, Actor.CLOCK.value, "verification.transition", intent_id,
                                           "awaiting_payment", "expired", "intent_expired"))
                return self._outcome(rec, "applied", "intent_expired")
            return self._outcome(rec, "no_change")

    # -- operator review -------------------------------------------------------------------

    def resolve_review(self, intent_id: str, *, accept: bool, expected_version: int, idempotency_key: str) -> Outcome:
        if not self.config.enabled:
            raise VerificationDisabled()
        require_durable_store(self.store)
        if type(accept) is not bool or type(expected_version) is not int:
            raise ValueError("invalid operator decision")
        problem = idempotency_key_problem(idempotency_key)
        if problem is not None:
            raise IdempotencyKeyInvalid(problem)
        params = (intent_id, accept, expected_version)
        now = self.clock()
        with self.store.transaction() as st:
            seen = st.idempotency.get(idempotency_key)
            if seen is not None:
                if seen[0] != params:
                    raise IdempotencyConflict()
                return seen[1]
            rec = st.records.get(intent_id)
            if rec is None:
                raise IntentNotFound()
            if rec.state is not VState.REVIEW:
                raise NotInReview()
            if rec.version != expected_version:
                raise VersionConflict()
            target = VState.CONFIRMED if accept else VState.EXPIRED
            check_transition(rec.state, target, Actor.OPERATOR)
            if accept:
                # Both refusals happen before any write: no claim, no event, and the idempotency
                # key is not consumed, so the operator can still decline with it.
                if not acceptable_identity(rec):
                    raise OutputIdentityRequired()
                if getattr(self.store, "supports_operator_acceptance", False) is not True:
                    raise OutputClaimsUnavailable()
                if not st.claim(rec.seen_identity, intent_id):
                    raise OutputAlreadyClaimed()
                rec.claimed_identity = rec.seen_identity
                rec.confirmation_method = "operator_reviewed"
            # Claims are never released automatically: a declined payment's output stays
            # attached to this intent so no other intent can claim it without an operator.
            rec.state, rec.version = target, rec.version + 1
            reason = rec.review_reason
            st.audit.append(AuditEntry(now, Actor.OPERATOR.value, "verification.review_resolved", intent_id,
                                       "review", target.value, reason))
            out = self._outcome(rec, "operator_resolved", reason)
            st.idempotency[idempotency_key] = (params, out)
            return out

    @staticmethod
    def _outcome(rec, outcome, reason=None, retry=None, attempt_id=None) -> Outcome:
        return Outcome(rec.intent_id, rec.state, rec.version, outcome, reason, retry, attempt_id)
