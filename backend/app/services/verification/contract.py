"""Strict parser for the Ironwood verifier result contract, version 1.

Specification: `VERIFIER_RESULT_CONTRACT.md` in the verifier harness (E0 commit ef970c4).
This module implements the *interface specification* only. It contains no payment-verification
logic: it decides whether a reader's reply is a well-formed v1 result, nothing more.

Anything that is not a valid v1 result raises `ContractError`. The message never contains values
from the input (they may include wallet data).
"""

from __future__ import annotations

import enum
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone

CONTRACT_VERSION = 1
POOL_IRONWOOD = 4
MAX_BLOCK_HEIGHT = 2**32 - 1
MAX_OUTPUT_INDEX = 2**31
MAX_RESULT_CHARS = 4096

# Pinned wallet schema the verifier was built against (81 migrations, librustzcash
# 5cb957bc6fef32b598d94a0736d990c6788935c6 via zcash-devtool 8e760fe). See the contract, §3.
PINNED_SCHEMA_VERSION = "sha256:c128f145978127167ec64c7aec9e786ecefbf0c92ee2203508f5ff562a52d97a"

_TXID = re.compile(r"[0-9a-f]{64}")
_SCHEMA = re.compile(r"sha256:[0-9a-f]{64}")
_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z")


class ContractError(ValueError):
    """The reply is not a valid version-1 verifier result."""


class VerifierStatus(enum.Enum):
    CONFIRMED = "confirmed"
    PENDING = "pending"
    NOT_FOUND = "not_found"
    REJECTED = "rejected"
    ERROR = "error"


class Retry(enum.Enum):
    NONE = "none"
    LATER = "later"
    FIX_INPUT = "fix_input"
    OPERATOR = "operator"


_C, _P, _N, _R, _E = (
    VerifierStatus.CONFIRMED,
    VerifierStatus.PENDING,
    VerifierStatus.NOT_FOUND,
    VerifierStatus.REJECTED,
    VerifierStatus.ERROR,
)
_NONE, _LATER, _FIX, _OP = Retry.NONE, Retry.LATER, Retry.FIX_INPUT, Retry.OPERATOR

# Contract §5: code -> (status, retry). A copy of the specification, frozen by a test.
REASON_CODES: dict[str, tuple[VerifierStatus, Retry]] = {
    "ok": (_C, _NONE),
    "unmined": (_P, _LATER),
    "scan_incomplete": (_P, _LATER),
    "insufficient_confirmations": (_P, _LATER),
    "no_output_with_reference": (_N, _LATER),
    "intent_expired_unpaid": (_N, _LATER),
    "multiple_outputs_carry_reference": (_R, _OP),
    "wrong_pool": (_R, _OP),
    "wrong_receiving_account": (_R, _OP),
    "not_an_external_receipt": (_R, _OP),
    "underpaid": (_R, _OP),
    "overpaid_needs_review": (_R, _OP),
    "intent_expired_payment_needs_review": (_R, _OP),
    "mined_before_intent_created": (_R, _OP),
    "now_invalid": (_E, _FIX),
    "naive_datetime": (_E, _FIX),
    "policy_invalid": (_E, _FIX),
    "intent_invalid": (_E, _FIX),
    "intent_expiry_invalid": (_E, _FIX),
    "intent_amount_invalid": (_E, _FIX),
    "intent_reference_invalid": (_E, _FIX),
    "intent_account_invalid": (_E, _FIX),
    "intent_created_height_invalid": (_E, _FIX),
    "prior_observation_invalid": (_E, _FIX),
    "invalid_input": (_E, _FIX),
    "server_tip_missing_or_invalid": (_E, _FIX),
    "server_tip_timestamp_missing": (_E, _FIX),
    "server_tip_timestamp_invalid": (_E, _FIX),
    "server_tip_timestamp_naive": (_E, _FIX),
    "server_tip_stale": (_E, _LATER),
    "server_tip_from_future": (_E, _LATER),
    "wallet_not_scanned": (_E, _LATER),
    "wallet_ahead_of_server_tip": (_E, _LATER),
    "wallet_sync_lagging": (_E, _LATER),
    "scan_queue_ahead_of_server_tip": (_E, _LATER),
    "scan_queue_tip_lagging": (_E, _LATER),
    "intent_created_above_server_tip": (_E, _LATER),
    "scan_queue_gap": (_E, _LATER),
    "payment_block_not_marked_scanned": (_E, _LATER),
    "mined_above_scanned_height": (_E, _LATER),
    "wallet_db_unavailable": (_E, _LATER),
    "wallet_db_busy": (_E, _LATER),
    "wallet_db_unreadable": (_E, _OP),
    "schema_incompatible": (_E, _OP),
    "blocks_beyond_scan_queue": (_E, _OP),
    "scan_queue_missing": (_E, _OP),
    "scan_queue_empty": (_E, _OP),
    "scan_queue_malformed_range": (_E, _OP),
    "scan_queue_unknown_priority": (_E, _OP),
    "scan_queue_overlap": (_E, _OP),
    "scan_queue_inconsistent_with_blocks": (_E, _OP),
    "duplicate_rows_for_same_output": (_E, _OP),
    "txid_missing_or_malformed": (_E, _OP),
    "pool_missing_or_malformed": (_E, _OP),
    "output_index_malformed": (_E, _OP),
    "value_missing_or_malformed": (_E, _OP),
    "mined_height_malformed": (_E, _OP),
    "is_change_malformed": (_E, _OP),
    "key_scope_malformed": (_E, _OP),
    "chain_rolled_back_since_last_check": (_E, _OP),
    "previously_seen_payment_disappeared": (_E, _OP),
    "previously_mined_tx_now_unmined": (_E, _OP),
    "reorg_detected_payment_moved": (_E, _OP),
    "internal_error": (_E, _OP),
    "result_contract_violation": (_E, _OP),
}

# Error codes that mean "a payment seen earlier has changed": relevant to pending/confirmed intents.
REORG_ERROR_CODES = frozenset(
    {
        "chain_rolled_back_since_last_check",
        "previously_seen_payment_disappeared",
        "previously_mined_tx_now_unmined",
        "reorg_detected_payment_moved",
    }
)

FIELDS = frozenset(
    {
        "contract_version",
        "status",
        "reason",
        "retry",
        "txid",
        "output_pool",
        "output_index",
        "mined_height",
        "confirmations",
        "verified_at",
        "schema_version",
    }
)

OutputIdentity = tuple[str, int, int]  # (txid, output_pool, output_index)


@dataclass(frozen=True)
class VerificationResult:
    status: VerifierStatus
    reason: str
    retry: Retry
    verified_at: datetime
    schema_version: str | None
    txid: str | None
    output_pool: int | None
    output_index: int | None
    mined_height: int | None
    confirmations: int | None

    @property
    def output_identity(self) -> OutputIdentity | None:
        if self.txid is None or self.output_pool is None or self.output_index is None:
            return None
        return (self.txid, self.output_pool, self.output_index)

    @property
    def authorizes_confirmation(self) -> bool:
        return self.status is VerifierStatus.CONFIRMED


def _int(v: object) -> bool:
    return type(v) is int


def _opt_int(v: object, lo: int, hi: int) -> bool:
    return v is None or (_int(v) and lo <= v <= hi)


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict:
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ContractError("duplicate keys")
    return dict(pairs)


def _no_constants(_: str):
    raise ContractError("non-finite number")


def parse_result(text: object) -> VerificationResult:
    """Parse a reader's JSON reply. Raises ContractError unless it is a valid v1 result."""
    if type(text) is not str or len(text) > MAX_RESULT_CHARS:
        raise ContractError("result must be a JSON string within the size limit")
    try:
        d = json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_no_constants)
    except (ValueError, RecursionError):
        raise ContractError("result is not valid JSON") from None
    return parse_result_dict(d)


def parse_result_dict(d: object) -> VerificationResult:
    if type(d) is not dict:
        raise ContractError("result must be an object")
    if set(d) != FIELDS:
        raise ContractError("unexpected or missing fields")
    if not _int(d["contract_version"]) or d["contract_version"] != CONTRACT_VERSION:
        raise ContractError("unsupported contract_version")

    try:
        status = VerifierStatus(d["status"]) if type(d["status"]) is str else None
    except ValueError:
        status = None
    if status is None:
        raise ContractError("unknown status")
    reason = d["reason"]
    if type(reason) is not str or reason not in REASON_CODES:
        raise ContractError("unknown reason code")
    expected_status, retry = REASON_CODES[reason]
    if expected_status is not status:
        raise ContractError("reason code does not belong to status")
    if d["retry"] != retry.value:
        raise ContractError("retry does not match reason code")

    at = d["verified_at"]
    if type(at) is not str or not _STAMP.fullmatch(at):
        raise ContractError("verified_at malformed")
    try:
        verified_at = datetime.fromisoformat(at[:-1]).replace(tzinfo=timezone.utc)
    except ValueError:
        raise ContractError("verified_at malformed") from None

    schema = d["schema_version"]
    if schema is not None and (type(schema) is not str or not _SCHEMA.fullmatch(schema)):
        raise ContractError("schema_version malformed")
    if schema is None and status is not VerifierStatus.ERROR:
        raise ContractError("schema_version required")

    txid, pool, index = d["txid"], d["output_pool"], d["output_index"]
    mined, conf = d["mined_height"], d["confirmations"]
    if txid is not None and (type(txid) is not str or not _TXID.fullmatch(txid)):
        raise ContractError("txid malformed")
    if pool is not None and not _int(pool):
        raise ContractError("output_pool malformed")
    if not _opt_int(index, 0, MAX_OUTPUT_INDEX):
        raise ContractError("output_index malformed")
    if not _opt_int(mined, 1, MAX_BLOCK_HEIGHT):
        raise ContractError("mined_height malformed")
    if conf is not None and not (_int(conf) and conf >= 0):
        raise ContractError("confirmations malformed")
    if (pool is None) != (index is None):
        raise ContractError("output_pool and output_index must be given together")
    has_output = pool is not None
    if has_output and txid is None:
        raise ContractError("output identity requires txid")
    identity = has_output and txid is not None

    if status is VerifierStatus.CONFIRMED:
        if not identity or mined is None or conf is None:
            raise ContractError("confirmed requires txid, output identity, mined_height, confirmations")
        if pool != POOL_IRONWOOD or conf < 1:
            raise ContractError("confirmed requires an Ironwood output and at least one confirmation")
    elif status is VerifierStatus.PENDING:
        if not identity:
            raise ContractError("pending requires output identity")
        if reason == "unmined":
            if mined is not None or conf is not None:
                raise ContractError("unmined pending has no height")
        elif mined is None or conf is None:
            raise ContractError("mined pending requires height and confirmations")
    elif status is VerifierStatus.NOT_FOUND:
        if txid is not None or has_output or mined is not None or conf is not None:
            raise ContractError("not_found carries no output data")
    elif status is VerifierStatus.REJECTED:
        if conf is not None:
            raise ContractError("rejected carries no confirmations")
        if reason == "multiple_outputs_carry_reference":
            if txid is not None or has_output or mined is not None:
                raise ContractError("no unique output was selected")
        elif not identity:
            raise ContractError("rejected requires output identity")
    elif conf is not None:  # ERROR
        raise ContractError("error carries no confirmations")

    return VerificationResult(
        status=status,
        reason=reason,
        retry=retry,
        verified_at=verified_at,
        schema_version=schema,
        txid=txid,
        output_pool=pool,
        output_index=index,
        mined_height=mined,
        confirmations=conf,
    )


def result_to_json(r: VerificationResult) -> str:
    """Serialize exactly as the contract specifies. Used by the fake reader and by tests."""
    stamp = r.verified_at.astimezone(timezone.utc).isoformat(timespec="microseconds")
    return json.dumps(
        {
            "contract_version": CONTRACT_VERSION,
            "status": r.status.value,
            "reason": r.reason,
            "retry": r.retry.value,
            "txid": r.txid,
            "output_pool": r.output_pool,
            "output_index": r.output_index,
            "mined_height": r.mined_height,
            "confirmations": r.confirmations,
            "verified_at": stamp.replace("+00:00", "Z"),
            "schema_version": r.schema_version,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
