"""SqlIntentSource and the persisted creation height (Phase E2.2, decisions U2 and Q6).

`created_height` is stored in `donation_verifications.created_height` (migration 0002), read
through a LEFT JOIN, never written by the reader and never changed once set. Temporary synthetic
SQLite databases only; fake reader; no wallet, key, address, transaction or network."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.models import DonationIntent
from app.services.verification.contract import MAX_BLOCK_HEIGHT
from app.services.verification.intents import (
    CREATED_HEIGHT_MARGIN,
    WALLET_VERIFIED_MODE,
    InMemoryIntentSource,
    IntentRecord,
    SqlIntentSource,
    created_height_for_tip,
    reference_memo,
    register_wallet_verified_intent,
)
from app.services.verification.reader import FakeReader, synthetic_result
from app.services.verification.service import IntentNotFound, ServiceConfig, VerificationService
from app.services.verification.state import VState
from app.services.verification.store import InMemoryVerificationStore
from tests.verification_sql import make_sql_store, rows, sql_db, template_db  # noqa: F401

T0 = datetime(2026, 12, 12, 18, 0, tzinfo=UTC)
TIP = 4_800_010


@pytest.fixture
def sf(sql_db):
    engine = create_engine(f"sqlite:///{sql_db.as_posix()}")

    @event.listens_for(engine, "connect")
    def _fk(dbapi_conn, _record):
        dbapi_conn.execute("PRAGMA foreign_keys = ON")

    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def add_intent(sf, iid: str, *, mode: str = WALLET_VERIFIED_MODE, ttl_min: int = 60) -> str:
    """A synthetic donation_intents row. Returns its reference."""
    ref = hashlib.sha256(iid.encode()).hexdigest()[:12].upper()
    with sf() as db:
        db.add(DonationIntent(id=iid, campaign_id="synthetic-campaign", amount_zat=1_000_000, network="testnet",
                              mode=mode, reference=ref, status="awaiting_payment", created_at=T0,
                              expires_at=T0 + timedelta(minutes=ttl_min), receipt_token_hash="0" * 64))
        db.commit()
    return ref


def register(sf, iid: str, tip: int = TIP) -> int:
    with sf() as db:
        h = register_wallet_verified_intent(db, iid, observed_tip_height=tip, now=T0)
        db.commit()
    return h


def raw_verification_row(db_path, iid: str, created_height) -> None:
    """Simulate a corrupt row the application could never write (CHECK constraints bypassed)."""
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute("INSERT INTO donation_verifications (intent_id, state, created_height, created_at, updated_at) "
                     "VALUES (?, 'awaiting_payment', ?, '2026-12-12 18:00:00.000000', '2026-12-12 18:00:00.000000')",
                     (iid, created_height))
        conn.commit()
    finally:
        conn.close()


# --- creation-height margin (Q6) ------------------------------------------------------------------


def test_margin_is_ten_blocks_and_never_goes_below_one():
    assert CREATED_HEIGHT_MARGIN == 10
    assert created_height_for_tip(TIP) == TIP - 10
    assert created_height_for_tip(12) == 2
    assert created_height_for_tip(11) == 1
    assert created_height_for_tip(5) == 1
    assert created_height_for_tip(MAX_BLOCK_HEIGHT) == MAX_BLOCK_HEIGHT - 10


@pytest.mark.parametrize("tip", [0, -1, True, MAX_BLOCK_HEIGHT + 1, "4800010", 4_800_010.0, None])
def test_invalid_observed_tip_is_refused(tip):
    with pytest.raises(ValueError):
        created_height_for_tip(tip)


def test_margin_is_applied_exactly_once_end_to_end(sf, sql_db):
    ref = add_intent(sf, "intent-once")
    assert register(sf, "intent-once") == TIP - CREATED_HEIGHT_MARGIN
    assert SqlIntentSource(sf).get("intent-once").created_height == TIP - CREATED_HEIGHT_MARGIN
    reader = FakeReader()
    reader.script[reference_memo(ref)] = [synthetic_result("unmined", verified_at=T0)]
    store = make_sql_store(sql_db, clock=lambda: T0)
    try:
        svc = VerificationService(reader=reader, intents=SqlIntentSource(sf), store=store,
                                  config=ServiceConfig(enabled=True), clock=lambda: T0)
        assert svc.recheck("intent-once", "operator").state is VState.PENDING
        assert [r.created_height for r in reader.calls] == [TIP - CREATED_HEIGHT_MARGIN]  # not TIP - 20
    finally:
        store.dispose()


# --- SqlIntentSource ------------------------------------------------------------------------------


def test_valid_persisted_creation_height(sf):
    add_intent(sf, "intent-valid")
    register(sf, "intent-valid")
    got = SqlIntentSource(sf).get("intent-valid")
    assert got == IntentRecord("intent-valid", WALLET_VERIFIED_MODE, got.reference, 1_000_000,
                               T0 + timedelta(minutes=60), TIP - 10)
    assert got.expires_at.tzinfo is not None and got.eligible


def test_missing_creation_height_is_none(sf, sql_db):
    add_intent(sf, "intent-no-row")
    add_intent(sf, "intent-null")
    raw_verification_row(sql_db, "intent-null", None)
    src = SqlIntentSource(sf)
    assert src.get("intent-no-row").created_height is None
    assert src.get("intent-null").created_height is None


def test_intent_not_found(sf):
    assert SqlIntentSource(sf).get("no-such-intent") is None
    svc = VerificationService(reader=FakeReader(), intents=SqlIntentSource(sf), store=InMemoryVerificationStore(test_only=True),
                              config=ServiceConfig(enabled=True))
    with pytest.raises(IntentNotFound):
        svc.recheck("no-such-intent", "operator")


def test_each_intent_maps_to_its_own_verification_row(sf, sql_db):
    for iid in ("map-1", "map-10", "map-2", "map-3"):
        add_intent(sf, iid)
    register(sf, "map-1", tip=4_800_100)
    register(sf, "map-10", tip=4_900_100)
    raw_verification_row(sql_db, "map-3", None)
    add_intent(sf, "legacy-1", mode="testnet_manual")
    src = SqlIntentSource(sf)
    assert src.get("map-1").created_height == 4_800_090
    assert src.get("map-10").created_height == 4_900_090
    assert src.get("map-2").created_height is None  # no row: never borrows another intent's height
    assert src.get("map-3").created_height is None
    legacy = src.get("legacy-1")
    assert legacy.created_height is None and not legacy.eligible


def test_reading_writes_nothing(sf, sql_db):
    add_intent(sf, "intent-ro")
    register(sf, "intent-ro")
    before = sql_db.read_bytes()
    for _ in range(3):
        SqlIntentSource(sf).get("intent-ro")
        SqlIntentSource(sf).get("missing")
    assert sql_db.read_bytes() == before


@pytest.mark.parametrize("stored", [0, -5, MAX_BLOCK_HEIGHT + 1, 4_800_000.5, "abc"])
def test_invalid_stored_height_is_passed_through_unchanged(sf, sql_db, stored):
    add_intent(sf, "intent-bad")
    raw_verification_row(sql_db, "intent-bad", stored)
    assert SqlIntentSource(sf).get("intent-bad").created_height == stored  # never "repaired"


@pytest.mark.parametrize("stored", [0, -5, MAX_BLOCK_HEIGHT + 1, 4_800_000.5, "abc"])
def test_invalid_stored_height_fails_closed(sf, sql_db, stored):
    ref = add_intent(sf, "intent-bad")
    raw_verification_row(sql_db, "intent-bad", stored)
    reader = FakeReader()
    reader.script[reference_memo(ref)] = [synthetic_result("ok", verified_at=T0)]
    store = make_sql_store(sql_db, clock=lambda: T0)
    try:
        svc = VerificationService(reader=reader, intents=SqlIntentSource(sf), store=store,
                                  config=ServiceConfig(enabled=True), clock=lambda: T0)
        out = svc.recheck("intent-bad", "operator")
        assert (out.outcome, out.reason, out.state) == ("not_attempted", "intent_created_height_unusable",
                                                        VState.AWAITING_PAYMENT)
        assert reader.calls == []  # the replay guard is never bypassed: no reader call at all
        rec = svc.record("intent-bad")
        assert rec.auto_paused is True and rec.next_check_after is None  # waits for an operator
        assert rows(sql_db, "SELECT reason, outcome FROM verification_attempts") == [
            ("intent_created_height_unusable", "not_attempted")]
    finally:
        store.dispose()


def test_missing_height_through_sql_source_never_calls_the_reader(sf, sql_db):
    ref = add_intent(sf, "intent-unknown")
    reader = FakeReader()
    reader.script[reference_memo(ref)] = [synthetic_result("ok", verified_at=T0)]
    store = make_sql_store(sql_db, clock=lambda: T0)
    try:
        svc = VerificationService(reader=reader, intents=SqlIntentSource(sf), store=store,
                                  config=ServiceConfig(enabled=True), clock=lambda: T0)
        out = svc.recheck("intent-unknown", "operator")
        assert (out.outcome, out.reason) == ("not_attempted", "intent_created_height_unknown")
        assert reader.calls == []
        # the lazily created verification row carries no height and the source still reads None
        assert rows(sql_db, "SELECT created_height FROM donation_verifications") == [(None,)]
        assert SqlIntentSource(sf).get("intent-unknown").created_height is None
    finally:
        store.dispose()


@pytest.mark.parametrize("height", [0, -1, MAX_BLOCK_HEIGHT + 1, True, "4800000", 4_800_000.0])
def test_unusable_height_from_any_source_fails_closed(height):
    rec = IntentRecord("i", WALLET_VERIFIED_MODE, "SYNTH0000001", 1_000_000, T0 + timedelta(hours=1), height)
    reader = FakeReader()
    svc = VerificationService(reader=reader, intents=InMemoryIntentSource([rec]), store=InMemoryVerificationStore(test_only=True),
                              config=ServiceConfig(enabled=True), clock=lambda: T0)
    out = svc.recheck("i", "operator")
    assert (out.outcome, out.reason) == ("not_attempted", "intent_created_height_unusable")
    assert reader.calls == []


# --- immutability ---------------------------------------------------------------------------------


def test_creation_height_is_immutable(sf, sql_db):
    ref = add_intent(sf, "intent-fixed")
    register(sf, "intent-fixed")
    with pytest.raises(ValueError, match="never changes"):
        register(sf, "intent-fixed", tip=TIP + 500)
    conn = sqlite3.connect(sql_db)
    try:
        conn.execute("UPDATE donation_verifications SET created_height = created_height")  # same value: allowed
        with pytest.raises(sqlite3.DatabaseError, match="immutable"):
            conn.execute("UPDATE donation_verifications SET created_height = 4800001")
        with pytest.raises(sqlite3.DatabaseError, match="immutable"):
            conn.execute("UPDATE donation_verifications SET created_height = NULL")
    finally:
        conn.close()
    # A full verification run rewrites the row many times and never touches the height.
    reader = FakeReader()
    reader.script[reference_memo(ref)] = [synthetic_result("unmined", verified_at=T0),
                                          synthetic_result("ok", verified_at=T0 + timedelta(seconds=1))]
    now = [T0]
    store = make_sql_store(sql_db, clock=lambda: now[0])
    try:
        svc = VerificationService(reader=reader, intents=SqlIntentSource(sf), store=store,
                                  config=ServiceConfig(enabled=True), clock=lambda: now[0])
        svc.recheck("intent-fixed", "operator")
        now[0] += timedelta(seconds=30)
        assert svc.recheck("intent-fixed", "operator").state is VState.CONFIRMED
    finally:
        store.dispose()
    assert rows(sql_db, "SELECT created_height, row_revision > 0 FROM donation_verifications") == [(TIP - 10, 1)]


@pytest.mark.parametrize("mode", ["testnet_manual", "simulated"])
def test_only_wallet_verified_intents_can_be_registered(sf, mode):
    add_intent(sf, "intent-legacy", mode=mode)
    with pytest.raises(ValueError, match="wallet-verified"):
        register(sf, "intent-legacy")
    with pytest.raises(ValueError, match="wallet-verified"):
        register(sf, "intent-does-not-exist")


def test_no_route_registers_intents_or_sets_a_height():
    from pathlib import Path
    app_dir = Path(__file__).resolve().parent.parent / "app"
    callers = [p.name for p in app_dir.rglob("*.py")
               if "register_wallet_verified_intent(" in p.read_text(encoding="utf-8") and p.name != "intents.py"]
    assert callers == []
