import json

from jwcrypto.jwk import JWK
from sd_jwt.holder import SDJWTHolder

CLAIMS = {"age_over_18": True, "region": "Fictional Region", "eligible_program": "clean-water-access", "household_size_band": "3-5"}


def _issue(client, holder):
    pub = json.loads(holder.export_public())
    r = client.post("/api/identity/credentials/issue", json={"holder_jwk": pub, "claims": CLAIMS})
    assert r.status_code == 201, r.text
    return r.json()


def _present(client, sd_jwt, holder, disclose, nonce=None):
    ch = client.post("/api/identity/challenges", json={}).json()
    h = SDJWTHolder(sd_jwt)
    h.create_presentation(disclose, nonce=nonce or ch["nonce"], aud=ch["audience"], holder_key=holder, sign_alg="ES256")
    return ch, h.sd_jwt_presentation


def test_issue_and_selective_disclosure(client):
    holder = JWK.generate(kty="EC", crv="P-256")
    cred = _issue(client, holder)
    assert "region" not in cred["sd_jwt"].split("~")[0]  # claims are hashed, not in clear JWT
    ch, pres = _present(client, cred["sd_jwt"], holder, {"age_over_18": True, "eligible_program": True})
    v = client.post("/api/identity/presentations/verify", json={"presentation": pres, "nonce": ch["nonce"]}).json()
    assert v["verified"], v
    assert v["disclosed_claims"] == {"age_over_18": True, "eligible_program": "clean-water-access"}
    # replay is blocked
    v2 = client.post("/api/identity/presentations/verify", json={"presentation": pres, "nonce": ch["nonce"]}).json()
    assert not v2["verified"] and "replay" in v2["error"]


def test_wrong_holder_key_and_tampering_rejected(client):
    holder, attacker = JWK.generate(kty="EC", crv="P-256"), JWK.generate(kty="EC", crv="P-256")
    cred = _issue(client, holder)
    ch, pres = _present(client, cred["sd_jwt"], attacker, {"age_over_18": True})
    assert not client.post("/api/identity/presentations/verify", json={"presentation": pres, "nonce": ch["nonce"]}).json()["verified"]
    ch, pres = _present(client, cred["sd_jwt"], holder, {"age_over_18": True})
    parts = pres.split("~")
    jwt_parts = parts[0].split(".")
    jwt_parts[2] = jwt_parts[2][:-4] + ("AAAA" if not jwt_parts[2].endswith("AAAA") else "BBBB")
    parts[0] = ".".join(jwt_parts)
    bad = client.post("/api/identity/presentations/verify", json={"presentation": "~".join(parts), "nonce": ch["nonce"]}).json()
    assert not bad["verified"]


def test_revocation(client):
    holder = JWK.generate(kty="EC", crv="P-256")
    cred = _issue(client, holder)
    client.post(f"/api/identity/credentials/{cred['jti']}/revoke")
    ch, pres = _present(client, cred["sd_jwt"], holder, {"region": True})
    v = client.post("/api/identity/presentations/verify", json={"presentation": pres, "nonce": ch["nonce"]}).json()
    assert not v["verified"] and "revoked" in v["error"]


def test_claim_validation(client):
    pub = json.loads(JWK.generate(kty="EC", crv="P-256").export_public())
    assert client.post("/api/identity/credentials/issue", json={"holder_jwk": pub, "claims": {"full_name": "X"}}).status_code == 422
    priv = json.loads(JWK.generate(kty="EC", crv="P-256").export_private())
    assert client.post("/api/identity/credentials/issue", json={"holder_jwk": priv, "claims": {"age_over_18": True}}).status_code == 422
