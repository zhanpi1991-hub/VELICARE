"""Where the verification service gets intent facts from.

The service never takes verification parameters from a request: reference, amount, expiry and
creation height come from persisted intent data through an `IntentSource`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .contract import MAX_BLOCK_HEIGHT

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
    # Lower bound for the payment's mined height (the replay guard): the tip observed at creation
    # minus CREATED_HEIGHT_MARGIN, stored once in donation_verifications.created_height. None means
    # unknown; the service then never calls a reader. Passed through as stored, so the service can
    # refuse a corrupt value rather than have it "fixed" here.
    created_height: int | None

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
    """Read-only view of a donation intent and its persisted creation height. Writes nothing.

    `created_height` lives in `donation_verifications.created_height` (E2.2, migration 0002), not in
    `donation_intents`. It is read through a LEFT JOIN on the intent id: no verification row, or a
    NULL column, gives None (fail closed: the service records `intent_created_height_unknown` and
    calls no reader). The value is returned exactly as stored; the creation-height margin was
    applied once when it was recorded and is never applied again here. A value that is not a valid
    height is passed through unchanged so the service refuses it (`intent_created_height_unusable`)."""

    def __init__(self, session_factory: sessionmaker[Session]):
        self._sf = session_factory

    def get(self, intent_id: str) -> IntentRecord | None:
        from ...models import DonationIntent, DonationVerification

        query = (
            select(DonationIntent, DonationVerification.created_height)
            .outerjoin(DonationVerification, DonationVerification.intent_id == DonationIntent.id)
            .where(DonationIntent.id == intent_id)
        )
        with self._sf() as db:
            found = db.execute(query).first()
            if found is None:
                return None
            row, created_height = found
            expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=UTC)
            return IntentRecord(
                intent_id=row.id,
                mode=row.mode,
                reference=row.reference,
                amount_zat=row.amount_zat,
                expires_at=expires,
                created_height=created_height,
            )


# --- creation height (decision Q6) ----------------------------------------------------------------

# Blocks subtracted from the observed chain tip when an intent's creation height is recorded, so a
# tip observed slightly ahead of the wallet's view cannot send a genuine payment to review. Applied
# exactly once, at recording time. To be calibrated in E5.
CREATED_HEIGHT_MARGIN = 10


def created_height_for_tip(observed_tip_height: int, *, margin: int = CREATED_HEIGHT_MARGIN) -> int:
    """The creation height to record for an intent issued when the chain tip was
    `observed_tip_height`: the tip minus the margin, never below 1."""
    if type(observed_tip_height) is not int or not 1 <= observed_tip_height <= MAX_BLOCK_HEIGHT:
        raise ValueError("observed tip height must be an integer block height")
    if type(margin) is not int or margin < 0:
        raise ValueError("margin must be a non-negative integer")
    return max(1, observed_tip_height - margin)


def register_wallet_verified_intent(db: Session, intent_id: str, *, observed_tip_height: int,
                                    now: datetime) -> int:
    """TEST ONLY forerunner of the E4 creation path; no route calls it. Records the creation height
    of an existing `testnet_wallet_verified` intent by inserting its verification row, applying
    the margin once. Never updates: a second call for the same intent fails, and the database
    trigger `tg_dv_created_height_fixed` refuses any later change. The caller commits."""
    from ...models import DonationIntent, DonationVerification

    intent = db.get(DonationIntent, intent_id)
    if intent is None or intent.mode != WALLET_VERIFIED_MODE:
        raise ValueError("only an existing wallet-verified intent can be registered")
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if db.get(DonationVerification, intent_id) is not None:
        raise ValueError("creation height already recorded; it never changes")
    height = created_height_for_tip(observed_tip_height)
    db.add(DonationVerification(intent_id=intent_id, state="awaiting_payment", created_height=height,
                                created_at=now, updated_at=now))
    db.flush()
    return height


def utcnow() -> datetime:
    return datetime.now(UTC)
