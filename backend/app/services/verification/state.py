"""Donation verification state machine (pure functions, no I/O).

States are VEILCARE's, not the verifier's. The verifier reports one of five statuses; this module
decides what that means for a donation intent. Rules (E1 brief):

1. Only a `confirmed` result authorizes an automatic confirmation.
2. `rejected` never becomes `confirmed` automatically; it goes to operator review.
3. `error` belongs to the attempt. It changes the intent only when it reports that a payment seen
   earlier has changed (reorg codes).
4. `not_found` is never a permanent failure.
5. An expired intent is never confirmed automatically, even if a payment arrives late.
6. A confirmed payment that disappears or changes is moved to review, never left as confirmed.
7. An output identity can be claimed by at most one intent (enforced by the caller with
   `claimed_by_other`).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from .contract import REORG_ERROR_CODES, OutputIdentity, VerificationResult, VerifierStatus


class VState(enum.Enum):
    AWAITING_PAYMENT = "awaiting_payment"
    PENDING = "pending"
    REVIEW = "review"
    CONFIRMED = "confirmed"
    EXPIRED = "expired"


class Actor(enum.Enum):
    VERIFIER = "verifier"  # the backend verification service applying a reader result
    CLOCK = "clock"  # wall-clock expiry
    OPERATOR = "operator"


A, P, R, C, X = VState.AWAITING_PAYMENT, VState.PENDING, VState.REVIEW, VState.CONFIRMED, VState.EXPIRED

# Every permitted state change. Anything else is refused by `check_transition`.
ALLOWED: frozenset[tuple[VState, VState, Actor]] = frozenset(
    {
        (A, P, Actor.VERIFIER),
        (A, C, Actor.VERIFIER),
        (A, R, Actor.VERIFIER),
        (A, X, Actor.VERIFIER),
        (A, X, Actor.CLOCK),
        (P, C, Actor.VERIFIER),
        (P, R, Actor.VERIFIER),
        (X, R, Actor.VERIFIER),
        (C, R, Actor.VERIFIER),
        (R, C, Actor.OPERATOR),
        (R, X, Actor.OPERATOR),
    }
)


class InvalidTransition(Exception):
    def __init__(self, src: VState, dst: VState, actor: Actor):
        super().__init__(f"{src.value} -> {dst.value} by {actor.value} is not allowed")
        self.src, self.dst, self.actor = src, dst, actor


def check_transition(src: VState, dst: VState, actor: Actor) -> None:
    if src is dst:
        return
    if (src, dst, actor) not in ALLOWED:
        raise InvalidTransition(src, dst, actor)


# Review reasons set by VEILCARE (verifier `rejected` reasons are used as they are).
REVIEW_LATE_PAYMENT = "late_payment_after_expiry"
REVIEW_OUTPUT_CLAIMED = "output_already_claimed"
REVIEW_PAYMENT_MOVED = "payment_identity_changed"
REVIEW_PENDING_MISSING = "pending_payment_missing"
REVIEW_PENDING_REORG = "pending_payment_reorg"
REVIEW_CONFIRMED_MISSING = "confirmed_payment_missing"
REVIEW_CONFIRMED_MOVED = "confirmed_payment_moved"
REVIEW_CONFIRMED_NOT_FINAL = "confirmed_payment_not_final"
REVIEW_CONFIRMED_REJECTED = "confirmed_payment_rejected"
REVIEW_CONFIRMED_REORG = "confirmed_payment_reorg"


@dataclass(frozen=True)
class Decision:
    new_state: VState
    review_reason: str | None = None
    observe: OutputIdentity | None = None  # identity to remember as "seen"
    claim: OutputIdentity | None = None  # identity to claim exclusively (confirmations only)

    def changes(self, state: VState) -> bool:
        return self.new_state is not state


def decide(
    state: VState,
    result: VerificationResult,
    *,
    seen: OutputIdentity | None,
    intent_expired: bool,
    claimed_by_other: bool,
) -> Decision:
    """What a verifier result means for an intent in `state`.

    `seen`: the identity recorded by an earlier result (pending or confirmed), if any.
    `intent_expired`: wall clock is past the intent's expiry.
    `claimed_by_other`: the result's identity is already claimed by a different intent.
    """
    s = result.status
    ident = result.output_identity
    candidate = s in (VerifierStatus.PENDING, VerifierStatus.CONFIRMED, VerifierStatus.REJECTED)

    if state is R:
        return Decision(R)  # the operator owns review; results are only recorded

    if state is C:
        if s is VerifierStatus.CONFIRMED and ident == seen:
            return Decision(C)
        if s is VerifierStatus.ERROR and result.reason not in REORG_ERROR_CODES:
            return Decision(C)  # transient trouble reading the wallet does not unconfirm
        reason = {
            VerifierStatus.NOT_FOUND: REVIEW_CONFIRMED_MISSING,
            VerifierStatus.CONFIRMED: REVIEW_CONFIRMED_MOVED,
            VerifierStatus.PENDING: REVIEW_CONFIRMED_NOT_FINAL,
            VerifierStatus.REJECTED: REVIEW_CONFIRMED_REJECTED,
            VerifierStatus.ERROR: REVIEW_CONFIRMED_REORG,
        }[s]
        return Decision(R, reason, observe=ident or None)

    if state is X:
        if candidate:
            return Decision(R, REVIEW_LATE_PAYMENT, observe=ident)
        return Decision(X)

    # AWAITING_PAYMENT or PENDING
    if state is A and intent_expired:
        if candidate:
            return Decision(R, REVIEW_LATE_PAYMENT, observe=ident)
        return Decision(X)

    if state is P and seen is not None and ident is not None and ident != seen:
        return Decision(R, REVIEW_PAYMENT_MOVED, observe=ident)

    if s is VerifierStatus.CONFIRMED:
        if claimed_by_other:
            return Decision(R, REVIEW_OUTPUT_CLAIMED, observe=ident)
        return Decision(C, observe=ident, claim=ident)
    if s is VerifierStatus.PENDING:
        return Decision(P, observe=ident)
    if s is VerifierStatus.REJECTED:
        return Decision(R, result.reason, observe=ident)
    if s is VerifierStatus.NOT_FOUND:
        if state is P:
            return Decision(R, REVIEW_PENDING_MISSING)
        if result.reason == "intent_expired_unpaid":
            return Decision(X)
        return Decision(state)
    # ERROR
    if state is P and result.reason in REORG_ERROR_CODES:
        return Decision(R, REVIEW_PENDING_REORG)
    return Decision(state)
