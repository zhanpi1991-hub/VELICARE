"""E1 API surface: feature flag, browser cannot force confirmation, legacy behaviour unchanged.
SYNTHETIC data only; the reader is a fake and the verification store is in memory."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.config import get_settings
from app.services.verification.intents import (
    WALLET_VERIFIED_MODE,
    InMemoryIntentSource,
    IntentRecord,
    SqlIntentSource,
    reference_memo,
)
from app.db import session_factory
from app.services.verification.reader import FakeReader, synthetic_result
from app.services.verification.service import ServiceConfig, VerificationService
from app.services.verification.store import InMemoryVerificationStore
from tests.conftest import OPERATOR_TOKEN

LEGACY_INTENT_KEYS = {
    "id", "campaign_id", "amount_zat", "network", "mode", "simulated", "recipient_address",
    "payment_uri", "reference", "status", "created_at", "expires_at", "confirmed_at", "txid",
    "confirmation_method",
}


def create(client, mode="testnet_manual", **extra):
    r = client.post("/api/donations/intents",
                    json={"campaign_id": "demo-steppe-water", "amount_zat": 25_000_000, "mode": mode, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def recheck(client, intent, token=None, **kw):
    headers = {"X-Receipt-Token": token if token is not None else intent["receipt_token"]}
    return client.post(f"/api/donations/intents/{intent['id']}/verification/recheck", headers=headers, **kw)


def inject(client, intents=None, reader=None):
    reader = reader or FakeReader()
    svc = VerificationService(
        reader=reader,
        intents=intents or SqlIntentSource(session_factory()),
        store=InMemoryVerificationStore(test_only=True),
        config=ServiceConfig(enabled=True),
    )
    client.app.state.verification_service = svc
    return svc, reader


# --- feature flag --------------------------------------------------------------------------


def test_flag_defaults_off(monkeypatch, tmp_path):
    monkeypatch.delenv("VEILCARE_WALLET_VERIFICATION", raising=False)
    assert get_settings().wallet_verification_enabled is False
    monkeypatch.setenv("VEILCARE_WALLET_VERIFICATION", "true")
    assert get_settings().wallet_verification_enabled is True


def test_disabled_endpoint_refuses_everything(client):
    intent = create(client)
    assert client.app.state.verification_service is None
    r = recheck(client, intent)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "verification_disabled"
    # even with an injected service, the settings flag wins
    _, reader = inject(client)
    assert recheck(client, intent).status_code == 503 and reader.calls == []


def test_enabled_without_reader_is_unavailable(client_factory):
    with client_factory(wallet_verification_enabled=True) as c:
        intent = create(c)
        r = recheck(c, intent)
        assert r.status_code == 503 and r.json()["detail"]["code"] == "verification_unavailable"


# --- browser cannot force or parameterise verification ---------------------------------------


@pytest.mark.parametrize(
    "kw",
    [
        {"json": {"status": "confirmed"}},
        {"json": {"verification_state": "confirmed", "txid": "ab" * 32}},
        {"json": {"result": synthetic_result("ok", verified_at=datetime(2026, 12, 12, tzinfo=UTC))}},
        {"json": {"wallet_path": "C:/synthetic/wallet.db", "account_uuid": "x", "tip_height": 1}},
        {"content": b"confirmed"},
        {"params": {"status": "confirmed"}},
        {"params": {"min_confirmations": "0"}},
    ],
)
def test_any_body_or_parameter_is_refused(client_factory, kw):
    with client_factory(wallet_verification_enabled=True) as c:
        _, reader = inject(c)
        intent = create(c)
        r = recheck(c, intent, **kw)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "request_parameters_not_allowed"
        assert reader.calls == []
        assert c.get(f"/api/donations/intents/{intent['id']}").json()["status"] == "awaiting_payment"


def test_receipt_token_required(client_factory):
    with client_factory(wallet_verification_enabled=True) as c:
        inject(c)
        intent = create(c)
        assert recheck(c, intent, token="").status_code == 401
        assert recheck(c, intent, token="x" * 32).status_code == 401
        r = c.post("/api/donations/intents/does-not-exist/verification/recheck",
                   headers={"X-Receipt-Token": "x" * 32})
        assert r.status_code == 404


@pytest.mark.parametrize("mode", ["testnet_manual", "simulated"])
def test_legacy_intents_are_never_auto_verified(client_factory, mode):
    with client_factory(wallet_verification_enabled=True) as c:
        _, reader = inject(c)
        intent = create(c, mode=mode) if mode == "testnet_manual" else c.post(
            "/api/donations/intents",
            json={"campaign_id": "demo-flood-kits", "amount_zat": 1000, "mode": "simulated"}).json()
        r = recheck(c, intent)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "not_wallet_verified_mode"
        assert reader.calls == []


def test_wallet_verified_mode_cannot_be_created_through_the_api(client):
    r = client.post("/api/donations/intents",
                    json={"campaign_id": "demo-steppe-water", "amount_zat": 1000, "mode": WALLET_VERIFIED_MODE})
    assert r.status_code == 422


def test_extra_fields_on_intent_creation_cannot_set_status(client):
    intent = create(client, status="confirmed", confirmation_method="wallet_verified", txid="ab" * 32)
    assert intent["status"] == "awaiting_payment" and intent["txid"] is None


def test_confirmed_in_memory_state_never_touches_legacy_status(client_factory):
    """Even a fake 'confirmed' result applied by the service leaves the database untouched: E1
    keeps verification state in memory and never writes donation_intents.status."""
    with client_factory(wallet_verification_enabled=True) as c:
        intent = create(c)
        synthetic = IntentRecord(intent["id"], WALLET_VERIFIED_MODE, intent["reference"], intent["amount_zat"],
                                 datetime.now(UTC) + timedelta(hours=1), 4_800_000)
        reader = FakeReader({reference_memo(intent["reference"]):
                             [lambda req: synthetic_result("ok", verified_at=datetime.now(UTC))]})
        svc, _ = inject(c, intents=InMemoryIntentSource([synthetic]), reader=reader)
        before = c.get(f"/api/donations/intents/{intent['id']}").json()
        r = recheck(c, intent)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["verification_state"] == "confirmed" and body["legacy_status"] == "awaiting_payment"
        assert set(body) == {"intent_id", "verification_state", "outcome", "reason_code", "retry", "legacy_status"}
        after = c.get(f"/api/donations/intents/{intent['id']}").json()
        assert after == before and set(after) == LEGACY_INTENT_KEYS
        progress = c.get("/api/campaigns/demo-steppe-water").json()["progress"]
        assert progress["confirmed_testnet_zat"] == 0
        # duplicate request inside the cooldown does not call the reader again
        assert recheck(c, intent).json()["outcome"] == "cooldown" and len(reader.calls) == 1


# --- legacy workflows unchanged ----------------------------------------------------------------


def test_legacy_shapes_unchanged(client):
    intent = create(client)
    assert set(client.get(f"/api/donations/intents/{intent['id']}").json()) == LEGACY_INTENT_KEYS
    assert set(client.get("/api/payments/config").json()) == {
        "network", "simulation_enabled", "testnet_enabled", "testnet_blocker", "confirmation_method"}
    assert client.get("/api/payments/config").json()["confirmation_method"] == "operator_attested"


def test_operator_confirm_still_requires_token_and_works(client_factory):
    with client_factory(wallet_verification_enabled=True) as c:
        inject(c)
        intent = create(c)
        url = f"/api/operator/donations/{intent['id']}/confirm"
        assert c.post(url, json={"txid": "cd" * 32}).status_code == 401
        ok = c.post(url, json={"txid": "cd" * 32}, headers={"Authorization": f"Bearer {OPERATOR_TOKEN}"})
        assert ok.status_code == 200 and ok.json()["confirmation_method"] == "operator_attested"


def test_only_one_new_route(client):
    schema_paths = client.get("/openapi.json").json()["paths"]
    paths = {p for p in schema_paths if p.startswith("/api/")}
    new = {p for p in paths if "verification" in p}
    assert new == {"/api/donations/intents/{intent_id}/verification/recheck"}
    assert not any("operator" in p and "review" in p for p in paths)


# --- E2.2: stable error codes for operator decisions and storage ---------------------------------


@pytest.mark.parametrize("error, status", [
    ("OutputClaimsUnavailable", 409),
    ("OutputIdentityRequired", 409),
    ("VerificationBusy", 503),
    ("VerificationStoreUnavailable", 503),
])
def test_e22_errors_map_to_stable_codes(client_factory, error, status):
    import app.services.verification.service as service_mod

    exc_type = getattr(service_mod, error)

    class Raising:
        def recheck(self, intent_id, trigger):
            raise exc_type()

    with client_factory(wallet_verification_enabled=True) as c:
        intent = create(c)
        c.app.state.verification_service = Raising()
        r = recheck(c, intent)
    assert r.status_code == status
    assert r.json()["detail"]["code"] == exc_type.code


def test_invalid_idempotency_key_maps_to_422(client_factory):
    from app.services.verification.service import IdempotencyKeyInvalid

    class Raising:
        def recheck(self, intent_id, trigger):
            raise IdempotencyKeyInvalid("low_entropy")

    with client_factory(wallet_verification_enabled=True) as c:
        intent = create(c)
        c.app.state.verification_service = Raising()
        r = recheck(c, intent)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "idempotency_key_invalid"
    assert "low_entropy" not in r.text  # the reason stays server-side; the generic message is used


def test_sql_backed_service_through_the_api(client_factory, tmp_path):
    """The endpoint works unchanged with the SQL store on a temporary synthetic database."""
    from pathlib import Path

    from tests.verification_sql import make_sql_store

    with client_factory(wallet_verification_enabled=True) as c:
        intent = create(c)
        url = c.app.state.settings.database_url
        reader = FakeReader()
        db_path = Path(url.removeprefix("sqlite:///"))
        store = make_sql_store(db_path)
        try:
            # The created intent is testnet_manual, so the service must refuse it; the SQL store
            # is reached only through the service and writes nothing.
            c.app.state.verification_service = VerificationService(
                reader=reader, intents=SqlIntentSource(session_factory()), store=store,
                config=ServiceConfig(enabled=True))
            r = recheck(c, intent)
            assert r.status_code == 409 and r.json()["detail"]["code"] == "not_wallet_verified_mode"
            assert reader.calls == [] and store.records == {}
        finally:
            store.dispose()
