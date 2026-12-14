"""Verification service + state machine (E1). Fake reader, SYNTHETIC data only. No wallet, key,
address, transaction or network is involved.

Every test that uses `env` runs twice (E2.2): against `InMemoryVerificationStore` and against
`SqlVerificationStore` on a temporary synthetic SQLite database migrated to head. Tests that need
an operator to ACCEPT a review are restricted to the in-memory store (`memory_only`): the SQL store
refuses acceptance until persistent atomic output claims exist (E2.3); that refusal is tested in
`test_verification_sql_store.py`. Idempotency keys are cryptographically random (`fresh_key`)."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from itertools import product

import pytest

from app.services.verification.contract import REASON_CODES, Retry, VerifierStatus, parse_result
from app.services.verification.intents import (
    WALLET_VERIFIED_MODE,
    InMemoryIntentSource,
    IntentRecord,
    reference_memo,
)
from app.services.verification.reader import (
    SYNTHETIC_TXID,
    FakeReader,
    ReaderTimeout,
    ReaderUnavailable,
    synthetic_result,
)
from app.services.verification.service import (
    IdempotencyConflict,
    IdempotencyKeyInvalid,
    IntentNotFound,
    NotEligible,
    NotInReview,
    OutputAlreadyClaimed,
    OutputClaimsUnavailable,
    OutputIdentityRequired,
    ServiceConfig,
    VerificationDisabled,
    VerificationService,
    VersionConflict,
)
from app.services.verification.state import (
    ALLOWED,
    Actor,
    InvalidTransition,
    VState,
    check_transition,
    decide,
)
from app.services.verification.store import InMemoryVerificationStore
from tests.verification_sql import (  # noqa: F401  (template_db is a fixture sql_db depends on)
    SqlBackedIntents,
    fresh_key,
    make_sql_store,
    sql_db,
    template_db,
)

T0 = datetime(2026, 12, 12, 18, 0, tzinfo=UTC)
REF = "SYNTH0000001"
MEMO = reference_memo(REF)
OTHER_TXID = "7a" * 32


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


def intent(iid="synthetic-intent-1", ref=REF, mode=WALLET_VERIFIED_MODE, created_height=4_800_000, ttl_min=60):
    return IntentRecord(iid, mode, ref, 1_000_000, T0 + timedelta(minutes=ttl_min), created_height)


def res(reason, clock_or_time, **kw):
    t = clock_or_time() if callable(clock_or_time) else clock_or_time
    return synthetic_result(reason, verified_at=t, **kw)


@pytest.fixture(params=["memory", "sql"])
def env(request):
    clock = Clock()
    reader = FakeReader()
    if request.param == "memory":
        store = InMemoryVerificationStore(test_only=True)
        intents = InMemoryIntentSource([intent()])
    else:
        db = request.getfixturevalue("sql_db")
        store = make_sql_store(db, clock=clock)
        request.addfinalizer(store.dispose)
        intents = SqlBackedIntents(db, [intent()])
    ids = iter(f"attempt-{i:04d}" for i in range(10_000))
    svc = VerificationService(
        reader=reader, intents=intents, store=store, clock=clock,
        config=ServiceConfig(enabled=True), new_id=lambda: next(ids),
    )
    return svc, reader, store, intents, clock


def memory_only(store):
    """Operator ACCEPTANCE succeeds only on a store with atomic output claims. The SQL store has
    none before E2.3 and refuses (tested in test_verification_sql_store.py)."""
    if not isinstance(store, InMemoryVerificationStore):
        pytest.skip("operator acceptance needs persistent atomic output claims (E2.3)")


def script(reader, memo, *replies):
    reader.script[memo] = list(replies)


def run(svc, clock, trigger="operator", iid="synthetic-intent-1"):
    out = svc.recheck(iid, trigger)
    clock.advance(seconds=1)
    return out


# --- feature flag / eligibility ---------------------------------------------------------------


def test_disabled_by_default():
    assert ServiceConfig().enabled is False
    svc = VerificationService(reader=FakeReader(), intents=InMemoryIntentSource([intent()]),
                              store=InMemoryVerificationStore(test_only=True))
    for call in (lambda: svc.recheck("synthetic-intent-1", "donor"),
                 lambda: svc.expire_if_due("synthetic-intent-1"),
                 lambda: svc.resolve_review("synthetic-intent-1", accept=True, expected_version=0,
                                            idempotency_key=fresh_key())):
        with pytest.raises(VerificationDisabled):
            call()
    assert svc.reader.calls == []


def test_store_declares_itself_not_persistent():
    assert InMemoryVerificationStore.persistent is False


def test_unknown_intent_and_ineligible_modes(env):
    svc, reader, _, intents, _ = env
    with pytest.raises(IntentNotFound):
        svc.recheck("nope", "donor")
    for mode in ("testnet_manual", "simulated"):
        intents.add(intent(iid=f"legacy-{mode}", mode=mode))
        with pytest.raises(NotEligible):
            svc.recheck(f"legacy-{mode}", "operator")
    with pytest.raises(ValueError):
        svc.recheck("synthetic-intent-1", "browser")
    assert reader.calls == []


def test_request_contains_only_persisted_intent_facts(env):
    svc, reader, _, _, clock = env
    script(reader, MEMO, res("no_output_with_reference", clock))
    run(svc, clock)
    req = reader.calls[0]
    assert (req.reference_memo, req.amount_zat, req.created_height) == (MEMO, 1_000_000, 4_800_000)
    assert req.prior is None and set(vars(req)) == {"reference_memo", "amount_zat", "expires_at", "created_height", "prior"}


def test_missing_created_height_is_not_attempted(env):
    svc, reader, _, intents, clock = env
    intents.add(intent(iid="no-height", created_height=None))
    out = svc.recheck("no-height", "operator")
    assert (out.outcome, out.reason, out.state) == ("not_attempted", "intent_created_height_unknown", VState.AWAITING_PAYMENT)
    assert reader.calls == []


# --- the five verifier statuses ---------------------------------------------------------------


def test_confirmed_result_confirms_and_claims(env):
    svc, reader, store, _, clock = env
    script(reader, MEMO, res("ok", clock))
    out = run(svc, clock)
    rec = svc.record("synthetic-intent-1")
    assert out.state is VState.CONFIRMED and out.outcome == "applied"
    assert rec.confirmation_method == "wallet_verified" and rec.claimed_identity == (SYNTHETIC_TXID, 4, 0)
    assert store.claims == {(SYNTHETIC_TXID, 4, 0): "synthetic-intent-1"}


def test_pending_result(env):
    svc, reader, _, _, clock = env
    script(reader, MEMO, res("unmined", clock))
    assert run(svc, clock).state is VState.PENDING
    rec = svc.record("synthetic-intent-1")
    assert rec.seen_identity == (SYNTHETIC_TXID, 4, 0) and rec.claimed_identity is None


def test_pending_then_confirmed_passes_prior(env):
    svc, reader, _, _, clock = env
    script(reader, MEMO, lambda r: res("insufficient_confirmations", clock, confirmations=3),
           lambda r: res("ok", clock))
    run(svc, clock)
    assert run(svc, clock).state is VState.CONFIRMED
    assert reader.calls[1].prior is not None and reader.calls[1].prior.txid == SYNTHETIC_TXID


def test_not_found_is_not_a_failure(env):
    svc, reader, _, _, clock = env
    script(reader, MEMO, lambda r: res("no_output_with_reference", clock))
    for _ in range(3):
        out = run(svc, clock)
        assert out.state is VState.AWAITING_PAYMENT and out.retry is Retry.LATER


@pytest.mark.parametrize("reason", [c for c, (s, _) in REASON_CODES.items() if s is VerifierStatus.REJECTED])
def test_rejected_goes_to_review_never_confirmed(env, reason):
    svc, reader, _, _, clock = env
    script(reader, MEMO, res(reason, clock))
    out = run(svc, clock)
    rec = svc.record("synthetic-intent-1")
    assert out.state is VState.REVIEW and rec.review_reason == reason and rec.confirmation_method is None


@pytest.mark.parametrize("reason", [c for c, (s, _) in REASON_CODES.items() if s is VerifierStatus.ERROR])
def test_error_belongs_to_the_attempt(env, reason):
    svc, reader, store, _, clock = env
    script(reader, MEMO, res(reason, clock))
    out = run(svc, clock)
    assert out.state is VState.AWAITING_PAYMENT and store.attempts[out.attempt_id].reason == reason
    expected_retry = REASON_CODES[reason][1]
    assert out.retry is expected_retry
    rec = svc.record("synthetic-intent-1")
    assert rec.auto_paused is (expected_retry in (Retry.FIX_INPUT, Retry.OPERATOR))


def test_retryable_error_backs_off_and_resets(env):
    svc, reader, _, _, clock = env
    script(reader, MEMO, lambda r: res("wallet_db_busy", clock))
    delays = []
    for _ in range(7):
        run(svc, clock)
        rec = svc.record("synthetic-intent-1")
        delays.append((rec.next_check_after - clock() + timedelta(seconds=1)).total_seconds())
    assert delays == [30, 60, 120, 240, 480, 600, 600]
    script(reader, MEMO, lambda r: res("no_output_with_reference", clock))
    run(svc, clock)
    rec = svc.record("synthetic-intent-1")
    assert rec.consecutive_retryable == 0 and rec.next_check_after == clock() - timedelta(seconds=1) + timedelta(seconds=30)


def test_sweep_respects_backoff_and_pause(env):
    svc, reader, _, _, clock = env
    script(reader, MEMO, lambda r: res("wallet_db_busy", clock))
    run(svc, clock, "sweep")
    assert run(svc, clock, "sweep").outcome == "not_due"
    clock.advance(seconds=60)
    assert run(svc, clock, "sweep").outcome == "no_change"  # due again: wallet_db_busy recorded
    script(reader, MEMO, lambda r: res("schema_incompatible", clock))
    clock.advance(minutes=20)
    run(svc, clock, "sweep")
    assert run(svc, clock, "sweep").outcome == "paused"
    assert run(svc, clock, "operator").outcome == "no_change"  # operator can still check


# --- reader failures ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "reply, outcome, code",
    [
        (ReaderUnavailable(), "reader_error", "reader_unavailable"),
        (ReaderTimeout(), "reader_error", "reader_timeout"),
        (RuntimeError("SYNTHETIC crash"), "reader_error", "reader_failed"),
        ("not json", "result_invalid", "result_invalid"),
        ('{"status":"confirmed"}', "result_invalid", "result_invalid"),
    ],
)
def test_reader_failures_change_no_state(env, reply, outcome, code):
    svc, reader, _, _, clock = env
    script(reader, MEMO, reply)
    out = run(svc, clock)
    assert (out.outcome, out.reason, out.state) == (outcome, code, VState.AWAITING_PAYMENT)
    assert svc.record("synthetic-intent-1").in_flight_attempt_id is None


def test_unexpected_schema_version_is_refused(env):
    svc, reader, _, _, clock = env
    script(reader, MEMO, res("ok", clock, schema_version="sha256:" + "0" * 64))
    out = run(svc, clock)
    assert (out.reason, out.state) == ("schema_version_unexpected", VState.AWAITING_PAYMENT)


@pytest.mark.parametrize("version", [0, 2])
def test_wrong_contract_version_never_confirms(env, version):
    svc, reader, _, _, clock = env
    script(reader, MEMO, res("ok", clock).replace('"contract_version":1', f'"contract_version":{version}'))
    assert run(svc, clock).state is VState.AWAITING_PAYMENT


def test_unknown_reason_never_confirms(env):
    svc, reader, _, _, clock = env
    script(reader, MEMO, res("ok", clock).replace('"reason":"ok"', '"reason":"ok_v2"'))
    assert run(svc, clock).outcome == "result_invalid"


# --- expiry and late payments ---------------------------------------------------------------


def test_clock_expiry(env):
    svc, _, _, _, clock = env
    assert svc.expire_if_due("synthetic-intent-1").outcome == "no_change"
    clock.advance(minutes=61)
    assert svc.expire_if_due("synthetic-intent-1").state is VState.EXPIRED


def test_not_found_after_expiry_expires(env):
    svc, reader, _, _, clock = env
    clock.advance(minutes=61)
    script(reader, MEMO, res("intent_expired_unpaid", clock))
    assert run(svc, clock).state is VState.EXPIRED


@pytest.mark.parametrize("reason", ["ok", "unmined", "intent_expired_payment_needs_review"])
def test_late_payment_on_expired_intent_goes_to_review(env, reason):
    svc, reader, store, _, clock = env
    clock.advance(minutes=61)
    svc.expire_if_due("synthetic-intent-1")
    script(reader, MEMO, res(reason, clock))
    out = run(svc, clock)
    rec = svc.record("synthetic-intent-1")
    assert out.state is VState.REVIEW and rec.review_reason == "late_payment_after_expiry"
    assert rec.confirmation_method is None and store.claims == {}


def test_late_confirmed_result_before_clock_expiry_ran_still_not_confirmed(env):
    svc, reader, _, _, clock = env
    clock.advance(minutes=90)  # expired by wall clock, state still awaiting_payment
    script(reader, MEMO, res("ok", clock))
    assert run(svc, clock).state is VState.REVIEW


def test_payment_seen_pending_before_expiry_may_confirm_after(env):
    svc, reader, _, _, clock = env
    script(reader, MEMO, lambda r: res("unmined", clock), lambda r: res("ok", clock))
    run(svc, clock)
    clock.advance(minutes=90)
    assert run(svc, clock).state is VState.CONFIRMED


# --- disappearance / reorg -------------------------------------------------------------------


def _confirm(svc, reader, clock):
    script(reader, MEMO, res("ok", clock))
    assert run(svc, clock).state is VState.CONFIRMED


@pytest.mark.parametrize(
    "reason, kw, review",
    [
        ("no_output_with_reference", {}, "confirmed_payment_missing"),
        ("ok", {"txid": OTHER_TXID}, "confirmed_payment_moved"),
        ("ok", {"output_index": 1}, "confirmed_payment_moved"),
        ("unmined", {}, "confirmed_payment_not_final"),
        ("underpaid", {}, "confirmed_payment_rejected"),
        ("previously_seen_payment_disappeared", {}, "confirmed_payment_reorg"),
        ("reorg_detected_payment_moved", {}, "confirmed_payment_reorg"),
    ],
)
def test_confirmed_payment_changing_goes_to_review(env, reason, kw, review):
    svc, reader, store, _, clock = env
    _confirm(svc, reader, clock)
    script(reader, MEMO, res(reason, clock, **kw))
    out = run(svc, clock)
    rec = svc.record("synthetic-intent-1")
    assert out.state is VState.REVIEW and rec.review_reason == review
    assert store.claims[(SYNTHETIC_TXID, 4, 0)] == "synthetic-intent-1"  # claim kept
    assert store.audit[-1].from_state == "confirmed" and store.audit[-1].to_state == "review"


@pytest.mark.parametrize("reason", ["wallet_db_busy", "server_tip_stale", "schema_incompatible", "internal_error"])
def test_transient_errors_do_not_unconfirm(env, reason):
    svc, reader, _, _, clock = env
    _confirm(svc, reader, clock)
    script(reader, MEMO, res(reason, clock))
    assert run(svc, clock).state is VState.CONFIRMED


def test_same_confirmation_again_is_no_change(env):
    svc, reader, store, _, clock = env
    _confirm(svc, reader, clock)
    n = len(store.audit)
    script(reader, MEMO, lambda r: res("ok", clock))
    assert run(svc, clock).outcome == "no_change" and len(store.audit) == n


@pytest.mark.parametrize(
    "reply, review",
    [
        ("no_output_with_reference", "pending_payment_missing"),
        ("previously_mined_tx_now_unmined", "pending_payment_reorg"),
        ("chain_rolled_back_since_last_check", "pending_payment_reorg"),
    ],
)
def test_pending_payment_disappearing_goes_to_review(env, reply, review):
    svc, reader, _, _, clock = env
    script(reader, MEMO, lambda r: res("unmined", clock), lambda r: res(reply, clock))
    run(svc, clock)
    assert run(svc, clock).state is VState.REVIEW
    assert svc.record("synthetic-intent-1").review_reason == review


def test_pending_identity_change_goes_to_review(env):
    svc, reader, _, _, clock = env
    script(reader, MEMO, lambda r: res("unmined", clock), lambda r: res("ok", clock, output_index=2))
    run(svc, clock)
    assert run(svc, clock).state is VState.REVIEW
    assert svc.record("synthetic-intent-1").review_reason == "payment_identity_changed"


# --- output identity claims ----------------------------------------------------------------


def test_one_output_cannot_confirm_two_intents(env):
    svc, reader, store, intents, clock = env
    memory_only(store)
    intents.add(intent(iid="synthetic-intent-2", ref="SYNTH0000002"))
    script(reader, MEMO, res("ok", clock))
    script(reader, reference_memo("SYNTH0000002"), res("ok", clock))  # same synthetic identity
    assert run(svc, clock).state is VState.CONFIRMED
    out = run(svc, clock, iid="synthetic-intent-2")
    assert out.state is VState.REVIEW
    assert svc.record("synthetic-intent-2").review_reason == "output_already_claimed"
    assert store.claims == {(SYNTHETIC_TXID, 4, 0): "synthetic-intent-1"}
    with pytest.raises(OutputAlreadyClaimed):
        svc.resolve_review("synthetic-intent-2", accept=True, expected_version=out.version,
                           idempotency_key=fresh_key())


def test_same_txid_different_index_or_pool_are_distinct(env):
    svc, reader, store, intents, clock = env
    intents.add(intent(iid="i2", ref="SYNTH0000002"))
    script(reader, MEMO, res("ok", clock, output_index=0))
    script(reader, reference_memo("SYNTH0000002"), res("ok", clock, output_index=1))
    run(svc, clock)
    assert run(svc, clock, iid="i2").state is VState.CONFIRMED
    assert len(store.claims) == 2


def test_concurrent_confirmations_of_one_output_claim_once(env):
    svc, reader, store, intents, clock = env
    ids = [f"race-{i}" for i in range(8)]
    for i, iid in enumerate(ids):
        intents.add(intent(iid=iid, ref=f"SYNTHRACE{i:03d}"))
        script(reader, reference_memo(f"SYNTHRACE{i:03d}"), res("ok", clock))
    barrier = threading.Barrier(len(ids))

    def go(iid):
        barrier.wait()
        svc.recheck(iid, "operator")

    threads = [threading.Thread(target=go, args=(i,)) for i in ids]
    [t.start() for t in threads]
    [t.join() for t in threads]
    states = [svc.record(i).state for i in ids]
    assert states.count(VState.CONFIRMED) == 1 and states.count(VState.REVIEW) == 7
    assert len(store.claims) == 1


# --- idempotency, duplicates, stale results -------------------------------------------------


def test_duplicate_requests_while_in_flight_join(env):
    svc, reader, _, _, clock = env
    inner = []

    def slow(req):
        inner.append(svc.recheck("synthetic-intent-1", "donor"))
        inner.append(svc.recheck("synthetic-intent-1", "operator"))
        return res("ok", clock)

    script(reader, MEMO, slow)
    out = svc.recheck("synthetic-intent-1", "donor")
    assert [o.outcome for o in inner] == ["in_progress", "in_progress"]
    assert inner[0].attempt_id == out.attempt_id and len(reader.calls) == 1


def test_concurrent_rechecks_call_reader_once(env):
    svc, reader, store, _, clock = env
    gate = threading.Event()

    def slow(req):
        gate.wait(5)
        return res("ok", clock)

    script(reader, MEMO, slow)
    outs = []
    threads = [threading.Thread(target=lambda: outs.append(svc.recheck("synthetic-intent-1", "donor"))) for _ in range(10)]
    [t.start() for t in threads]
    import time
    deadline = time.monotonic() + 5
    while len(outs) < 9 and time.monotonic() < deadline:
        time.sleep(0.001)
    gate.set()
    [t.join() for t in threads]
    assert len(reader.calls) == 1 and len(store.attempts) == 1
    assert sorted(o.outcome for o in outs).count("in_progress") == 9
    assert sum(1 for e in store.audit if e.to_state == "confirmed") == 1


def test_donor_cooldown(env):
    svc, reader, _, _, clock = env
    script(reader, MEMO, lambda r: res("no_output_with_reference", clock))
    svc.recheck("synthetic-intent-1", "donor")
    assert svc.recheck("synthetic-intent-1", "donor").outcome == "cooldown"
    clock.advance(seconds=16)
    assert svc.recheck("synthetic-intent-1", "donor").outcome == "no_change"
    assert len(reader.calls) == 2


def test_stale_result_after_lease_expiry_is_discarded(env):
    svc, reader, store, _, clock = env
    newer = []

    def slow(req):
        clock.advance(seconds=31)  # lease expires; a second attempt starts and finishes first
        script(reader, MEMO, lambda r: res("unmined", clock))
        newer.append(svc.recheck("synthetic-intent-1", "operator"))
        return res("ok", T0)  # the slow reply describes an OLDER snapshot

    script(reader, MEMO, slow)
    out = svc.recheck("synthetic-intent-1", "operator")
    assert newer[0].state is VState.PENDING and out.outcome == "stale_discarded"
    assert svc.record("synthetic-intent-1").state is VState.PENDING and store.claims == {}


def test_result_older_than_last_applied_is_discarded(env):
    svc, reader, _, _, clock = env
    script(reader, MEMO, lambda r: res("unmined", clock))
    run(svc, clock)
    script(reader, MEMO, res("ok", T0 - timedelta(minutes=5)))
    assert run(svc, clock).outcome == "stale_discarded"
    assert svc.record("synthetic-intent-1").state is VState.PENDING


def test_result_after_concurrent_state_change_is_discarded(env):
    svc, reader, store, _, clock = env
    script(reader, MEMO, res("underpaid", clock))
    run(svc, clock)
    version = svc.record("synthetic-intent-1").version

    def operator_acts_meanwhile(req):
        svc.resolve_review("synthetic-intent-1", accept=False, expected_version=version,
                           idempotency_key=fresh_key())
        return res("ok", clock)

    script(reader, MEMO, operator_acts_meanwhile)
    out = run(svc, clock)
    assert out.outcome == "stale_discarded" and svc.record("synthetic-intent-1").state is VState.EXPIRED


# --- operator review ----------------------------------------------------------------------


def _to_review(svc, reader, clock, reason="overpaid_needs_review"):
    script(reader, MEMO, res(reason, clock))
    out = run(svc, clock)
    assert out.state is VState.REVIEW
    return out.version


def test_operator_accepts_review(env):
    svc, reader, store, _, clock = env
    memory_only(store)
    v = _to_review(svc, reader, clock)
    out = svc.resolve_review("synthetic-intent-1", accept=True, expected_version=v, idempotency_key=fresh_key())
    rec = svc.record("synthetic-intent-1")
    assert out.state is VState.CONFIRMED and rec.confirmation_method == "operator_reviewed"
    assert store.claims == {(SYNTHETIC_TXID, 4, 0): "synthetic-intent-1"}


def test_operator_declines_review(env):
    svc, reader, _, _, clock = env
    v = _to_review(svc, reader, clock)
    out = svc.resolve_review("synthetic-intent-1", accept=False, expected_version=v, idempotency_key=fresh_key())
    assert out.state is VState.EXPIRED


def test_operator_idempotency_key(env):
    svc, reader, store, _, clock = env
    memory_only(store)
    v = _to_review(svc, reader, clock)
    ik = fresh_key()
    a = svc.resolve_review("synthetic-intent-1", accept=True, expected_version=v, idempotency_key=ik)
    b = svc.resolve_review("synthetic-intent-1", accept=True, expected_version=v, idempotency_key=ik)
    assert a == b and sum(1 for e in store.audit if e.actor == "operator") == 1
    with pytest.raises(IdempotencyConflict):
        svc.resolve_review("synthetic-intent-1", accept=False, expected_version=v, idempotency_key=ik)


def test_operator_version_conflict(env):
    svc, reader, _, _, clock = env
    v = _to_review(svc, reader, clock)
    with pytest.raises(VersionConflict):
        svc.resolve_review("synthetic-intent-1", accept=True, expected_version=v - 1, idempotency_key=fresh_key())
    assert svc.record("synthetic-intent-1").state is VState.REVIEW


def test_operator_cannot_act_outside_review(env):
    svc, reader, _, _, clock = env
    script(reader, MEMO, res("unmined", clock))
    out = run(svc, clock)
    with pytest.raises(NotInReview):
        svc.resolve_review("synthetic-intent-1", accept=True, expected_version=out.version, idempotency_key=fresh_key())
    with pytest.raises(IntentNotFound):
        svc.resolve_review("never-checked", accept=True, expected_version=0, idempotency_key=fresh_key())


@pytest.mark.parametrize("bad", [dict(accept="yes"), dict(accept=1), dict(expected_version="0"), dict(idempotency_key="short")])
def test_operator_input_types(env, bad):
    svc, reader, _, _, clock = env
    v = _to_review(svc, reader, clock)
    kw = dict(accept=True, expected_version=v, idempotency_key=fresh_key()) | bad
    with pytest.raises(ValueError):
        svc.resolve_review("synthetic-intent-1", **kw)


def test_results_do_not_change_review(env):
    svc, reader, _, _, clock = env
    _to_review(svc, reader, clock)
    script(reader, MEMO, res("ok", clock))
    assert run(svc, clock).state is VState.REVIEW


# --- transition table --------------------------------------------------------------------


def test_transition_table_is_exactly_the_documented_one():
    A, P, R, C, X = (VState.AWAITING_PAYMENT, VState.PENDING, VState.REVIEW, VState.CONFIRMED, VState.EXPIRED)
    V, K, O = Actor.VERIFIER, Actor.CLOCK, Actor.OPERATOR
    assert ALLOWED == {(A, P, V), (A, C, V), (A, R, V), (A, X, V), (A, X, K), (P, C, V), (P, R, V),
                       (X, R, V), (C, R, V), (R, C, O), (R, X, O)}


def test_every_other_transition_is_refused():
    for src, dst, actor in product(VState, VState, Actor):
        if src is dst or (src, dst, actor) in ALLOWED:
            check_transition(src, dst, actor)
        else:
            with pytest.raises(InvalidTransition):
                check_transition(src, dst, actor)


def test_only_verifier_and_operator_can_reach_confirmed():
    assert {a for (_, d, a) in ALLOWED if d is VState.CONFIRMED} == {Actor.VERIFIER, Actor.OPERATOR}
    assert not any(s is VState.EXPIRED and d is VState.CONFIRMED for (s, d, _) in ALLOWED)
    assert not any(s is VState.CONFIRMED and d is not VState.REVIEW for (s, d, _) in ALLOWED)


def test_decide_never_confirms_without_a_confirmed_result():
    for code, state, expired, claimed in product(REASON_CODES, VState, (False, True), (False, True)):
        r = parse_result(synthetic_result(code, verified_at=T0))
        d = decide(state, r, seen=None, intent_expired=expired, claimed_by_other=claimed)
        if d.new_state is VState.CONFIRMED and state is not VState.CONFIRMED:
            assert code == "ok" and not claimed and state in (VState.AWAITING_PAYMENT, VState.PENDING)
            # an intent never seen before expiry is never confirmed after it (rule 6)
            assert not (expired and state is VState.AWAITING_PAYMENT)
        if code != "ok":
            assert d.claim is None


def test_audit_entries_carry_no_payment_data(env):
    svc, reader, store, _, clock = env
    _confirm(svc, reader, clock)
    for e in store.audit:
        text = repr(e)
        assert SYNTHETIC_TXID not in text and REF not in text and MEMO not in text


# --- E2.2: operator acceptance needs one valid, unambiguous output identity (U5) -----------------


def _assert_untouched_review(svc, store, before_audit):
    rec = svc.record("synthetic-intent-1")
    assert rec.state is VState.REVIEW and rec.claimed_identity is None and rec.confirmation_method is None
    assert len(store.audit) == before_audit and store.claims == {}


def test_acceptance_without_an_identity_is_refused_on_every_store(env):
    svc, reader, store, _, clock = env
    v = _to_review(svc, reader, clock, "multiple_outputs_carry_reference")
    assert svc.record("synthetic-intent-1").seen_identity is None
    n, key = len(store.audit), fresh_key()
    with pytest.raises(OutputIdentityRequired):
        svc.resolve_review("synthetic-intent-1", accept=True, expected_version=v, idempotency_key=key)
    _assert_untouched_review(svc, store, n)
    # the refusal did not consume the key
    assert svc.resolve_review("synthetic-intent-1", accept=False, expected_version=v,
                              idempotency_key=key).state is VState.EXPIRED


def test_acceptance_with_an_ambiguous_identity_is_refused_on_every_store(env):
    svc, reader, store, _, clock = env
    script(reader, MEMO, res("unmined", clock))
    run(svc, clock)
    script(reader, MEMO, res("unmined", clock, output_index=1))  # a second, different output
    out = run(svc, clock)
    assert out.state is VState.REVIEW and svc.record("synthetic-intent-1").review_reason == "payment_identity_changed"
    n = len(store.audit)
    with pytest.raises(OutputIdentityRequired):
        svc.resolve_review("synthetic-intent-1", accept=True, expected_version=out.version, idempotency_key=fresh_key())
    _assert_untouched_review(svc, store, n)


@pytest.mark.parametrize("bad", [
    ("AB" * 32, 4, 0),  # uppercase txid
    ("ab" * 31, 4, 0),  # short txid
    ("zz" * 32, 4, 0),  # not hex
    ("ab" * 32, 3, 0),  # not the Ironwood pool
    ("ab" * 32, 4, -1),
    ("ab" * 32, 4, 2**31 + 1),
    ("ab" * 32, 4, True),  # bool is not an output index
    ("ab" * 32, 4),  # wrong arity
    ["ab" * 32, 4, 0],  # not a tuple
])
def test_acceptance_with_a_malformed_identity_is_refused(env, bad):
    # Memory store only: the SQL store refuses to persist a malformed identity at all
    # (test_verification_sql_store.py::test_invalid_record_values_are_refused_before_writing).
    svc, reader, store, _, clock = env
    memory_only(store)
    v = _to_review(svc, reader, clock)
    store.records["synthetic-intent-1"].seen_identity = bad  # simulated corruption
    n = len(store.audit)
    with pytest.raises(OutputIdentityRequired):
        svc.resolve_review("synthetic-intent-1", accept=True, expected_version=v, idempotency_key=fresh_key())
    _assert_untouched_review(svc, store, n)


def test_acceptance_refused_when_identity_disagrees_with_latest_result(env):
    svc, reader, store, _, clock = env
    memory_only(store)
    v = _to_review(svc, reader, clock)
    store.records["synthetic-intent-1"].seen_identity = (OTHER_TXID, 4, 0)  # not what the verifier last saw
    with pytest.raises(OutputIdentityRequired):
        svc.resolve_review("synthetic-intent-1", accept=True, expected_version=v, idempotency_key=fresh_key())
    _assert_untouched_review(svc, store, len(store.audit))


def test_acceptance_refused_by_a_store_without_atomic_claims(env):
    svc, reader, store, _, clock = env
    v = _to_review(svc, reader, clock)
    if isinstance(store, InMemoryVerificationStore):  # make the in-memory store decline too
        store.supports_operator_acceptance = False
    n = len(store.audit)
    with pytest.raises(OutputClaimsUnavailable):
        svc.resolve_review("synthetic-intent-1", accept=True, expected_version=v, idempotency_key=fresh_key())
    _assert_untouched_review(svc, store, n)


def test_store_without_the_capability_flag_fails_closed():
    class LegacyStore(InMemoryVerificationStore):
        pass
    del_attr = LegacyStore(test_only=True)
    LegacyStore.supports_operator_acceptance = property(lambda self: "yes")  # truthy but not True
    clock = Clock()
    reader = FakeReader()
    svc = VerificationService(reader=reader, intents=InMemoryIntentSource([intent()]), store=del_attr,
                              clock=clock, config=ServiceConfig(enabled=True))
    v = _to_review(svc, reader, clock)
    with pytest.raises(OutputClaimsUnavailable):
        svc.resolve_review("synthetic-intent-1", accept=True, expected_version=v, idempotency_key=fresh_key())


# --- E2.2: idempotency key format (U4) ------------------------------------------------------------

ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


@pytest.mark.parametrize("bad, problem", [
    ("", "missing"),
    (None, "missing"),
    (b"x" * 43, "missing"),
    ("short", "wrong_length"),
    ("synthetic-key-a", "wrong_length"),
    ("a" * 64, "wrong_length"),  # a hex digest is not the documented format
    ("A" * 43, "low_entropy"),
    (ALPHABET[:42] + "A", "predictable"),  # alphabet sequence
    (ALPHABET[42::-1].replace(ALPHABET[0], "A")[:42] + "A", "predictable"),
    ("aZ3_bY4-cX5qdW6reV7sfU8tgT9uhS" + "aZ3_bY4-" + "jQ2xA", "predictable"),  # repeated block
    ("x" * 21 + "abcdefghijKLMNOPQRSTU" + "A", "low_entropy"),
    ("aZ3+bY4/cX5=dW6@eV7!fU8#gT9$hS0%iR1^jQ2&kmA", "malformed"),  # not base64url
    ("aZ3_bY4-cX5qdW6reV7sfU8tgT9uhS0viR1wjQ2xkmB", "malformed"),  # impossible last character
    (" " + "aZ3_bY4-cX5qdW6reV7sfU8tgT9uhS0viR1wjQ2xA", "wrong_length"),
])
def test_invalid_idempotency_keys_are_refused(env, bad, problem):
    from app.services.verification.idempotency import idempotency_key_problem
    svc, reader, store, _, clock = env
    v = _to_review(svc, reader, clock)
    assert idempotency_key_problem(bad) == problem
    with pytest.raises(IdempotencyKeyInvalid) as err:
        svc.resolve_review("synthetic-intent-1", accept=False, expected_version=v, idempotency_key=bad)
    assert err.value.code == "idempotency_key_invalid" and err.value.problem == problem
    if isinstance(bad, str) and bad:
        assert bad not in str(err.value)  # the key is never echoed
    assert isinstance(err.value, ValueError)  # E1 callers catching ValueError still do
    assert svc.record("synthetic-intent-1").state is VState.REVIEW


def test_random_keys_are_accepted():
    from app.services.verification.idempotency import idempotency_key_problem, new_idempotency_key
    keys = [new_idempotency_key() for _ in range(20_000)]
    assert all(len(k) == 43 for k in keys)
    assert sum(idempotency_key_problem(k) is not None for k in keys) == 0


# --- E2.2: concurrent first use of one key --------------------------------------------------------


def test_identical_first_requests_racing_produce_one_outcome(env):
    svc, reader, store, _, clock = env
    v = _to_review(svc, reader, clock)
    key, barrier, results, errors = fresh_key(), threading.Barrier(8), [], []

    def go():
        barrier.wait()
        try:
            results.append(svc.resolve_review("synthetic-intent-1", accept=False, expected_version=v,
                                              idempotency_key=key))
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == [] and len(results) == 8 and len(set(results)) == 1
    assert results[0].state is VState.EXPIRED and results[0].outcome == "operator_resolved"
    assert sum(1 for e in store.audit if e.actor == "operator") == 1
    # a later retry still returns the stored outcome
    assert svc.resolve_review("synthetic-intent-1", accept=False, expected_version=v, idempotency_key=key) == results[0]


def test_one_key_racing_for_two_different_requests_conflicts(env):
    svc, reader, store, intents, clock = env
    intents.add(intent(iid="synthetic-intent-2", ref="SYNTH0000002"))
    script(reader, MEMO, res("underpaid", clock))
    script(reader, reference_memo("SYNTH0000002"), res("underpaid", clock))
    v1, v2 = run(svc, clock).version, run(svc, clock, iid="synthetic-intent-2").version
    key, barrier, done, conflicts = fresh_key(), threading.Barrier(2), [], []

    def go(iid, v):
        barrier.wait()
        try:
            done.append(svc.resolve_review(iid, accept=False, expected_version=v, idempotency_key=key))
        except IdempotencyConflict:
            conflicts.append(iid)

    threads = [threading.Thread(target=go, args=a) for a in (("synthetic-intent-1", v1), ("synthetic-intent-2", v2))]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(done) == 1 and len(conflicts) == 1 and done[0].intent_id != conflicts[0]
    assert svc.record(conflicts[0]).state is VState.REVIEW
    assert sum(1 for e in store.audit if e.actor == "operator") == 1
