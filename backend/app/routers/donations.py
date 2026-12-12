from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Campaign, DonationIntent
from ..schemas import (
    AddressCheckIn,
    AddressCheckOut,
    DonationIntentCreated,
    DonationIntentIn,
    DonationIntentOut,
    OperatorConfirmIn,
    ReceiptVerifyIn,
    ReceiptVerifyOut,
)
from ..services import audit
from ..services.verification.intents import WALLET_VERIFIED_MODE
from ..services.zcash.adapters import PaymentUnavailable, get_adapter
from ..services.zcash.address import inspect_address

router = APIRouter(prefix="/api", tags=["donations"])


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _aware(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=UTC) if dt and dt.tzinfo is None else dt


def _out(i: DonationIntent) -> dict:
    return {
        "id": i.id, "campaign_id": i.campaign_id, "amount_zat": i.amount_zat, "network": i.network,
        "mode": i.mode, "simulated": i.mode == "simulated", "recipient_address": i.recipient_address,
        "payment_uri": i.payment_uri, "reference": i.reference, "status": i.status,
        "created_at": _aware(i.created_at), "expires_at": _aware(i.expires_at), "confirmed_at": _aware(i.confirmed_at),
        "txid": i.txid, "confirmation_method": i.confirmation_method,
    }


def _expire_if_needed(db: Session, intent: DonationIntent) -> None:
    # E2.2 (U7, design 5.8): a wallet-verified intent is expired only by the verification service,
    # which owns its state in donation_verifications. This legacy path never touches it.
    if intent.mode == WALLET_VERIFIED_MODE:
        return
    if intent.status == "awaiting_payment" and _aware(intent.expires_at) < datetime.now(UTC):
        # Conditional update: if another request confirmed (or expired) the intent after it was
        # loaded, nothing is overwritten and no event is written. The mode is rechecked too.
        changed = db.execute(
            update(DonationIntent)
            .where(DonationIntent.id == intent.id, DonationIntent.status == "awaiting_payment",
                   DonationIntent.mode != WALLET_VERIFIED_MODE)
            .values(status="expired")
            .execution_options(synchronize_session=False)
        ).rowcount
        if changed == 1:
            audit.record(db, actor="system", action="donation.expired", subject_type="donation_intent",
                         subject_id=intent.id)
        db.commit()
        db.refresh(intent)


@router.get("/payments/config")
def payment_config(request: Request):
    s = request.app.state.settings
    info = inspect_address(s.testnet_receive_address) if s.testnet_receive_address else None
    testnet_ready = bool(info and info.valid and info.network == "testnet")
    return {
        "network": "testnet",
        "simulation_enabled": s.allow_simulation,
        "testnet_enabled": testnet_ready,
        "testnet_blocker": None if testnet_ready else (
            "VEILCARE_TESTNET_RECEIVE_ADDRESS is not set" if not s.testnet_receive_address
            else f"configured address rejected: {info.reason if info and not info.valid else 'not a testnet address'}"
        ),
        "confirmation_method": "operator_attested",
    }


@router.post("/payments/check-address", response_model=AddressCheckOut)
def check_address(body: AddressCheckIn):
    info = inspect_address(body.address)
    return AddressCheckOut(valid=info.valid, network=info.network, kind=info.kind, reason=info.reason)


@router.post("/donations/intents", response_model=DonationIntentCreated, status_code=201)
def create_intent(body: DonationIntentIn, request: Request, db: Session = Depends(get_db)):
    campaign = db.get(Campaign, body.campaign_id)
    if not campaign:
        raise HTTPException(404, "campaign not found")
    if not campaign.accepts_veilcare_donations:
        raise HTTPException(
            409,
            "This listing does not accept donations through VEILCARE. Please donate via the organization's official website.",
        )
    if body.mode == "simulated" and campaign.listing_type != "demonstration":
        raise HTTPException(409, "simulated donations are only allowed on demonstration campaigns")
    settings = request.app.state.settings
    try:
        adapter = get_adapter(body.mode, settings)
    except PaymentUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc

    reference = secrets.token_hex(6).upper()
    receipt_token = secrets.token_urlsafe(24)
    req = adapter.create_request(amount_zat=body.amount_zat, reference=reference, campaign_title=campaign.title)
    now = datetime.now(UTC).replace(microsecond=0)
    intent = DonationIntent(
        id=str(uuid.uuid4()), campaign_id=campaign.id, amount_zat=body.amount_zat, network=req.network,
        mode=req.mode, recipient_address=req.recipient_address, reference=reference, payment_uri=req.payment_uri,
        status="awaiting_payment", created_at=now,
        expires_at=now + timedelta(minutes=settings.payment_intent_ttl_minutes),
        receipt_token_hash=_hash_token(receipt_token),
    )
    db.add(intent)
    audit.record(db, actor="anonymous", action="donation.intent_created", subject_type="donation_intent",
                 subject_id=intent.id, detail=f"campaign={campaign.id} mode={req.mode} amount_zat={body.amount_zat}")
    db.commit()
    return {**_out(intent), "receipt_token": receipt_token}


@router.get("/donations/intents/{intent_id}", response_model=DonationIntentOut)
def get_intent(intent_id: str, db: Session = Depends(get_db)):
    intent = db.get(DonationIntent, intent_id)
    if not intent:
        raise HTTPException(404, "donation intent not found")
    _expire_if_needed(db, intent)
    return _out(intent)


@router.post("/donations/intents/{intent_id}/simulate-confirmation", response_model=DonationIntentOut)
def simulate_confirmation(intent_id: str, db: Session = Depends(get_db)):
    intent = db.get(DonationIntent, intent_id)
    if not intent:
        raise HTTPException(404, "donation intent not found")
    if intent.mode != "simulated":
        raise HTTPException(409, "only simulated intents can be confirmed by simulation")
    _expire_if_needed(db, intent)
    if intent.status != "awaiting_payment":
        raise HTTPException(409, f"intent is {intent.status}")
    intent.status = "confirmed"
    intent.confirmed_at = datetime.now(UTC).replace(microsecond=0)
    intent.confirmation_method = "simulation"
    audit.record(db, actor="anonymous", action="donation.simulated_confirmed", subject_type="donation_intent",
                 subject_id=intent.id, detail="SIMULATED - no funds moved")
    db.commit()
    return _out(intent)


@router.post("/operator/donations/{intent_id}/confirm", response_model=DonationIntentOut)
def operator_confirm(
    intent_id: str, body: OperatorConfirmIn, request: Request,
    db: Session = Depends(get_db), authorization: str | None = Header(None),
):
    expected = request.app.state.settings.operator_token
    supplied = (authorization or "").removeprefix("Bearer ").strip()
    if not expected or not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(401, "operator token required")
    intent = db.get(DonationIntent, intent_id)
    if not intent:
        raise HTTPException(404, "donation intent not found")
    if intent.mode != "testnet_manual":
        raise HTTPException(409, "only testnet intents can be operator-confirmed")
    if intent.status == "confirmed":
        raise HTTPException(409, "already confirmed")
    if db.scalars(select(DonationIntent).where(DonationIntent.txid == body.txid.lower())).first():
        raise HTTPException(409, "txid already used for another intent")
    intent.status = "confirmed"
    intent.txid = body.txid.lower()
    intent.confirmed_at = datetime.now(UTC).replace(microsecond=0)
    intent.confirmation_method = "operator_attested"
    audit.record(db, actor="operator", action="donation.testnet_confirmed", subject_type="donation_intent",
                 subject_id=intent.id, detail=f"txid={intent.txid}")
    db.commit()
    return _out(intent)


@router.post("/receipts/verify", response_model=ReceiptVerifyOut)
def verify_receipt(body: ReceiptVerifyIn, db: Session = Depends(get_db)):
    intent = db.scalars(select(DonationIntent).where(DonationIntent.receipt_token_hash == _hash_token(body.receipt_token))).first()
    if not intent:
        return ReceiptVerifyOut(valid=False)
    _expire_if_needed(db, intent)
    campaign = db.get(Campaign, intent.campaign_id)
    return ReceiptVerifyOut(
        valid=True, campaign_title=campaign.title if campaign else None, amount_zat=intent.amount_zat,
        status=intent.status, simulated=intent.mode == "simulated", network=intent.network,
        confirmed_at=_aware(intent.confirmed_at), txid=intent.txid,
    )
