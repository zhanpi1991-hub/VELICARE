"""VEIL ID: selective-disclosure credentials using SD-JWT (IETF RFC 9901).

Libraries: `sd-jwt` (reference implementation by the RFC's author, OpenWallet Foundation Labs)
and `jwcrypto`. Signatures are ES256 (ECDSA P-256 / SHA-256).

Flow
  1. Holder (browser) generates a P-256 key pair with WebCrypto; only the PUBLIC JWK is sent.
  2. Issuer signs an SD-JWT whose claims are all individually disclosable and binds it to the
     holder key (`cnf`). VEILCARE does not store the claims — only jti/type/timestamps.
  3. Verifier issues a one-time nonce. Holder presents a subset of disclosures plus a
     Key-Binding JWT (signed in the browser) over nonce + audience + sd_hash.
  4. Verifier checks issuer signature, digests, key binding, nonce, audience, expiry, revocation.

This is selective disclosure with real signature verification. It is NOT a zero-knowledge proof:
the verifier learns exactly the disclosed claim values (e.g. `age_over_18: true`), nothing else.
"""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from jwcrypto.jwk import JWK
from jwcrypto.jws import JWS
from sd_jwt.common import SDObj
from sd_jwt.issuer import SDJWTIssuer
from sd_jwt.verifier import SDJWTVerifier

ALG = "ES256"
CREDENTIAL_TYPE = "https://veilcare.local/credentials/humanitarian-eligibility/v1"

# Claims a demo issuer may attest. All are coarse attributes — no names, IDs, documents or medical data.
ALLOWED_CLAIMS: dict[str, Any] = {
    "age_over_18": bool,
    "region": str,  # coarse region, e.g. "Almaty Region, KZ"
    "eligible_program": str,  # e.g. "clean-water-access"
    "household_size_band": str,  # "1-2" | "3-5" | "6+"
    "displacement_status": str,  # "none" | "internally_displaced" | "refugee"
}
HOUSEHOLD_BANDS = {"1-2", "3-5", "6+"}
DISPLACEMENT = {"none", "internally_displaced", "refugee"}


class CredentialError(Exception):
    pass


def load_or_create_issuer_key(data_dir: Path) -> JWK:
    path = data_dir / "issuer_key.jwk.json"
    if path.exists():
        return JWK.from_json(path.read_text(encoding="utf-8"))
    key = JWK.generate(kty="EC", crv="P-256", kid=f"veilcare-demo-issuer-{secrets.token_hex(4)}")
    path.write_text(key.export_private(), encoding="utf-8")
    return key


def validate_claims(claims: dict[str, Any]) -> dict[str, Any]:
    unknown = set(claims) - set(ALLOWED_CLAIMS)
    if unknown:
        raise CredentialError(f"claims not allowed: {sorted(unknown)}")
    if not claims:
        raise CredentialError("at least one claim is required")
    for name, value in claims.items():
        if not isinstance(value, ALLOWED_CLAIMS[name]):
            raise CredentialError(f"claim '{name}' has wrong type")
    if "household_size_band" in claims and claims["household_size_band"] not in HOUSEHOLD_BANDS:
        raise CredentialError("household_size_band must be one of 1-2, 3-5, 6+")
    if "displacement_status" in claims and claims["displacement_status"] not in DISPLACEMENT:
        raise CredentialError("invalid displacement_status")
    for key in ("region", "eligible_program"):
        if key in claims and not (1 <= len(claims[key]) <= 80):
            raise CredentialError(f"{key} must be 1-80 characters")
    return claims


def parse_holder_jwk(holder_jwk: dict[str, Any]) -> JWK:
    if holder_jwk.get("kty") != "EC" or holder_jwk.get("crv") != "P-256":
        raise CredentialError("holder key must be an EC P-256 public JWK")
    if "d" in holder_jwk:
        raise CredentialError("private key material must never be sent to VEILCARE")
    public = {k: holder_jwk[k] for k in ("kty", "crv", "x", "y") if k in holder_jwk}
    try:
        return JWK(**public)
    except Exception as exc:  # jwcrypto raises several types
        raise CredentialError("invalid holder public key") from exc


def issue(
    *, issuer_key: JWK, issuer_id: str, holder_jwk: dict[str, Any], claims: dict[str, Any], ttl_days: int
) -> tuple[str, str, datetime, datetime]:
    claims = validate_claims(claims)
    holder_key = parse_holder_jwk(holder_jwk)
    now = datetime.now(UTC).replace(microsecond=0)
    exp = now + timedelta(days=ttl_days)
    jti = secrets.token_hex(16)
    user_claims: dict[Any, Any] = {
        "iss": issuer_id,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "jti": jti,
        "vct": CREDENTIAL_TYPE,
    }
    for name, value in claims.items():
        user_claims[SDObj(name)] = value
    issuer = SDJWTIssuer(
        user_claims,
        issuer_key,
        holder_key=holder_key,
        sign_alg=ALG,
        add_decoy_claims=True,
        extra_header_parameters={"typ": "dc+sd-jwt", "kid": issuer_key.get("kid")},
    )
    return issuer.sd_jwt_issuance, jti, now, exp


def _header_alg(compact_jws: str) -> str | None:
    jws = JWS()
    jws.deserialize(compact_jws)
    return jws.jose_header.get("alg")


def verify_presentation(
    *, presentation: str, issuer_key: JWK, issuer_id: str, audience: str, nonce: str
) -> dict[str, Any]:
    """Returns the verified payload with only the disclosed claims. Raises CredentialError."""
    parts = presentation.split("~")
    if len(parts) < 3 or not parts[-1]:
        raise CredentialError("presentation must include a key-binding JWT")
    try:
        # Pin algorithms: the library lets the JOSE header choose, so check first.
        if _header_alg(parts[0]) != ALG or _header_alg(parts[-1]) != ALG:
            raise CredentialError("unexpected signature algorithm")

        def issuer_key_cb(iss: str, _header: dict) -> JWK:
            if iss != issuer_id:
                raise CredentialError("unknown issuer")
            return issuer_key

        verifier = SDJWTVerifier(presentation, issuer_key_cb, expected_aud=audience, expected_nonce=nonce)
        payload = verifier.get_verified_payload()
    except CredentialError:
        raise
    except Exception as exc:
        raise CredentialError(f"verification failed: {type(exc).__name__}: {exc}") from exc

    # The library leaves exp/iat checks to the caller (see its TODO) — enforce them here.
    now = int(datetime.now(UTC).timestamp())
    if int(payload.get("exp", 0)) < now:
        raise CredentialError("credential expired")
    if int(payload.get("iat", now + 1)) > now + 60:
        raise CredentialError("credential issued in the future")
    if payload.get("vct") != CREDENTIAL_TYPE:
        raise CredentialError("unexpected credential type")
    return payload


def public_jwks(issuer_key: JWK) -> dict[str, Any]:
    pub = json.loads(issuer_key.export_public())
    pub.update({"use": "sig", "alg": ALG})
    return {"keys": [pub]}
