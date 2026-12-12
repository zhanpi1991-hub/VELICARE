from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import CredentialRecord, PresentationChallenge
from ..schemas import ChallengeIn, ChallengeOut, CredentialIssueIn, CredentialIssueOut, PresentationIn, PresentationOut
from ..services import audit
from ..services.identity import sdjwt_service as sd

router = APIRouter(prefix="/api/identity", tags=["identity"])

CHALLENGE_TTL = timedelta(minutes=10)


@router.get("/issuer/jwks")
def issuer_jwks(request: Request):
    return sd.public_jwks(request.app.state.issuer_key)


@router.get("/schema")
def claim_schema():
    return {
        "credential_type": sd.CREDENTIAL_TYPE,
        "claims": {
            "age_over_18": "boolean",
            "region": "coarse region text, e.g. 'Almaty Region, KZ'",
            "eligible_program": "program slug",
            "household_size_band": sorted(sd.HOUSEHOLD_BANDS),
            "displacement_status": sorted(sd.DISPLACEMENT),
        },
        "never_collected": ["name", "date of birth", "ID numbers", "documents", "medical data", "photos", "exact address"],
    }


@router.post("/credentials/issue", response_model=CredentialIssueOut, status_code=201)
def issue_credential(body: CredentialIssueIn, request: Request, db: Session = Depends(get_db)):
    s = request.app.state.settings
    try:
        token, jti, iat, exp = sd.issue(
            issuer_key=request.app.state.issuer_key, issuer_id=s.issuer_id,
            holder_jwk=body.holder_jwk, claims=body.claims, ttl_days=s.credential_ttl_days,
        )
    except sd.CredentialError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.add(CredentialRecord(jti=jti, credential_type=sd.CREDENTIAL_TYPE, issued_at=iat, expires_at=exp))
    audit.record(db, actor="issuer", action="credential.issued", subject_type="credential", subject_id=jti,
                 detail=f"claims_count={len(body.claims)}")  # claim values are never logged
    db.commit()
    return CredentialIssueOut(
        sd_jwt=token, jti=jti, issued_at=iat, expires_at=exp, credential_type=sd.CREDENTIAL_TYPE,
        disclaimer="Issued by the VEILCARE DEMO issuer for demonstration. Not an official identity document.",
    )


@router.post("/credentials/{jti}/revoke")
def revoke_credential(jti: str, db: Session = Depends(get_db)):
    """Holder-initiated revocation (holder knows the jti; the server holds no claims)."""
    rec = db.get(CredentialRecord, jti)
    if not rec:
        raise HTTPException(404, "credential not found")
    rec.revoked = True
    audit.record(db, actor="anonymous", action="credential.revoked", subject_type="credential", subject_id=jti)
    db.commit()
    return {"revoked": True}


@router.post("/challenges", response_model=ChallengeOut, status_code=201)
def create_challenge(body: ChallengeIn, request: Request, db: Session = Depends(get_db)):
    nonce = secrets.token_urlsafe(24)
    aud = request.app.state.settings.verifier_audience
    db.add(PresentationChallenge(nonce=nonce, audience=aud, purpose=body.purpose, created_at=datetime.now(UTC)))
    db.commit()
    return ChallengeOut(nonce=nonce, audience=aud, purpose=body.purpose)


@router.post("/presentations/verify", response_model=PresentationOut)
def verify_presentation(body: PresentationIn, request: Request, db: Session = Depends(get_db)):
    s = request.app.state.settings
    challenge = db.get(PresentationChallenge, body.nonce)
    if not challenge:
        return PresentationOut(verified=False, disclosed_claims={}, error="unknown challenge nonce")
    created = challenge.created_at if challenge.created_at.tzinfo else challenge.created_at.replace(tzinfo=UTC)
    if challenge.used:
        return PresentationOut(verified=False, disclosed_claims={}, error="challenge already used (replay blocked)")
    if created + CHALLENGE_TTL < datetime.now(UTC):
        return PresentationOut(verified=False, disclosed_claims={}, error="challenge expired")
    challenge.used = True
    db.commit()
    try:
        payload = sd.verify_presentation(
            presentation=body.presentation, issuer_key=request.app.state.issuer_key,
            issuer_id=s.issuer_id, audience=challenge.audience, nonce=body.nonce,
        )
    except sd.CredentialError as exc:
        audit.record(db, actor="verifier", action="presentation.rejected", subject_type="challenge",
                     subject_id=body.nonce[:12], detail=str(exc)[:200])
        db.commit()
        return PresentationOut(verified=False, disclosed_claims={}, error=str(exc))
    rec = db.get(CredentialRecord, payload.get("jti"))
    if rec is None or rec.revoked:
        return PresentationOut(verified=False, disclosed_claims={}, error="credential revoked or unknown")
    reserved = {"iss", "iat", "exp", "jti", "vct", "cnf", "_sd_alg", "nbf"}
    disclosed = {k: v for k, v in payload.items() if k not in reserved}
    audit.record(db, actor="verifier", action="presentation.verified", subject_type="challenge",
                 subject_id=body.nonce[:12], detail=f"disclosed={sorted(disclosed)}")  # names only, no values
    db.commit()
    return PresentationOut(
        verified=True, disclosed_claims=disclosed, issuer=payload.get("iss"), credential_type=payload.get("vct"),
        expires_at=datetime.fromtimestamp(payload["exp"], UTC),
    )
