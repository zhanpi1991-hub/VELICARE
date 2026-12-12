"""Version-1 verifier result contract parsing (E1). SYNTHETIC values only."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from app.services.verification.contract import (
    FIELDS,
    PINNED_SCHEMA_VERSION,
    REASON_CODES,
    ContractError,
    Retry,
    VerifierStatus,
    parse_result,
    parse_result_dict,
)
from app.services.verification.reader import SYNTHETIC_TXID, synthetic_result

T0 = datetime(2026, 12, 12, 18, 0, tzinfo=UTC)

# Frozen copy of the contract's §5 table (harness commit ef970c4). A change here must be a
# deliberate contract change on both sides.
EXPECTED = {
    "ok": ("confirmed", "none"),
    "unmined": ("pending", "later"), "scan_incomplete": ("pending", "later"),
    "insufficient_confirmations": ("pending", "later"),
    "no_output_with_reference": ("not_found", "later"), "intent_expired_unpaid": ("not_found", "later"),
    **{c: ("rejected", "operator") for c in (
        "multiple_outputs_carry_reference", "wrong_pool", "wrong_receiving_account", "not_an_external_receipt",
        "underpaid", "overpaid_needs_review", "intent_expired_payment_needs_review", "mined_before_intent_created")},
    **{c: ("error", "fix_input") for c in (
        "now_invalid", "naive_datetime", "policy_invalid", "intent_invalid", "intent_expiry_invalid",
        "intent_amount_invalid", "intent_reference_invalid", "intent_account_invalid",
        "intent_created_height_invalid", "prior_observation_invalid", "invalid_input",
        "server_tip_missing_or_invalid", "server_tip_timestamp_missing", "server_tip_timestamp_invalid",
        "server_tip_timestamp_naive")},
    **{c: ("error", "later") for c in (
        "server_tip_stale", "server_tip_from_future", "wallet_not_scanned", "wallet_ahead_of_server_tip",
        "wallet_sync_lagging", "scan_queue_ahead_of_server_tip", "scan_queue_tip_lagging",
        "intent_created_above_server_tip", "scan_queue_gap", "payment_block_not_marked_scanned",
        "mined_above_scanned_height", "wallet_db_unavailable", "wallet_db_busy")},
    **{c: ("error", "operator") for c in (
        "wallet_db_unreadable", "schema_incompatible", "blocks_beyond_scan_queue", "scan_queue_missing",
        "scan_queue_empty", "scan_queue_malformed_range", "scan_queue_unknown_priority", "scan_queue_overlap",
        "scan_queue_inconsistent_with_blocks", "duplicate_rows_for_same_output", "txid_missing_or_malformed",
        "pool_missing_or_malformed", "output_index_malformed", "value_missing_or_malformed",
        "mined_height_malformed", "is_change_malformed", "key_scope_malformed",
        "chain_rolled_back_since_last_check", "previously_seen_payment_disappeared",
        "previously_mined_tx_now_unmined", "reorg_detected_payment_moved", "internal_error",
        "result_contract_violation")},
}


def good(reason="ok", **kw) -> dict:
    return json.loads(synthetic_result(reason, verified_at=T0, **kw))


def test_registry_matches_contract_copy():
    assert len(REASON_CODES) == len(EXPECTED) == 65
    assert {c: (s.value, r.value) for c, (s, r) in REASON_CODES.items()} == EXPECTED


@pytest.mark.parametrize("reason", sorted(EXPECTED))
def test_every_reason_code_parses_with_its_status(reason):
    r = parse_result(synthetic_result(reason, verified_at=T0))
    assert r.status.value == EXPECTED[reason][0] and r.retry.value == EXPECTED[reason][1]
    assert r.authorizes_confirmation is (reason == "ok")


def test_all_five_statuses_exist_and_only_confirmed_authorizes():
    assert [s.value for s in VerifierStatus] == ["confirmed", "pending", "not_found", "rejected", "error"]
    seen = {parse_result(synthetic_result(c, verified_at=T0)).status for c in EXPECTED}
    assert seen == set(VerifierStatus)


def test_confirmed_fields():
    r = parse_result(synthetic_result("ok", verified_at=T0))
    assert r.output_identity == (SYNTHETIC_TXID, 4, 0) and r.mined_height and r.confirmations >= 1
    assert r.verified_at == T0 and r.schema_version == PINNED_SCHEMA_VERSION and r.retry is Retry.NONE


@pytest.mark.parametrize("version", [0, 2, "1", 1.0, True, None])
def test_contract_version(version):
    with pytest.raises(ContractError):
        parse_result_dict(good() | {"contract_version": version})


@pytest.mark.parametrize("status", ["review", "paid", "CONFIRMED", "awaiting_payment", "", None, 3])
@pytest.mark.parametrize("base", ["ok", "internal_error", "unmined"])
def test_unknown_status(status, base):
    with pytest.raises(ContractError):
        parse_result_dict(good(base) | {"status": status})


@pytest.mark.parametrize("reason", ["review", "OK", "ok ", "unknown_code", "", None, 1, "underpaid"])
def test_unknown_or_mismatched_reason(reason):
    with pytest.raises(ContractError):
        parse_result_dict(good() | {"reason": reason})


@pytest.mark.parametrize("missing", sorted(FIELDS))
def test_missing_field(missing):
    d = good()
    del d[missing]
    with pytest.raises(ContractError):
        parse_result_dict(d)


@pytest.mark.parametrize("extra", ["memo", "reference", "account_uuid", "wallet_path", "details"])
def test_extra_field(extra):
    with pytest.raises(ContractError):
        parse_result_dict(good() | {extra: "x"})


@pytest.mark.parametrize(
    "over",
    [
        {"txid": None},
        {"txid": SYNTHETIC_TXID.upper()},
        {"txid": "ab" * 31},
        {"output_pool": None},
        {"output_index": None},
        {"output_pool": None, "output_index": None},
        {"output_pool": 3},
        {"output_pool": True},
        {"output_pool": "4"},
        {"output_index": -1},
        {"output_index": 2**31 + 1},
        {"output_index": 0.0},
        {"output_index": False},
        {"mined_height": None},
        {"mined_height": 0},
        {"confirmations": 0},
        {"confirmations": None},
        {"confirmations": True},
        {"retry": "later"},
        {"schema_version": None},
        {"schema_version": "sha256:xyz"},
        {"verified_at": "2026-12-12T18:00:00Z"},
        {"verified_at": "2026-12-12T18:00:00.000000+00:00"},
        {"verified_at": "2026-12-12T18:00:00.000000"},
        {"verified_at": "2026-13-12T18:00:00.000000Z"},
    ],
)
def test_invalid_confirmed_results(over):
    with pytest.raises(ContractError):
        parse_result_dict(good() | over)


@pytest.mark.parametrize(
    "reason, over",
    [
        ("no_output_with_reference", {"txid": SYNTHETIC_TXID}),
        ("no_output_with_reference", {"txid": SYNTHETIC_TXID, "output_pool": 4, "output_index": 0}),
        ("multiple_outputs_carry_reference", {"txid": SYNTHETIC_TXID, "output_pool": 4, "output_index": 0}),
        ("underpaid", {"txid": None, "output_pool": None, "output_index": None}),
        ("underpaid", {"confirmations": 1}),
        ("unmined", {"mined_height": 4_800_010}),
        ("unmined", {"output_pool": None, "output_index": None}),
        ("insufficient_confirmations", {"confirmations": None}),
        ("internal_error", {"confirmations": 1}),
        ("internal_error", {"output_pool": 4, "output_index": 0}),  # identity without txid
    ],
)
def test_invalid_shapes_per_status(reason, over):
    with pytest.raises(ContractError):
        parse_result_dict(good(reason) | over)


def test_error_may_omit_schema_version():
    assert parse_result_dict(good("wallet_db_busy") | {"schema_version": None}).schema_version is None


@pytest.mark.parametrize(
    "text",
    [None, b"{}", "", "not json", "[]", "null", '{"confirmations": NaN}', " " * 5000],
)
def test_bad_text(text):
    with pytest.raises(ContractError):
        parse_result(text)


def test_duplicate_keys_rejected():
    text = synthetic_result("unmined", verified_at=T0)
    with pytest.raises(ContractError):
        parse_result(text[:-1] + ',"status":"confirmed"}')


def test_error_message_has_no_input_values():
    with pytest.raises(ContractError) as e:
        parse_result_dict(good() | {"reason": "SYNTHETIC-SECRET-MEMO"})
    assert "SYNTHETIC-SECRET-MEMO" not in str(e.value)
