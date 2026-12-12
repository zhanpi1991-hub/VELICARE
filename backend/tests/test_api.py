from tests.conftest import OPERATOR_TOKEN


def test_health_and_campaigns(client):
    assert client.get("/api/health").json()["status"] == "ok"
    items = client.get("/api/campaigns").json()
    assert len(items) >= 10
    real = [c for c in items if c["organization"]]
    assert real and all(c["listing_type"] == "informational" and not c["accepts_veilcare_donations"] for c in real)
    assert all(c["source_url"].startswith("https://") for c in real)
    demo = [c for c in items if c["listing_type"] == "demonstration"]
    assert demo and all(c["title"].startswith("[DEMO]") for c in demo)


def test_filters(client):
    kz = client.get("/api/campaigns", params={"country": "kz"}).json()
    assert kz and all("KZ" in c["countries"] for c in kz)
    water = client.get("/api/campaigns", params={"category": "clean_water"}).json()
    assert all(c["category"] == "clean_water" for c in water)
    assert client.get("/api/campaigns", params={"category": "bogus"}).status_code == 422
    assert client.get("/api/campaigns", params={"q": "watercredit"}).json()[0]["id"] == "water-org-watercredit"


def test_campaign_detail_and_404(client):
    d = client.get("/api/campaigns/demo-steppe-water").json()
    assert d["progress"]["goal_zat"] == 500_000_000 and d["updates"]
    assert client.get("/api/campaigns/unicef-wash").json()["progress"] is None
    assert client.get("/api/campaigns/nope").status_code == 404


def test_real_org_rejects_donations(client):
    r = client.post("/api/donations/intents", json={"campaign_id": "unicef-wash", "amount_zat": 1000, "mode": "simulated"})
    assert r.status_code == 409


def test_simulated_donation_flow_and_receipt(client):
    r = client.post("/api/donations/intents", json={"campaign_id": "demo-flood-kits", "amount_zat": 10_000_000, "mode": "simulated"})
    assert r.status_code == 201
    intent = r.json()
    assert intent["simulated"] and intent["payment_uri"] is None and intent["receipt_token"]
    c = client.post(f"/api/donations/intents/{intent['id']}/simulate-confirmation").json()
    assert c["status"] == "confirmed" and c["confirmation_method"] == "simulation"
    rec = client.post("/api/receipts/verify", json={"receipt_token": intent["receipt_token"]}).json()
    assert rec["valid"] and rec["simulated"] and rec["amount_zat"] == 10_000_000
    assert not client.post("/api/receipts/verify", json={"receipt_token": "x" * 32}).json()["valid"]
    p = client.get("/api/campaigns/demo-flood-kits").json()["progress"]
    assert p["simulated_zat"] == 10_000_000 and p["confirmed_testnet_zat"] == 0
    # receipt token must not appear in later reads
    assert "receipt_token" not in client.get(f"/api/donations/intents/{intent['id']}").json()


def test_testnet_flow_operator_confirm(client):
    r = client.post("/api/donations/intents", json={"campaign_id": "demo-steppe-water", "amount_zat": 25_000_000, "mode": "testnet_manual"})
    intent = r.json()
    assert intent["payment_uri"].startswith("zcash:utest1") and "amount=0.25" in intent["payment_uri"]
    assert client.post(f"/api/donations/intents/{intent['id']}/simulate-confirmation").status_code == 409
    txid = "ab" * 32
    assert client.post(f"/api/operator/donations/{intent['id']}/confirm", json={"txid": txid}).status_code == 401
    ok = client.post(f"/api/operator/donations/{intent['id']}/confirm", json={"txid": txid},
                     headers={"Authorization": f"Bearer {OPERATOR_TOKEN}"})
    assert ok.status_code == 200 and ok.json()["txid"] == txid
    assert client.get("/api/campaigns/demo-steppe-water").json()["progress"]["confirmed_testnet_zat"] == 25_000_000


def test_testnet_disabled_without_address(client_factory):
    with client_factory(testnet_receive_address="") as c:
        assert not c.get("/api/payments/config").json()["testnet_enabled"]
        r = c.post("/api/donations/intents", json={"campaign_id": "demo-steppe-water", "amount_zat": 1000, "mode": "testnet_manual"})
        assert r.status_code == 503 and "VEILCARE_TESTNET_RECEIVE_ADDRESS" in r.json()["detail"]


def test_audit_chain(client):
    client.post("/api/donations/intents", json={"campaign_id": "demo-flood-kits", "amount_zat": 1000, "mode": "simulated"})
    events = client.get("/api/audit/events").json()
    assert events and events[0]["prev_hash"] == events[1]["hash"]
    assert client.get("/api/audit/verify").json()["valid"]
    summary = client.get("/api/impact/summary").json()
    assert summary["veilcare_authorized_partners"] == 0 and summary["sources_pending"] == 2
