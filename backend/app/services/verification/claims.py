"""Output-claim registries for the SQL verification store (Phase E2.2).

An output identity (txid, output_pool, output_index) may count for at most one intent. In E2.2
there is NO persistent claim storage: that is Phase E2.3 (`verification_output_claims`, claimed in
the same SQL transaction as the state change).

`InMemoryClaimRegistry` exists only so the E1 behaviour tests can run against the SQL store. It
is NOT persistent: claims vanish on restart while the verification state survives, so a store
using it could later count one payment twice. Therefore:
* `persistent` is False, and `SqlVerificationStore` refuses it unless the caller passes
  `allow_volatile_claims=True` (tests only; nothing under `app/` does);
* a store using it never allows operator acceptance (see `SqlVerificationStore`).
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol

from .contract import OutputIdentity


class ClaimSession(Protocol):
    def claim(self, identity: OutputIdentity, intent_id: str) -> bool: ...
    def claimed_by_other(self, identity: OutputIdentity | None, intent_id: str) -> bool: ...


class ClaimRegistry(Protocol):
    persistent: bool

    def session(self) -> contextmanager: ...
    def snapshot(self) -> dict[OutputIdentity, str]: ...


class _StagedClaims:
    def __init__(self, committed: dict[OutputIdentity, str]):
        self._committed = committed
        self.staged: dict[OutputIdentity, str] = {}

    def _holder(self, identity: OutputIdentity) -> str | None:
        return self.staged.get(identity, self._committed.get(identity))

    def claim(self, identity: OutputIdentity, intent_id: str) -> bool:
        holder = self._holder(identity)
        if holder is not None and holder != intent_id:
            return False
        self.staged[identity] = intent_id
        return True

    def claimed_by_other(self, identity: OutputIdentity | None, intent_id: str) -> bool:
        if identity is None:
            return False
        holder = self._holder(identity)
        return holder is not None and holder != intent_id


class InMemoryClaimRegistry:
    """TEST ONLY. Not persistent. Claims made inside a store transaction are staged and become
    visible only when that transaction has committed; on rollback they are discarded."""

    persistent = False

    def __init__(self) -> None:
        self._claims: dict[OutputIdentity, str] = {}
        self._lock = threading.RLock()

    @contextmanager
    def session(self) -> Iterator[_StagedClaims]:
        """Hold the registry lock for one store transaction. The store enters this AFTER its
        `BEGIN IMMEDIATE` succeeded and calls `publish` after `COMMIT`, so the lock order is
        always database first, registry second (no deadlock), and no other transaction can see
        a claim of a transaction that has not committed."""
        with self._lock:
            yield _StagedClaims(self._claims)

    def publish(self, staged: _StagedClaims) -> None:
        with self._lock:
            self._claims.update(staged.staged)

    def snapshot(self) -> dict[OutputIdentity, str]:
        with self._lock:
            return dict(self._claims)
