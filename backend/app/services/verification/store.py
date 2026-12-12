"""Verification state storage. E1 provides an IN-MEMORY store only.

NOT PERSISTENT. Everything here is lost when the process exits. It exists so the state machine,
idempotency and output-claim rules can be built and tested without changing the database schema
(schema changes are Phase E2). It must not be used to confirm real donations.

All reads and writes happen inside `store.transaction()`, which serialises them with one lock.
That is the in-memory stand-in for the compare-and-set and unique constraints E2 must provide
in SQL (see docs/architecture/E1_VERIFICATION_SERVICE.md).
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime

from .contract import OutputIdentity, Retry, VerificationResult
from .state import VState


@dataclass
class VerificationRecord:
    intent_id: str
    state: VState
    version: int = 0
    seen_identity: OutputIdentity | None = None
    seen_mined_height: int | None = None
    claimed_identity: OutputIdentity | None = None
    confirmation_method: str | None = None  # wallet_verified | operator_reviewed
    review_reason: str | None = None
    last_result: VerificationResult | None = None
    last_result_at: datetime | None = None  # verified_at of the newest applied result
    consecutive_retryable: int = 0
    next_check_after: datetime | None = None
    in_flight_attempt_id: str | None = None
    in_flight_since: datetime | None = None
    last_attempt_id: str | None = None
    last_attempt_finished_at: datetime | None = None
    auto_paused: bool = False  # set by fix_input / operator-class outcomes; sweeps skip it


@dataclass
class Attempt:
    attempt_id: str
    intent_id: str
    trigger: str  # donor | operator | sweep
    started_at: datetime
    base_version: int
    finished_at: datetime | None = None
    # applied | no_change | stale_discarded | reader_error | result_invalid | not_attempted
    outcome: str | None = None
    status: str | None = None  # verifier status, when a valid result arrived
    reason: str | None = None  # verifier or service reason code
    retry: Retry | None = None
    transition: tuple[str, str] | None = None
    output_identity: OutputIdentity | None = None


@dataclass(frozen=True)
class AuditEntry:
    """Contains only codes and ids. No memo, reference, txid, account or path."""

    at: datetime
    actor: str
    action: str
    intent_id: str
    from_state: str
    to_state: str
    reason: str | None


@dataclass
class InMemoryVerificationStore:
    records: dict[str, VerificationRecord] = field(default_factory=dict)
    attempts: dict[str, Attempt] = field(default_factory=dict)
    claims: dict[OutputIdentity, str] = field(default_factory=dict)  # identity -> intent_id
    audit: list[AuditEntry] = field(default_factory=list)
    idempotency: dict[str, tuple[tuple, object]] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    persistent = False  # stated explicitly so no caller can mistake this for durable storage

    @contextmanager
    def transaction(self) -> Iterator[InMemoryVerificationStore]:
        with self._lock:
            yield self

    def claim(self, identity: OutputIdentity, intent_id: str) -> bool:
        """Claim `identity` for `intent_id`. False if another intent holds it. Call inside a
        transaction."""
        holder = self.claims.get(identity)
        if holder is not None and holder != intent_id:
            return False
        self.claims[identity] = intent_id
        return True

    def claimed_by_other(self, identity: OutputIdentity | None, intent_id: str) -> bool:
        if identity is None:
            return False
        holder = self.claims.get(identity)
        return holder is not None and holder != intent_id
