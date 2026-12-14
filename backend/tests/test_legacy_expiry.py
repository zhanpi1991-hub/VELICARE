"""Legacy lazy expiry (`routers/donations.py::_expire_if_needed`) after E2.2 (decision U7).

* Legacy intents (`simulated`, `testnet_manual`) still expire exactly as before.
* `testnet_wallet_verified` intents are never expired by the legacy path, whatever their
  verification state; their state belongs to `donation_verifications` and is not touched.
* The expiry is a conditional update: a concurrent confirmation or expiry is never overwritten.

Temporary synthetic database per test (the `client` fixture); no wallet, key, address or network."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_factory
from app.models import AuditEvent, DonationIntent, DonationVerification
from app.routers.donations import _expire_if_needed
from app.services.verification.intents import WALLET_VERIFIED_MODE
from tests.verification_sql import confirm_through_claim

PAST = datetime.now(UTC) - timedelta(hours=2)
FUTURE = datetime.now(UTC) + timedelta(hours=2)


def create(client, mode="testnet_manual", campaign="demo-steppe-water"):
    r = client.post("/api/donations/intents", json={"campaign_id": campaign, "amount_zat": 1000, "mode": mode})
    assert r.status_code == 201, r.text
    return r.json()


def set_expiry(iid, when):
    with session_factory()() as db:
        db.get(DonationIntent, iid).expires_at = when
        db.commit()


def expired_events(iid):
    with session_factory()() as db:
        return db.scalars(select(AuditEvent).where(AuditEvent.action == "donation.expired",
                                                   AuditEvent.subject_id == iid)).all()


def db_path(client) -> Path:
    return Path(client.app.state.settings.database_url.removeprefix("sqlite:///"))


def wallet_intent(client, *, state: str | None, expires=PAST):
    """A synthetic wallet-verified intent. No API path can create one, so it is cloned from a
    testnet_manual intent and its mode changed directly in the temporary database."""
    base = create(client)
    with session_factory()() as db:
        row = db.get(DonationIntent, base["id"])
        row.mode, row.expires_at = WALLET_VERIFIED_MODE, expires
        if state is not None:
            extra = {"review_reason": "underpaid"} if state == "review" else {}
            # Since 0003 a record cannot be created confirmed: it is created pending and confirmed
            # through a claim, exactly as the verifier does (synthetic output, see confirm_through_claim).
            db.add(DonationVerification(intent_id=row.id, state="pending" if state == "confirmed" else state,
                                        created_height=4_800_000, created_at=datetime.now(UTC),
                                        updated_at=datetime.now(UTC), **extra))
            db.flush()
            if state == "confirmed":
                confirm_through_claim(db.connection().exec_driver_sql, row.id, txid="7c" * 32)
        db.commit()
    return base


def verification_row(client, iid):
    conn = sqlite3.connect(f"file:{db_path(client).as_posix()}?mode=ro", uri=True)
    try:
        return conn.execute("SELECT * FROM donation_verifications WHERE intent_id = ?", (iid,)).fetchall()
    finally:
        conn.close()


# --- legacy intents keep their behaviour ----------------------------------------------------------


@pytest.mark.parametrize("mode, campaign", [("testnet_manual", "demo-steppe-water"), ("simulated", "demo-flood-kits")])
def test_overdue_legacy_intent_expires_once(client, mode, campaign):
    intent = create(client, mode, campaign)
    set_expiry(intent["id"], PAST)
    assert client.get(f"/api/donations/intents/{intent['id']}").json()["status"] == "expired"
    assert client.get(f"/api/donations/intents/{intent['id']}").json()["status"] == "expired"
    assert len(expired_events(intent["id"])) == 1


def test_legacy_intent_before_expiry_is_untouched(client):
    intent = create(client)
    set_expiry(intent["id"], FUTURE)
    assert client.get(f"/api/donations/intents/{intent['id']}").json()["status"] == "awaiting_payment"
    assert expired_events(intent["id"]) == []


def test_receipt_check_still_expires_legacy_intents(client):
    intent = create(client)
    set_expiry(intent["id"], PAST)
    rec = client.post("/api/receipts/verify", json={"receipt_token": intent["receipt_token"]}).json()
    assert rec["valid"] and rec["status"] == "expired"


def test_confirmed_legacy_intent_is_never_expired(client):
    intent = create(client)
    with session_factory()() as db:
        row = db.get(DonationIntent, intent["id"])
        row.status, row.expires_at = "confirmed", PAST
        db.commit()
    assert client.get(f"/api/donations/intents/{intent['id']}").json()["status"] == "confirmed"
    assert expired_events(intent["id"]) == []


# --- wallet-verified intents are never expired by the legacy path ---------------------------------


@pytest.mark.parametrize("state", [None, "awaiting_payment", "pending", "review", "confirmed", "expired"])
def test_wallet_verified_intent_is_never_legacy_expired(client, state):
    intent = wallet_intent(client, state=state)
    before = verification_row(client, intent["id"])
    got = client.get(f"/api/donations/intents/{intent['id']}").json()
    rec = client.post("/api/receipts/verify", json={"receipt_token": intent["receipt_token"]}).json()
    assert got["status"] == "awaiting_payment" and rec["status"] == "awaiting_payment"
    assert expired_events(intent["id"]) == []
    assert verification_row(client, intent["id"]) == before  # verification state not touched


def test_wallet_verified_intent_guard_holds_when_called_directly(client):
    intent = wallet_intent(client, state="pending")
    with session_factory()() as db:
        row = db.get(DonationIntent, intent["id"])
        _expire_if_needed(db, row)
        assert row.status == "awaiting_payment"
    assert expired_events(intent["id"]) == []


# --- concurrent changes ---------------------------------------------------------------------------


def test_concurrent_confirmation_is_not_overwritten(client):
    intent = create(client)
    set_expiry(intent["id"], PAST)
    with session_factory()() as stale:
        loaded = stale.get(DonationIntent, intent["id"])
        assert loaded.status == "awaiting_payment"  # what this request saw
        with session_factory()() as other:  # meanwhile an operator confirms it
            row = other.get(DonationIntent, intent["id"])
            row.status, row.confirmation_method = "confirmed", "operator_attested"
            other.commit()
        _expire_if_needed(stale, loaded)
        assert loaded.status == "confirmed"  # refreshed, not overwritten
    with session_factory()() as db:
        assert db.get(DonationIntent, intent["id"]).status == "confirmed"
    assert expired_events(intent["id"]) == []


def test_concurrent_switch_to_wallet_verified_is_not_expired(client):
    intent = create(client)
    set_expiry(intent["id"], PAST)
    with session_factory()() as stale:
        loaded = stale.get(DonationIntent, intent["id"])
        with session_factory()() as other:
            other.get(DonationIntent, intent["id"]).mode = WALLET_VERIFIED_MODE
            other.commit()
        _expire_if_needed(stale, loaded)  # its copy still says testnet_manual
    with session_factory()() as db:
        assert db.get(DonationIntent, intent["id"]).status == "awaiting_payment"
    assert expired_events(intent["id"]) == []


def test_two_requests_expiring_together_record_one_event(client):
    intent = create(client)
    set_expiry(intent["id"], PAST)
    with session_factory()() as a, session_factory()() as b:
        ia, ib = a.get(DonationIntent, intent["id"]), b.get(DonationIntent, intent["id"])
        _expire_if_needed(a, ia)
        _expire_if_needed(b, ib)
        assert ia.status == ib.status == "expired"
    assert len(expired_events(intent["id"])) == 1
