"""Where the verification service gets intent facts from.

The service never takes verification parameters from a request: reference, amount, expiry and
creation height come from persisted intent data through an `IntentSource`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy.orm import Session, sessionmaker

# The only payment mode the service will verify. No API path can create it in E1
# (`DonationIntentIn.mode` still accepts only `simulated | testnet_manual`), so no real or
# legacy intent is ever eligible for automatic verification in this phase.
WALLET_VERIFIED_MODE = "testnet_wallet_verified"

# Must equal the memo text the ZIP-321 URI carries (adapters.TestnetManualAdapter). The verifier
# matches memos exactly; the bare reference alone would never match.
MEMO_PREFIX = "VEILCARE testnet ref "


def reference_memo(reference: str) -> str:
    return MEMO_PREFIX + reference


@dataclass(frozen=True)
class IntentRecord:
    intent_id: str
    mode: str
    reference: str
    amount_zat: int
    expires_at: datetime
    created_height: int | None  # chain height at creation; not stored by VEILCARE yet (E2)

    @property
    def eligible(self) -> bool:
        return self.mode == WALLET_VERIFIED_MODE


class IntentSource(Protocol):
    def get(self, intent_id: str) -> IntentRecord | None: ...


class InMemoryIntentSource:
    """Synthetic intents for tests."""

    def __init__(self, intents: list[IntentRecord] | None = None):
        self._by_id = {i.intent_id: i for i in intents or []}

    def add(self, intent: IntentRecord) -> None:
        self._by_id[intent.intent_id] = intent

    def get(self, intent_id: str) -> IntentRecord | None:
        return self._by_id.get(intent_id)


class SqlIntentSource:
    """Read-only view of `donation_intents`. Writes nothing. `created_height` is always None
    because the current schema has no such column (E2)."""

    def __init__(self, session_factory: sessionmaker[Session]):
        self._sf = session_factory

    def get(self, intent_id: str) -> IntentRecord | None:
        from ...models import DonationIntent

        with self._sf() as db:
            row = db.get(DonationIntent, intent_id)
            if row is None:
                return None
            expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=UTC)
            return IntentRecord(
                intent_id=row.id,
                mode=row.mode,
                reference=row.reference,
                amount_zat=row.amount_zat,
                expires_at=expires,
                created_height=None,
            )


def utcnow() -> datetime:
    return datetime.now(UTC)
