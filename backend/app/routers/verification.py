"""Phase E1 verification endpoint. Disabled by default (`VEILCARE_WALLET_VERIFICATION`).

The browser can only ask for a re-check. It cannot send a status, a result, a wallet path, an
account, a chain tip or any verification parameter: any body or query string is refused. Only the
server-side `VerificationService` applies verifier results, and in E1 it never writes the legacy
`donation_intents.status` column.
"""

from __future__ import annotations

import hashlib
import hmac

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from ..db import session_factory
from ..models import DonationIntent
from ..services.verification.service import VerificationError

router = APIRouter(prefix="/api", tags=["verification"])

_STATUS_BY_CODE = {
    "verification_disabled": 503,
    "intent_not_found": 404,
    "not_wallet_verified_mode": 409,
    # E2.2. Stable codes for operator decisions and storage; any other code stays 503.
    "verification_busy": 503,  # locked or concurrently changed; nothing written; retry later
    "verification_store_unavailable": 503,  # database missing or unreadable; nothing written
    "verification_store_not_persistent": 503,  # E2.3.2 audit L3: a non-durable store was refused
    "output_claims_unavailable": 409,  # acceptance needs persistent atomic claims (E2.3); not retryable
    "output_identity_required": 409,  # no single valid output to accept; the intent stays in review
    "idempotency_key_invalid": 422,  # key not in the documented high-entropy format
    # E2.3.2. The database refused a write; the transaction was rolled back; not retryable as is.
    "output_already_claimed": 409,  # the payment output already counts for another intent
    "verification_state_conflict": 409,  # duplicate or conflicting verification state
    "verification_state_invalid": 500,  # the store refused invalid or inconsistent state (a bug)
    "verification_integrity_violation": 500,  # an unrecognised integrity failure (fail closed)
}


def _fail(status: int, code: str, message: str):
    raise HTTPException(status, {"code": code, "message": message})


def _check_receipt_token(intent_id: str, token: str | None) -> str:
    """Returns the intent's legacy status. 404/401 on unknown intent or wrong token."""
    if token is None or not 16 <= len(token) <= 128:
        _fail(401, "receipt_token_invalid", "A valid receipt token is required.")
    with session_factory()() as db:
        row = db.get(DonationIntent, intent_id)
        if row is None:
            _fail(404, "intent_not_found", "Donation intent not found.")
        supplied = hashlib.sha256(token.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(supplied, row.receipt_token_hash):
            _fail(401, "receipt_token_invalid", "A valid receipt token is required.")
        return row.status


@router.post("/donations/intents/{intent_id}/verification/recheck")
async def recheck(intent_id: str, request: Request, x_receipt_token: str | None = Header(None)):
    if not request.app.state.settings.wallet_verification_enabled:
        _fail(503, "verification_disabled", "Automatic payment verification is disabled on this server.")
    service = request.app.state.verification_service
    if service is None:
        _fail(503, "verification_unavailable", "No payment verification service is configured.")
    if await request.body() or request.query_params:
        _fail(422, "request_parameters_not_allowed", "This endpoint accepts no body and no parameters.")
    if len(intent_id) > 64:
        _fail(404, "intent_not_found", "Donation intent not found.")

    legacy_status = await run_in_threadpool(_check_receipt_token, intent_id, x_receipt_token)
    try:
        out = await run_in_threadpool(service.recheck, intent_id, "donor")
    except VerificationError as e:
        _fail(_STATUS_BY_CODE.get(e.code, 503), e.code, "Verification is not available for this intent.")
    return {
        "intent_id": out.intent_id,
        "verification_state": out.state.value,
        "outcome": out.outcome,
        "reason_code": out.reason,
        "retry": out.retry.value if out.retry else None,
        # Unchanged legacy field. E1 never writes it.
        "legacy_status": legacy_status,
    }
