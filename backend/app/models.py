"""Database models.

Privacy boundary: nothing in these tables identifies a donor or a beneficiary.
- Donation intents hold an amount, a random reference and a *hash* of the donor's receipt token.
- Credential records hold only a credential id, type and timestamps — never the claims.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    DDL,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from .db import Base


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    official_url: Mapped[str] = mapped_column(String(500))
    headquarters: Mapped[str] = mapped_column(String(120))
    operating_regions: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text)
    # official_source_verified | organization_verified | unverified
    verification_status: Mapped[str] = mapped_column(String(40))
    source_checked_at: Mapped[str | None] = mapped_column(String(10), nullable=True)
    source_check_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    official_donation_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Whether the organization has given VEILCARE written authorization to process donations.
    veilcare_authorized: Mapped[bool] = mapped_column(Boolean, default=False)

    campaigns: Mapped[list[Campaign]] = relationship(back_populates="organization")


class Campaign(Base):
    __tablename__ = "campaigns"

    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    organization_id: Mapped[str | None] = mapped_column(ForeignKey("organizations.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(200))
    summary: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(40))
    region: Mapped[str] = mapped_column(String(120))
    countries: Mapped[str] = mapped_column(String(300))  # comma-separated ISO-3166 alpha-2 or "GLOBAL"
    # informational | demonstration | partner_authorized
    listing_type: Mapped[str] = mapped_column(String(30))
    # official_source_verified | source_check_pending | demonstration_only
    source_status: Mapped[str] = mapped_column(String(40))
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    source_checked_at: Mapped[str | None] = mapped_column(String(10), nullable=True)
    source_published_at: Mapped[str | None] = mapped_column(String(10), nullable=True)
    source_check_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    accepts_veilcare_donations: Mapped[bool] = mapped_column(Boolean, default=False)
    goal_zat: Mapped[int | None] = mapped_column(Integer, nullable=True)

    organization: Mapped[Organization | None] = relationship(back_populates="campaigns")
    updates: Mapped[list[CampaignUpdate]] = relationship(
        back_populates="campaign", order_by="CampaignUpdate.date.desc()"
    )


class CampaignUpdate(Base):
    __tablename__ = "campaign_updates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("campaigns.id"))
    date: Mapped[str] = mapped_column(String(10))
    kind: Mapped[str] = mapped_column(String(30))  # milestone | report | update
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    evidence_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)

    campaign: Mapped[Campaign] = relationship(back_populates="updates")


class DonationIntent(Base):
    __tablename__ = "donation_intents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("campaigns.id"))
    amount_zat: Mapped[int] = mapped_column(Integer)
    network: Mapped[str] = mapped_column(String(10))  # always "testnet" in the MVP
    # simulated | testnet_manual
    mode: Mapped[str] = mapped_column(String(20))
    recipient_address: Mapped[str | None] = mapped_column(String(300), nullable=True)
    reference: Mapped[str] = mapped_column(String(32), unique=True)
    payment_uri: Mapped[str | None] = mapped_column(Text, nullable=True)
    # awaiting_payment | confirmed | expired
    status: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    txid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    confirmation_method: Mapped[str | None] = mapped_column(String(40), nullable=True)
    receipt_token_hash: Mapped[str] = mapped_column(String(64))


class CredentialRecord(Base):
    __tablename__ = "credential_records"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    credential_type: Mapped[str] = mapped_column(String(80))
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class PresentationChallenge(Base):
    __tablename__ = "presentation_challenges"

    nonce: Mapped[str] = mapped_column(String(64), primary_key=True)
    audience: Mapped[str] = mapped_column(String(200))
    purpose: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used: Mapped[bool] = mapped_column(Boolean, default=False)


class AuditEvent(Base):
    """Append-only, hash-chained audit log (SHA-256). Never contains personal data."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor: Mapped[str] = mapped_column(String(40))  # system | operator | anonymous | issuer | verifier
    action: Mapped[str] = mapped_column(String(80))
    subject_type: Mapped[str] = mapped_column(String(40))
    subject_id: Mapped[str] = mapped_column(String(120))
    detail: Mapped[str] = mapped_column(Text)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))


# --- Phase E2.2: persistent verification state ---------------------------------------------------
# Internal tables. No API reads them. They hold codes, ids, timestamps and (attempts only) the
# verifier's output identity and heights. Never: memo text, reference, receipt token, keys,
# viewing keys, wallet paths, account ids, IP addresses or user agents. Defined identically, byte
# for byte, by migrations/versions/0002_verification_state.py (tests compare the two).


class UTCDateTime(TypeDecorator):
    """Timezone-aware UTC datetimes on SQLite. Naive values are refused when writing; values read
    back are aware UTC. The stored text (`YYYY-MM-DD HH:MM:SS.ffffff`) sorts chronologically."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("naive datetime refused: verification timestamps must be timezone-aware")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        return None if value is None else value.replace(tzinfo=UTC)


_TXID_OK = "(length({c}) = 64 AND {c} NOT GLOB '*[^0-9a-f]*')"


class DonationVerification(Base):
    """One row per wallet-verified intent. `version` is the E1 state version operators see;
    `row_revision` is the internal compare-and-set token, bumped on every write."""

    __tablename__ = "donation_verifications"

    intent_id: Mapped[str] = mapped_column(String(36), ForeignKey("donation_intents.id"), primary_key=True)
    state: Mapped[str] = mapped_column(String(20))
    version: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    row_revision: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    created_height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seen_txid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    seen_output_pool: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seen_output_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seen_mined_height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    claimed_txid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claimed_output_pool: Mapped[int | None] = mapped_column(Integer, nullable=True)
    claimed_output_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    confirmation_method: Mapped[str | None] = mapped_column(String(20), nullable=True)
    review_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_result_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_result_attempt_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    consecutive_retryable: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    next_check_after: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    auto_paused: Mapped[bool] = mapped_column(Boolean, server_default=text("0"))
    in_flight_attempt_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    in_flight_since: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_attempt_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    last_attempt_finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())

    __table_args__ = (
        CheckConstraint("state IN ('awaiting_payment','pending','review','confirmed','expired')", name="ck_dv_state"),
        CheckConstraint("version >= 0 AND row_revision >= 0 AND consecutive_retryable >= 0", name="ck_dv_counters"),
        CheckConstraint("created_height IS NULL OR created_height BETWEEN 1 AND 4294967295", name="ck_dv_height"),
        CheckConstraint("(seen_txid IS NULL) = (seen_output_pool IS NULL) AND (seen_txid IS NULL) = (seen_output_index IS NULL)",
                        name="ck_dv_seen"),
        CheckConstraint("(claimed_txid IS NULL) = (claimed_output_pool IS NULL) "
                        "AND (claimed_txid IS NULL) = (claimed_output_index IS NULL)", name="ck_dv_claimed"),
        CheckConstraint(f"(seen_txid IS NULL OR {_TXID_OK.format(c='seen_txid')}) "
                        f"AND (claimed_txid IS NULL OR {_TXID_OK.format(c='claimed_txid')})", name="ck_dv_txids"),
        CheckConstraint("confirmation_method IS NULL OR confirmation_method IN ('wallet_verified','operator_reviewed')",
                        name="ck_dv_method"),
        CheckConstraint("state <> 'review' OR review_reason IS NOT NULL", name="ck_dv_review"),
        CheckConstraint("(in_flight_attempt_id IS NULL) = (in_flight_since IS NULL)", name="ck_dv_in_flight"),
        CheckConstraint("auto_paused IN (0, 1)", name="ck_dv_paused"),
        Index("ix_dv_due", "next_check_after",
              sqlite_where=text("auto_paused = 0 AND next_check_after IS NOT NULL")),
        # Phase E2.3: parent key of the claims' deferred pointer foreign key (fk_voc_pointer).
        Index("ux_dv_claim_pointer", "intent_id", "claimed_txid", "claimed_output_pool", "claimed_output_index",
              unique=True),
    )


# created_height is an intent fact: once set it can never change (approved decision U2).
CREATED_HEIGHT_TRIGGER = (
    "CREATE TRIGGER tg_dv_created_height_fixed BEFORE UPDATE OF created_height ON donation_verifications "
    "WHEN OLD.created_height IS NOT NULL AND NEW.created_height IS NOT OLD.created_height "
    "BEGIN SELECT RAISE(ABORT, 'created_height is immutable'); END"
)
event.listen(DonationVerification.__table__, "after_create", DDL(CREATED_HEIGHT_TRIGGER))


class VerificationAttempt(Base):
    """Attempt history. `superseded_at` marks an attempt whose lease expired before a newer one
    started; its late reply is still recorded as `stale_discarded`."""

    __tablename__ = "verification_attempts"

    attempt_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    intent_id: Mapped[str] = mapped_column(String(36), ForeignKey("donation_verifications.intent_id"))
    triggered_by: Mapped[str] = mapped_column(String(10))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime())
    base_version: Mapped[int] = mapped_column(Integer)
    superseded_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(20), nullable=True)
    status: Mapped[str | None] = mapped_column(String(10), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    retry: Mapped[str | None] = mapped_column(String(10), nullable=True)
    txid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    output_pool: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mined_height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    confirmations: Mapped[int | None] = mapped_column(Integer, nullable=True)
    schema_version: Mapped[str | None] = mapped_column(String(71), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    transition_from: Mapped[str | None] = mapped_column(String(20), nullable=True)
    transition_to: Mapped[str | None] = mapped_column(String(20), nullable=True)

    __table_args__ = (
        CheckConstraint("triggered_by IN ('donor','operator','sweep')", name="ck_va_trigger"),
        CheckConstraint("outcome IS NULL OR outcome IN ('applied','no_change','stale_discarded','reader_error',"
                        "'result_invalid','not_attempted')", name="ck_va_outcome"),
        CheckConstraint("(finished_at IS NULL) = (outcome IS NULL)", name="ck_va_finished"),
        CheckConstraint("status IS NULL OR status IN ('confirmed','pending','not_found','rejected','error')",
                        name="ck_va_status"),
        CheckConstraint("retry IS NULL OR retry IN ('none','later','fix_input','operator')", name="ck_va_retry"),
        CheckConstraint("(output_pool IS NULL) = (output_index IS NULL) AND (output_pool IS NULL OR txid IS NOT NULL)",
                        name="ck_va_identity"),
        CheckConstraint(f"txid IS NULL OR {_TXID_OK.format(c='txid')}", name="ck_va_txid"),
        CheckConstraint("(status IS NULL) = (verified_at IS NULL)", name="ck_va_result"),
        CheckConstraint("(transition_from IS NULL) = (transition_to IS NULL)", name="ck_va_transition"),
        CheckConstraint("(output_index IS NULL OR output_index >= 0) AND (mined_height IS NULL OR mined_height >= 1) "
                        "AND (confirmations IS NULL OR confirmations >= 0)", name="ck_va_ranges"),
        Index("ux_va_running", "intent_id", unique=True,
              sqlite_where=text("finished_at IS NULL AND superseded_at IS NULL")),
        Index("ix_va_intent", "intent_id", "started_at"),
        Index("ix_va_finished", "finished_at"),
    )


class VerificationEvent(Base):
    """E1 audit entries for the verification path. Internal (not the public hash-chained
    `audit_events`; decision U3). Codes and ids only. Never deleted."""

    __tablename__ = "verification_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    intent_id: Mapped[str] = mapped_column(String(36), ForeignKey("donation_verifications.intent_id"))
    at: Mapped[datetime] = mapped_column(UTCDateTime())
    actor: Mapped[str] = mapped_column(String(10))
    action: Mapped[str] = mapped_column(String(40))
    from_state: Mapped[str] = mapped_column(String(20))
    to_state: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Phase E2.3.3 (revision 0004): the accepting operator request this event resolves, when any.
    # Decline events and verifier/clock events carry NULL here.
    operator_request_hash: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("verification_operator_requests.key_hash", name="fk_ve_operator_request_hash"),
        nullable=True)

    __table_args__ = (
        CheckConstraint("actor IN ('verifier','clock','operator')", name="ck_ve_actor"),
        CheckConstraint("action IN ('verification.transition','verification.review_resolved')", name="ck_ve_action"),
        Index("ix_ve_intent", "intent_id", "id"),
        Index("ux_ve_operator_request_hash", "operator_request_hash", unique=True,
              sqlite_where=text("operator_request_hash IS NOT NULL")),
    )


class VerificationOperatorRequest(Base):
    """Operator idempotency (decision U4). Only the SHA-256 of the key is stored, never the key."""

    __tablename__ = "verification_operator_requests"

    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    intent_id: Mapped[str] = mapped_column(String(36), ForeignKey("donation_verifications.intent_id"))
    accept: Mapped[bool] = mapped_column(Boolean)
    expected_version: Mapped[int] = mapped_column(Integer)
    result_state: Mapped[str] = mapped_column(String(20))
    result_version: Mapped[int] = mapped_column(Integer)
    outcome: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())

    __table_args__ = (
        CheckConstraint(_TXID_OK.format(c="key_hash"), name="ck_vor_key_hash"),
        CheckConstraint("outcome = 'operator_resolved'", name="ck_vor_outcome"),
        CheckConstraint("result_state IN ('confirmed','expired')", name="ck_vor_state"),
        CheckConstraint("accept IN (0, 1)", name="ck_vor_accept"),
        Index("ix_vor_created", "created_at"),
    )


# --- Phase E2.3: persistent, atomic output claims (revision 0003_output_claims) ---------------------
# The DDL here must equal migrations/versions/0003_output_claims.py byte for byte (tests compare
# them). The trigger texts are duplicated on purpose: a committed migration never imports app code
# that may change later.

_TXID_TYPED = "(typeof({c}) = 'text' AND length({c}) = 64 AND {c} NOT GLOB '*[^0-9a-f]*')"
_POOL_TYPED = "(typeof({c}) = 'integer' AND {c} = 4)"
_INDEX_TYPED = "(typeof({c}) = 'integer' AND {c} BETWEEN 0 AND 2147483648)"


class VerificationOperatorAcceptance(Base):
    """The exact output an operator accepted. Written before its operator request in the same
    transaction (the foreign key to the request is checked at COMMIT). Never updated or deleted."""

    __tablename__ = "verification_operator_acceptances"

    key_hash: Mapped[str] = mapped_column(
        String(64), ForeignKey("verification_operator_requests.key_hash", deferrable=True, initially="DEFERRED"),
        primary_key=True)
    intent_id: Mapped[str] = mapped_column(String(36), ForeignKey("donation_verifications.intent_id"))
    accepted_txid: Mapped[str] = mapped_column(String(64))
    accepted_output_pool: Mapped[int] = mapped_column(Integer)
    accepted_output_index: Mapped[int] = mapped_column(Integer)

    __table_args__ = (
        CheckConstraint(_TXID_TYPED.format(c="key_hash"), name="ck_voa_key_hash"),
        CheckConstraint(_TXID_TYPED.format(c="accepted_txid"), name="ck_voa_txid"),
        CheckConstraint(_POOL_TYPED.format(c="accepted_output_pool"), name="ck_voa_pool"),
        CheckConstraint(_INDEX_TYPED.format(c="accepted_output_index"), name="ck_voa_index"),
    )


class VerificationOutputClaim(Base):
    """One permanent claim per output: (txid, output_pool, output_index) is the primary key and an
    intent holds at most one claim. Never updated or deleted; see the triggers below."""

    __tablename__ = "verification_output_claims"

    txid: Mapped[str] = mapped_column(String(64), primary_key=True)
    output_pool: Mapped[int] = mapped_column(Integer, primary_key=True)
    output_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    intent_id: Mapped[str] = mapped_column(String(36), ForeignKey("donation_verifications.intent_id"))
    claimed_by: Mapped[str] = mapped_column(String(10))
    attempt_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("verification_attempts.attempt_id"),
                                                   nullable=True)
    operator_request: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("verification_operator_requests.key_hash"), nullable=True)
    claimed_at: Mapped[datetime] = mapped_column(UTCDateTime())

    __table_args__ = (
        ForeignKeyConstraint(
            ["intent_id", "txid", "output_pool", "output_index"],
            ["donation_verifications.intent_id", "donation_verifications.claimed_txid",
             "donation_verifications.claimed_output_pool", "donation_verifications.claimed_output_index"],
            name="fk_voc_pointer", deferrable=True, initially="DEFERRED"),
        UniqueConstraint("intent_id", name="uq_voc_intent"),
        CheckConstraint(_TXID_TYPED.format(c="txid"), name="ck_voc_txid"),
        CheckConstraint(_POOL_TYPED.format(c="output_pool"), name="ck_voc_pool"),
        CheckConstraint(_INDEX_TYPED.format(c="output_index"), name="ck_voc_index"),
        CheckConstraint("claimed_by IN ('verifier','operator')", name="ck_voc_by"),
        CheckConstraint("(claimed_by = 'verifier') = (attempt_id IS NOT NULL)", name="ck_voc_attempt"),
        CheckConstraint("(claimed_by = 'operator') = (operator_request IS NOT NULL)", name="ck_voc_request"),
    )


def _seen_typed(p: str) -> str:
    return (f"({p}.seen_txid IS NULL OR ({_TXID_TYPED.format(c=p + '.seen_txid')} AND {_POOL_TYPED.format(c=p + '.seen_output_pool')} "
            f"AND {_INDEX_TYPED.format(c=p + '.seen_output_index')}))")


def _claimed_typed(p: str) -> str:
    return (f"({p}.claimed_txid IS NULL OR ({_TXID_TYPED.format(c=p + '.claimed_txid')} "
            f"AND {_POOL_TYPED.format(c=p + '.claimed_output_pool')} AND {_INDEX_TYPED.format(c=p + '.claimed_output_index')}))")


OUTPUT_CLAIM_TRIGGERS = (
    # -- claims ------------------------------------------------------------------------------------
    "CREATE TRIGGER tg_voc_provenance BEFORE INSERT ON verification_output_claims WHEN NOT ("
    "(NEW.claimed_by = 'verifier' AND EXISTS (SELECT 1 FROM verification_attempts a "
    "WHERE a.attempt_id = NEW.attempt_id AND a.intent_id = NEW.intent_id AND a.finished_at IS NOT NULL "
    "AND a.outcome = 'applied' AND a.status = 'confirmed' AND a.transition_to = 'confirmed' "
    "AND a.txid = NEW.txid AND a.output_pool = NEW.output_pool AND a.output_index = NEW.output_index)) "
    "OR (NEW.claimed_by = 'operator' AND EXISTS (SELECT 1 FROM verification_operator_requests r "
    "JOIN verification_operator_acceptances x ON x.key_hash = r.key_hash "
    "WHERE r.key_hash = NEW.operator_request AND r.intent_id = NEW.intent_id AND x.intent_id = NEW.intent_id "
    "AND r.accept = 1 AND r.result_state = 'confirmed' AND r.outcome = 'operator_resolved' "
    "AND x.accepted_txid = NEW.txid AND x.accepted_output_pool = NEW.output_pool "
    "AND x.accepted_output_index = NEW.output_index))) "
    "BEGIN SELECT RAISE(ABORT, 'output claim provenance invalid'); END",
    "CREATE TRIGGER tg_voc_no_update BEFORE UPDATE ON verification_output_claims "
    "BEGIN SELECT RAISE(ABORT, 'output claims are immutable'); END",
    "CREATE TRIGGER tg_voc_no_delete BEFORE DELETE ON verification_output_claims "
    "BEGIN SELECT RAISE(ABORT, 'output claims are never deleted'); END",
    # -- operator acceptances: written first, then the request, then the claim, then the record ----
    "CREATE TRIGGER tg_voa_insert BEFORE INSERT ON verification_operator_acceptances WHEN "
    "EXISTS (SELECT 1 FROM verification_operator_requests r WHERE r.key_hash = NEW.key_hash) "
    "OR NOT EXISTS (SELECT 1 FROM donation_verifications d WHERE d.intent_id = NEW.intent_id "
    "AND d.state = 'review' AND d.seen_txid = NEW.accepted_txid AND d.seen_output_pool = NEW.accepted_output_pool "
    "AND d.seen_output_index = NEW.accepted_output_index AND (d.claimed_txid IS NULL OR "
    "(d.claimed_txid = NEW.accepted_txid AND d.claimed_output_pool = NEW.accepted_output_pool "
    "AND d.claimed_output_index = NEW.accepted_output_index))) "
    "BEGIN SELECT RAISE(ABORT, 'operator acceptance invalid'); END",
    "CREATE TRIGGER tg_voa_no_update BEFORE UPDATE ON verification_operator_acceptances "
    "BEGIN SELECT RAISE(ABORT, 'operator acceptances are immutable'); END",
    "CREATE TRIGGER tg_voa_no_delete BEFORE DELETE ON verification_operator_acceptances "
    "BEGIN SELECT RAISE(ABORT, 'operator acceptances are never deleted'); END",
    # -- operator requests: bound to the reviewed record version; decline carries no output -------
    "CREATE TRIGGER tg_vor_insert BEFORE INSERT ON verification_operator_requests WHEN NOT ("
    "NEW.outcome = 'operator_resolved' AND EXISTS (SELECT 1 FROM donation_verifications d "
    "WHERE d.intent_id = NEW.intent_id AND d.state = 'review' AND d.version = NEW.expected_version "
    "AND NEW.result_version = d.version + 1) AND ("
    "(NEW.accept = 0 AND NEW.result_state = 'expired' AND NOT EXISTS "
    "(SELECT 1 FROM verification_operator_acceptances x WHERE x.key_hash = NEW.key_hash)) "
    "OR (NEW.accept = 1 AND NEW.result_state = 'confirmed' AND EXISTS "
    "(SELECT 1 FROM verification_operator_acceptances x JOIN donation_verifications d ON d.intent_id = x.intent_id "
    "WHERE x.key_hash = NEW.key_hash AND x.intent_id = NEW.intent_id AND d.seen_txid = x.accepted_txid "
    "AND d.seen_output_pool = x.accepted_output_pool AND d.seen_output_index = x.accepted_output_index)))) "
    "BEGIN SELECT RAISE(ABORT, 'operator request invalid'); END",
    "CREATE TRIGGER tg_vor_no_update BEFORE UPDATE ON verification_operator_requests "
    "BEGIN SELECT RAISE(ABORT, 'operator requests are immutable'); END",
    "CREATE TRIGGER tg_vor_no_delete BEFORE DELETE ON verification_operator_requests "
    "BEGIN SELECT RAISE(ABORT, 'operator requests are never deleted'); END",
    # -- attempts that are claim provenance are frozen ---------------------------------------------
    "CREATE TRIGGER tg_va_claim_frozen BEFORE UPDATE ON verification_attempts WHEN EXISTS "
    "(SELECT 1 FROM verification_output_claims c WHERE c.attempt_id = OLD.attempt_id) "
    "BEGIN SELECT RAISE(ABORT, 'attempt is the provenance of an output claim'); END",
    "CREATE TRIGGER tg_va_claim_kept BEFORE DELETE ON verification_attempts WHEN EXISTS "
    "(SELECT 1 FROM verification_output_claims c WHERE c.attempt_id = OLD.attempt_id) "
    "BEGIN SELECT RAISE(ABORT, 'attempt is the provenance of an output claim'); END",
    # -- records: never start confirmed or claimed; the first pointer only with entering confirmed;
    #    confirmation needs a claim, matching evidence, and the source state the service uses
    #    (verifier: awaiting_payment / pending; operator: review)
    "CREATE TRIGGER tg_dv_claim_insert BEFORE INSERT ON donation_verifications WHEN NEW.state = 'confirmed' "
    "OR NEW.claimed_txid IS NOT NULL OR NEW.claimed_output_pool IS NOT NULL OR NEW.claimed_output_index IS NOT NULL "
    "OR NEW.confirmation_method IS NOT NULL "
    "BEGIN SELECT RAISE(ABORT, 'verification record and output claim disagree'); END",
    "CREATE TRIGGER tg_dv_claim_update BEFORE UPDATE ON donation_verifications WHEN "
    "(NEW.state = 'confirmed' AND (NEW.claimed_txid IS NULL OR NEW.confirmation_method IS NULL)) "
    "OR (OLD.claimed_txid IS NOT NULL AND (NEW.claimed_txid IS NOT OLD.claimed_txid "
    "OR NEW.claimed_output_pool IS NOT OLD.claimed_output_pool OR NEW.claimed_output_index IS NOT OLD.claimed_output_index)) "
    "OR (OLD.claimed_txid IS NULL AND NEW.claimed_txid IS NOT NULL AND NOT (NEW.state = 'confirmed' AND OLD.state <> 'confirmed')) "
    "OR (NEW.claimed_txid IS NOT NULL AND NOT EXISTS (SELECT 1 FROM verification_output_claims c "
    "WHERE c.intent_id = NEW.intent_id AND c.txid = NEW.claimed_txid AND c.output_pool = NEW.claimed_output_pool "
    "AND c.output_index = NEW.claimed_output_index)) "
    "OR (NEW.confirmation_method IS NOT OLD.confirmation_method AND NOT (NEW.state = 'confirmed' AND OLD.state <> 'confirmed')) "
    "OR (NEW.state = 'confirmed' AND OLD.state <> 'confirmed' AND NOT ("
    "(NEW.confirmation_method = 'wallet_verified' AND OLD.state IN ('awaiting_payment', 'pending') "
    "AND OLD.claimed_txid IS NULL AND EXISTS "
    "(SELECT 1 FROM verification_output_claims c WHERE c.intent_id = NEW.intent_id AND c.claimed_by = 'verifier' "
    "AND c.attempt_id = NEW.last_attempt_id)) "
    "OR (NEW.confirmation_method = 'operator_reviewed' AND OLD.state = 'review' "
    "AND EXISTS (SELECT 1 FROM verification_operator_requests r "
    "JOIN verification_operator_acceptances x ON x.key_hash = r.key_hash WHERE r.intent_id = NEW.intent_id "
    "AND r.accept = 1 AND r.result_state = 'confirmed' AND r.result_version = NEW.version "
    "AND x.accepted_txid = NEW.claimed_txid AND x.accepted_output_pool = NEW.claimed_output_pool "
    "AND x.accepted_output_index = NEW.claimed_output_index AND (OLD.claimed_txid IS NOT NULL OR EXISTS "
    "(SELECT 1 FROM verification_output_claims c WHERE c.intent_id = NEW.intent_id AND c.claimed_by = 'operator' "
    "AND c.operator_request = r.key_hash)))))) "
    "BEGIN SELECT RAISE(ABORT, 'verification record and output claim disagree'); END",
    # -- U-12: identity storage classes on records -------------------------------------------------
    f"CREATE TRIGGER tg_dv_identity_insert BEFORE INSERT ON donation_verifications WHEN NOT {_seen_typed('NEW')} "
    "BEGIN SELECT RAISE(ABORT, 'verification identity malformed'); END",
    f"CREATE TRIGGER tg_dv_identity_update BEFORE UPDATE ON donation_verifications WHEN NOT {_seen_typed('NEW')} "
    f"OR NOT {_claimed_typed('NEW')} "
    "BEGIN SELECT RAISE(ABORT, 'verification identity malformed'); END",
)

for _statement in OUTPUT_CLAIM_TRIGGERS:
    # A trigger needs its own table to exist; its body may name a table created later. The other
    # tables these triggers are on (records, attempts, operator requests) are created before the
    # claims table, which references all of them.
    _on = _statement.split(" ON ", 1)[1].split()[0]
    _owner = VerificationOperatorAcceptance if _on == "verification_operator_acceptances" else VerificationOutputClaim
    event.listen(_owner.__table__, "after_create", DDL(_statement))


# --- Phase E2.3.3: operator identity, credentials, lifecycle evidence, acceptance audit (0004) -----
# The DDL here must equal migrations/versions/0004_operator_acceptance.py byte for byte (tests
# compare them). Gate 1 is schema only: no store/service/API behavior uses these tables yet, and
# production acceptance stays disabled. Timestamps are strict UTC text (`YYYY-MM-DDTHH:MM:SSZ`),
# enforced by the _UTC20 CHECKs; the application (Gate 2+) writes that format explicitly.

_UTC20 = (
    "(typeof({c}) = 'text' AND length({c}) = 20 AND substr({c}, 5, 1) = '-' AND substr({c}, 8, 1) = '-' "
    "AND substr({c}, 11, 1) = 'T' AND substr({c}, 14, 1) = ':' AND substr({c}, 17, 1) = ':' "
    "AND substr({c}, 20, 1) = 'Z' AND substr({c}, 1, 4) GLOB '[0-9][0-9][0-9][0-9]' "
    "AND substr({c}, 6, 2) GLOB '[0-9][0-9]' AND substr({c}, 9, 2) GLOB '[0-9][0-9]' "
    "AND substr({c}, 12, 2) GLOB '[0-9][0-9]' AND substr({c}, 15, 2) GLOB '[0-9][0-9]' "
    "AND substr({c}, 18, 2) GLOB '[0-9][0-9]' "
    "AND CAST(substr({c}, 1, 4) AS INTEGER) BETWEEN 1 AND 9999 "
    "AND CAST(substr({c}, 12, 2) AS INTEGER) BETWEEN 0 AND 23 "
    "AND CAST(substr({c}, 15, 2) AS INTEGER) BETWEEN 0 AND 59 "
    "AND CAST(substr({c}, 18, 2) AS INTEGER) BETWEEN 0 AND 59 "
    "AND CASE CAST(substr({c}, 6, 2) AS INTEGER) "
    "WHEN 1 THEN CAST(substr({c}, 9, 2) AS INTEGER) BETWEEN 1 AND 31 "
    "WHEN 2 THEN CAST(substr({c}, 9, 2) AS INTEGER) BETWEEN 1 AND 28 OR "
    "(CAST(substr({c}, 9, 2) AS INTEGER) = 29 AND "
    "((CAST(substr({c}, 1, 4) AS INTEGER) % 4 = 0 AND CAST(substr({c}, 1, 4) AS INTEGER) % 100 != 0) "
    "OR CAST(substr({c}, 1, 4) AS INTEGER) % 400 = 0)) "
    "WHEN 3 THEN CAST(substr({c}, 9, 2) AS INTEGER) BETWEEN 1 AND 31 "
    "WHEN 4 THEN CAST(substr({c}, 9, 2) AS INTEGER) BETWEEN 1 AND 30 "
    "WHEN 5 THEN CAST(substr({c}, 9, 2) AS INTEGER) BETWEEN 1 AND 31 "
    "WHEN 6 THEN CAST(substr({c}, 9, 2) AS INTEGER) BETWEEN 1 AND 30 "
    "WHEN 7 THEN CAST(substr({c}, 9, 2) AS INTEGER) BETWEEN 1 AND 31 "
    "WHEN 8 THEN CAST(substr({c}, 9, 2) AS INTEGER) BETWEEN 1 AND 31 "
    "WHEN 9 THEN CAST(substr({c}, 9, 2) AS INTEGER) BETWEEN 1 AND 30 "
    "WHEN 10 THEN CAST(substr({c}, 9, 2) AS INTEGER) BETWEEN 1 AND 31 "
    "WHEN 11 THEN CAST(substr({c}, 9, 2) AS INTEGER) BETWEEN 1 AND 30 "
    "WHEN 12 THEN CAST(substr({c}, 9, 2) AS INTEGER) BETWEEN 1 AND 31 ELSE 0 END "
    "AND strftime('%Y-%m-%dT%H:%M:%SZ', {c}) IS NOT NULL "
    "AND strftime('%Y-%m-%dT%H:%M:%SZ', {c}) = {c})"
)


class VerificationOperatorIdentity(Base):
    """The single MVP operator identity. Permanent row; status moves only through the lifecycle
    triggers (active <-> disabled, -> revoked terminal)."""

    __tablename__ = "verification_operator_identities"

    operator_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    status: Mapped[str] = mapped_column(String(10))
    acceptance_capability: Mapped[int] = mapped_column(Integer)
    lifecycle_revision: Mapped[int] = mapped_column(Integer, server_default=text("0"))

    __table_args__ = (
        CheckConstraint("typeof(operator_id) = 'text' AND length(operator_id) = 36", name="ck_voi_id"),
        CheckConstraint("status IN ('active', 'disabled', 'revoked')", name="ck_voi_status"),
        CheckConstraint("acceptance_capability IN (0, 1)", name="ck_voi_capability"),
        CheckConstraint("typeof(lifecycle_revision) = 'integer' AND lifecycle_revision >= 0",
                        name="ck_voi_revision"),
        CheckConstraint("(status = 'active' AND acceptance_capability = 1) "
                        "OR (status IN ('disabled', 'revoked') AND acceptance_capability = 0)",
                        name="ck_voi_shape"),
    )


class VerificationOperatorCredential(Base):
    """One row per operator credential generation. Only the domain-separated SHA-256 digest is
    stored, never the raw bearer value. Permanent; revocation is terminal."""

    __tablename__ = "verification_operator_credentials"

    credential_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    operator_id: Mapped[str] = mapped_column(String(36), ForeignKey("verification_operator_identities.operator_id"))
    credential_digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[str] = mapped_column(String(20))
    revoked_at: Mapped[str | None] = mapped_column(String(20), nullable=True)
    replaces_credential_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("verification_operator_credentials.credential_id"), nullable=True)
    lifecycle_revision: Mapped[int] = mapped_column(Integer, server_default=text("0"))

    __table_args__ = (
        CheckConstraint("typeof(credential_id) = 'text' AND length(credential_id) = 36",
                        name="ck_vo_cred_id"),
        CheckConstraint("typeof(credential_digest) = 'text' AND length(credential_digest) = 64 "
                        "AND credential_digest NOT GLOB '*[^0-9a-f]*'", name="ck_vo_cred_digest"),
        CheckConstraint("typeof(lifecycle_revision) = 'integer' AND lifecycle_revision >= 0",
                        name="ck_vo_cred_revision"),
        CheckConstraint(_UTC20.format(c="created_at"), name="ck_vo_cred_created"),
        CheckConstraint(f"revoked_at IS NULL OR {_UTC20.format(c='revoked_at')}", name="ck_vo_cred_revoked"),
        Index("ux_vo_credential_digest", "credential_digest", unique=True),
        Index("ux_vo_one_active_credential", "operator_id", unique=True,
              sqlite_where=text("revoked_at IS NULL")),
        Index("ux_vo_replacement_pair", "replaces_credential_id", unique=True,
              sqlite_where=text("replaces_credential_id IS NOT NULL")),
    )


class VerificationOperatorIdentityEvent(Base):
    """Append-only lifecycle evidence (`local_admin` actor). Immutable by trigger."""

    __tablename__ = "verification_operator_identity_events"

    event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    operator_id: Mapped[str] = mapped_column(String(36), ForeignKey("verification_operator_identities.operator_id"))
    credential_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("verification_operator_credentials.credential_id"), nullable=True)
    related_credential_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("verification_operator_credentials.credential_id"), nullable=True)
    identity_lifecycle_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    credential_lifecycle_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actor: Mapped[str] = mapped_column(String(20))
    action: Mapped[str] = mapped_column(String(40))
    at: Mapped[str] = mapped_column(String(20))

    __table_args__ = (
        CheckConstraint("actor IN ('local_admin')", name="ck_voe_actor"),
        CheckConstraint("action IN ('first_operator_bootstrapped', 'identity_disabled', 'identity_enabled', "
                        "'identity_revoked', 'credential_revoked', 'credential_rotated')", name="ck_voe_action"),
        CheckConstraint(_UTC20.format(c="at"), name="ck_voe_at"),
        CheckConstraint("identity_lifecycle_revision IS NULL OR "
                        "(typeof(identity_lifecycle_revision) = 'integer' AND identity_lifecycle_revision >= 0)",
                        name="ck_voe_id_revision"),
        CheckConstraint("credential_lifecycle_revision IS NULL OR "
                        "(typeof(credential_lifecycle_revision) = 'integer' AND credential_lifecycle_revision >= 0)",
                        name="ck_voe_cred_revision"),
        CheckConstraint("(action = 'first_operator_bootstrapped' AND credential_id IS NULL "
                        "AND related_credential_id IS NULL AND identity_lifecycle_revision IS 0 "
                        "AND credential_lifecycle_revision IS NULL) "
                        "OR (action IN ('identity_disabled', 'identity_enabled', 'identity_revoked') "
                        "AND credential_id IS NULL AND related_credential_id IS NULL "
                        "AND identity_lifecycle_revision IS NOT NULL AND credential_lifecycle_revision IS NULL) "
                        "OR (action = 'credential_revoked' AND credential_id IS NOT NULL "
                        "AND related_credential_id IS NULL AND identity_lifecycle_revision IS NULL "
                        "AND credential_lifecycle_revision IS NOT NULL) "
                        "OR (action = 'credential_rotated' AND credential_id IS NOT NULL "
                        "AND related_credential_id IS NOT NULL AND identity_lifecycle_revision IS NULL "
                        "AND credential_lifecycle_revision IS NULL)",
                        name="ck_voe_shape"),
        Index("ux_vo_identity_event_revision", "operator_id", "identity_lifecycle_revision", unique=True,
              sqlite_where=text("identity_lifecycle_revision IS NOT NULL")),
        Index("ux_vo_credential_revocation_revision", "credential_id", "credential_lifecycle_revision",
              unique=True, sqlite_where=text("action = 'credential_revoked'")),
        Index("ux_vo_rotation_new_credential", "related_credential_id", unique=True,
              sqlite_where=text("action = 'credential_rotated'")),
    )


class VerificationOperatorAcceptanceAudit(Base):
    """Operator/credential/source-attempt attribution for one acceptance (`key_hash` PK).
    Written after the acceptance and before its request in the same transaction (FK to the
    request is checked at COMMIT). Immutable by trigger."""

    __tablename__ = "verification_operator_acceptance_audit"

    key_hash: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("verification_operator_acceptances.key_hash", onupdate="RESTRICT", ondelete="RESTRICT"),
        ForeignKey("verification_operator_requests.key_hash", deferrable=True, initially="DEFERRED"),
        primary_key=True)
    operator_id: Mapped[str] = mapped_column(String(36), ForeignKey("verification_operator_identities.operator_id"))
    credential_id: Mapped[str] = mapped_column(String(36), ForeignKey("verification_operator_credentials.credential_id"))
    source_attempt_id: Mapped[str] = mapped_column(String(36), ForeignKey("verification_attempts.attempt_id"))


_VA_ELIGIBLE = (
    "((va.status = 'confirmed' AND va.outcome IN ('applied', 'no_change') AND va.output_pool = 4 "
    "AND va.txid IS NOT NULL AND va.output_index IS NOT NULL AND va.mined_height IS NOT NULL "
    "AND va.confirmations IS NOT NULL AND va.confirmations >= 1 AND va.reason = 'ok' AND va.retry = 'none' "
    "AND ((va.outcome = 'no_change' AND va.transition_from IS NULL AND va.transition_to IS NULL) "
    "OR (va.outcome = 'applied' AND va.transition_from = 'confirmed' AND va.transition_to = 'review'))) "
    "OR (va.status = 'pending' AND va.outcome = 'no_change' AND va.output_pool = 4 "
    "AND va.txid IS NOT NULL AND va.output_index IS NOT NULL AND va.transition_from IS NULL "
    "AND va.transition_to IS NULL AND va.retry = 'later' "
    "AND ((va.reason = 'unmined' AND va.mined_height IS NULL AND va.confirmations IS NULL) "
    "OR (va.reason IN ('scan_incomplete', 'insufficient_confirmations') "
    "AND va.mined_height IS NOT NULL AND va.confirmations IS NOT NULL))) "
    "OR (va.status = 'pending' AND va.outcome = 'applied' AND va.output_pool = 4 "
    "AND va.txid IS NOT NULL AND va.output_index IS NOT NULL AND va.retry = 'later' "
    "AND va.transition_from IN ('awaiting_payment', 'pending', 'expired', 'confirmed') "
    "AND va.transition_to = 'review' "
    "AND ((va.reason = 'unmined' AND va.mined_height IS NULL AND va.confirmations IS NULL) "
    "OR (va.reason IN ('scan_incomplete', 'insufficient_confirmations') "
    "AND va.mined_height IS NOT NULL AND va.confirmations IS NOT NULL))) "
    "OR (va.status = 'rejected' AND va.output_pool = 4 AND va.txid IS NOT NULL "
    "AND va.output_index IS NOT NULL AND va.confirmations IS NULL "
    "AND va.reason IN ('wrong_pool', 'wrong_receiving_account', 'not_an_external_receipt', 'underpaid', "
    "'overpaid_needs_review', 'intent_expired_payment_needs_review', 'mined_before_intent_created') "
    "AND va.retry = 'operator' "
    "AND ((va.outcome = 'no_change' AND va.transition_from IS NULL AND va.transition_to IS NULL) "
    "OR (va.outcome = 'applied' AND va.transition_from IN ('awaiting_payment', 'pending', 'expired', 'confirmed') "
    "AND va.transition_to = 'review'))))"
)

OPERATOR_ACCEPTANCE_TRIGGERS = (
    # -- lifecycle evidence immutability ----------------------------------------------------------
    "CREATE TRIGGER tg_vo_lifecycle_event_update BEFORE UPDATE ON verification_operator_identity_events "
    "BEGIN SELECT RAISE(ABORT, 'lifecycle evidence immutable'); END",
    "CREATE TRIGGER tg_vo_lifecycle_event_delete BEFORE DELETE ON verification_operator_identity_events "
    "BEGIN SELECT RAISE(ABORT, 'lifecycle evidence immutable'); END",
    "CREATE TRIGGER tg_vo_lifecycle_event_insert BEFORE INSERT ON verification_operator_identity_events "
    "WHEN NOT ("
    "(NEW.action = 'first_operator_bootstrapped' AND NEW.actor = 'local_admin' "
    "AND NEW.credential_id IS NULL AND NEW.related_credential_id IS NULL "
    "AND NEW.identity_lifecycle_revision IS 0 AND NEW.credential_lifecycle_revision IS NULL) "
    "OR (NEW.action IN ('identity_disabled', 'identity_enabled', 'identity_revoked') "
    "AND NEW.actor = 'local_admin' AND NEW.credential_id IS NULL AND NEW.related_credential_id IS NULL "
    "AND NEW.identity_lifecycle_revision IS NOT NULL AND NEW.credential_lifecycle_revision IS NULL) "
    "OR (NEW.action = 'credential_revoked' AND NEW.actor = 'local_admin' "
    "AND NEW.credential_id IS NOT NULL AND NEW.related_credential_id IS NULL "
    "AND NEW.identity_lifecycle_revision IS NULL AND NEW.credential_lifecycle_revision IS NOT NULL) "
    "OR (NEW.action = 'credential_rotated' AND NEW.actor = 'local_admin' "
    "AND NEW.credential_id IS NOT NULL AND NEW.related_credential_id IS NOT NULL "
    "AND NEW.identity_lifecycle_revision IS NULL AND NEW.credential_lifecycle_revision IS NULL)) "
    "BEGIN SELECT RAISE(ABORT, 'lifecycle event shape invalid'); END",
    "CREATE TRIGGER tg_vo_lifecycle_event_identity_state BEFORE INSERT ON verification_operator_identity_events "
    "WHEN NEW.action IN ('identity_disabled', 'identity_enabled', 'identity_revoked') "
    "AND NOT EXISTS (SELECT 1 FROM verification_operator_identities i "
    "WHERE i.operator_id = NEW.operator_id AND i.lifecycle_revision = NEW.identity_lifecycle_revision "
    "AND ((NEW.action = 'identity_disabled' AND i.status = 'disabled' AND i.acceptance_capability = 0) "
    "OR (NEW.action = 'identity_enabled' AND i.status = 'active' AND i.acceptance_capability = 1) "
    "OR (NEW.action = 'identity_revoked' AND i.status = 'revoked' AND i.acceptance_capability = 0))) "
    "BEGIN SELECT RAISE(ABORT, 'identity lifecycle event state mismatch'); END",
    "CREATE TRIGGER tg_vo_lifecycle_event_credential_state BEFORE INSERT ON verification_operator_identity_events "
    "WHEN NEW.action = 'credential_revoked' "
    "AND NOT EXISTS (SELECT 1 FROM verification_operator_credentials c "
    "WHERE c.credential_id = NEW.credential_id AND c.operator_id = NEW.operator_id "
    "AND c.revoked_at IS NOT NULL AND c.lifecycle_revision = NEW.credential_lifecycle_revision) "
    "BEGIN SELECT RAISE(ABORT, 'credential revoke event mismatch'); END",
    # Aliases predecessor/successor (not old/new): SQLite resolves `new.`/`old.` to the trigger
    # pseudo-tables, shadowing FROM aliases of the same name (see the 0004 migration).
    "CREATE TRIGGER tg_vo_lifecycle_event_rotation BEFORE INSERT ON verification_operator_identity_events "
    "WHEN NEW.action = 'credential_rotated' "
    "AND NOT EXISTS (SELECT 1 FROM verification_operator_credentials predecessor "
    "JOIN verification_operator_credentials successor ON successor.credential_id = NEW.related_credential_id "
    "JOIN verification_operator_identities i ON i.operator_id = NEW.operator_id "
    "WHERE predecessor.credential_id = NEW.credential_id AND predecessor.operator_id = NEW.operator_id "
    "AND predecessor.revoked_at IS NOT NULL AND successor.operator_id = NEW.operator_id "
    "AND successor.revoked_at IS NULL "
    "AND successor.replaces_credential_id = predecessor.credential_id AND i.status = 'active' "
    "AND i.acceptance_capability = 1) "
    "BEGIN SELECT RAISE(ABORT, 'credential rotation event mismatch'); END",
    # -- identity lifecycle ------------------------------------------------------------------------
    "CREATE TRIGGER tg_vo_identity_insert BEFORE INSERT ON verification_operator_identities "
    "WHEN NEW.status IS NOT 'active' OR NEW.acceptance_capability IS NOT 1 "
    "OR NEW.lifecycle_revision IS NOT 0 OR EXISTS (SELECT 1 FROM verification_operator_identities) "
    "BEGIN SELECT RAISE(ABORT, 'identity bootstrap invalid'); END",
    "CREATE TRIGGER tg_vo_identity_update BEFORE UPDATE ON verification_operator_identities "
    "WHEN NEW.operator_id IS NOT OLD.operator_id OR NOT ("
    "(NEW.status IS OLD.status AND NEW.acceptance_capability IS OLD.acceptance_capability "
    "AND NEW.lifecycle_revision IS OLD.lifecycle_revision) "
    "OR (OLD.status = 'active' AND NEW.status = 'disabled' AND OLD.acceptance_capability = 1 "
    "AND NEW.acceptance_capability = 0 AND NEW.lifecycle_revision = OLD.lifecycle_revision + 1) "
    "OR (OLD.status = 'disabled' AND NEW.status = 'active' AND OLD.acceptance_capability = 0 "
    "AND NEW.acceptance_capability = 1 AND NEW.lifecycle_revision = OLD.lifecycle_revision + 1) "
    "OR (OLD.status = 'active' AND NEW.status = 'revoked' AND OLD.acceptance_capability = 1 "
    "AND NEW.acceptance_capability = 0 AND NEW.lifecycle_revision = OLD.lifecycle_revision + 1) "
    "OR (OLD.status = 'disabled' AND NEW.status = 'revoked' AND OLD.acceptance_capability = 0 "
    "AND NEW.acceptance_capability = 0 AND NEW.lifecycle_revision = OLD.lifecycle_revision + 1)) "
    "BEGIN SELECT RAISE(ABORT, 'identity lifecycle transition invalid'); END",
    "CREATE TRIGGER tg_vo_identity_delete BEFORE DELETE ON verification_operator_identities "
    "BEGIN SELECT RAISE(ABORT, 'identity records are permanent'); END",
    "CREATE TRIGGER tg_vo_identity_lifecycle_event AFTER UPDATE OF status, acceptance_capability "
    "ON verification_operator_identities WHEN OLD.status IS NOT NEW.status "
    "BEGIN INSERT INTO verification_operator_identity_events "
    "(event_id, operator_id, credential_id, related_credential_id, identity_lifecycle_revision, "
    "credential_lifecycle_revision, actor, action, at) VALUES "
    "(lower(hex(randomblob(16))), NEW.operator_id, NULL, NULL, NEW.lifecycle_revision, NULL, "
    "'local_admin', CASE WHEN OLD.status = 'active' AND NEW.status = 'disabled' "
    "THEN 'identity_disabled' WHEN OLD.status = 'disabled' AND NEW.status = 'active' "
    "THEN 'identity_enabled' WHEN OLD.status IN ('active', 'disabled') AND NEW.status = 'revoked' "
    "THEN 'identity_revoked' END, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')); END",
    "CREATE TRIGGER tg_vo_identity_bootstrap_event AFTER INSERT ON verification_operator_identities "
    "BEGIN INSERT INTO verification_operator_identity_events "
    "(event_id, operator_id, credential_id, related_credential_id, identity_lifecycle_revision, "
    "credential_lifecycle_revision, actor, action, at) VALUES "
    "(lower(hex(randomblob(16))), NEW.operator_id, NULL, NULL, 0, NULL, 'local_admin', "
    "'first_operator_bootstrapped', strftime('%Y-%m-%dT%H:%M:%SZ', 'now')); END",
    # -- credential lifecycle ----------------------------------------------------------------------
    "CREATE TRIGGER tg_vo_credential_insert BEFORE INSERT ON verification_operator_credentials "
    "WHEN NOT EXISTS (SELECT 1 FROM verification_operator_identities i "
    "WHERE i.operator_id = NEW.operator_id AND i.status = 'active' AND i.acceptance_capability = 1) "
    "OR NOT ("
    "(NEW.replaces_credential_id IS NULL AND NEW.revoked_at IS NULL AND NEW.lifecycle_revision = 0 "
    "AND NOT EXISTS (SELECT 1 FROM verification_operator_credentials existing "
    "WHERE existing.operator_id = NEW.operator_id)) "
    "OR (NEW.replaces_credential_id IS NOT NULL AND NEW.revoked_at IS NULL AND NEW.lifecycle_revision = 0 "
    "AND EXISTS (SELECT 1 FROM verification_operator_credentials old "
    "WHERE old.credential_id = NEW.replaces_credential_id AND old.operator_id = NEW.operator_id "
    "AND old.revoked_at IS NOT NULL) "
    "AND NOT EXISTS (SELECT 1 FROM verification_operator_credentials active "
    "WHERE active.operator_id = NEW.operator_id AND active.revoked_at IS NULL))) "
    "BEGIN SELECT RAISE(ABORT, 'credential insertion invalid'); END",
    "CREATE TRIGGER tg_vo_credential_update BEFORE UPDATE ON verification_operator_credentials "
    "WHEN NEW.credential_id IS NOT OLD.credential_id OR NEW.operator_id IS NOT OLD.operator_id "
    "OR NEW.credential_digest IS NOT OLD.credential_digest OR NEW.created_at IS NOT OLD.created_at "
    "OR NEW.replaces_credential_id IS NOT OLD.replaces_credential_id "
    "OR NOT ((NEW.revoked_at IS OLD.revoked_at AND NEW.lifecycle_revision IS OLD.lifecycle_revision) "
    "OR (OLD.revoked_at IS NULL AND NEW.revoked_at IS NOT NULL "
    "AND NEW.lifecycle_revision = OLD.lifecycle_revision + 1)) "
    "BEGIN SELECT RAISE(ABORT, 'credential lifecycle immutability invalid'); END",
    "CREATE TRIGGER tg_vo_credential_delete BEFORE DELETE ON verification_operator_credentials "
    "BEGIN SELECT RAISE(ABORT, 'credential records are permanent'); END",
    "CREATE TRIGGER tg_vo_credential_revoked_event AFTER UPDATE OF revoked_at "
    "ON verification_operator_credentials WHEN OLD.revoked_at IS NULL AND NEW.revoked_at IS NOT NULL "
    "BEGIN INSERT INTO verification_operator_identity_events "
    "(event_id, operator_id, credential_id, related_credential_id, identity_lifecycle_revision, "
    "credential_lifecycle_revision, actor, action, at) VALUES "
    "(lower(hex(randomblob(16))), NEW.operator_id, NEW.credential_id, NULL, NULL, "
    "NEW.lifecycle_revision, 'local_admin', 'credential_revoked', NEW.revoked_at); END",
    "CREATE TRIGGER tg_vo_credential_rotated_event AFTER INSERT ON verification_operator_credentials "
    "WHEN NEW.replaces_credential_id IS NOT NULL "
    "BEGIN INSERT INTO verification_operator_identity_events "
    "(event_id, operator_id, credential_id, related_credential_id, identity_lifecycle_revision, "
    "credential_lifecycle_revision, actor, action, at) VALUES "
    "(lower(hex(randomblob(16))), NEW.operator_id, NEW.replaces_credential_id, NEW.credential_id, "
    "NULL, NULL, 'local_admin', 'credential_rotated', strftime('%Y-%m-%dT%H:%M:%SZ', 'now')); END",
    # -- acceptance audit --------------------------------------------------------------------------
    f"CREATE TRIGGER tg_vo_acceptance_audit_insert BEFORE INSERT ON verification_operator_acceptance_audit "
    f"WHEN NOT EXISTS (SELECT 1 FROM verification_operator_acceptances x "
    f"JOIN donation_verifications d ON d.intent_id = x.intent_id "
    f"JOIN verification_attempts va ON va.attempt_id = NEW.source_attempt_id "
    f"JOIN verification_operator_credentials c ON c.credential_id = NEW.credential_id "
    f"JOIN verification_operator_identities i ON i.operator_id = NEW.operator_id "
    f"WHERE x.key_hash = NEW.key_hash AND d.intent_id = x.intent_id AND d.state = 'review' "
    f"AND d.last_result_attempt_id = NEW.source_attempt_id AND d.seen_txid IS x.accepted_txid "
    f"AND d.seen_output_pool IS x.accepted_output_pool AND d.seen_output_index IS x.accepted_output_index "
    f"AND va.intent_id = d.intent_id AND va.finished_at IS NOT NULL AND va.txid IS d.seen_txid "
    f"AND va.output_pool IS d.seen_output_pool AND va.output_index IS d.seen_output_index "
    f"AND c.operator_id = i.operator_id AND c.revoked_at IS NULL AND i.status = 'active' "
    f"AND i.acceptance_capability = 1 "
    f"AND (d.review_reason IS NULL OR d.review_reason NOT IN ('payment_identity_changed', "
    f"'confirmed_payment_moved', 'multiple_outputs_carry_reference')) AND {_VA_ELIGIBLE}) "
    f"BEGIN SELECT RAISE(ABORT, 'acceptance audit invalid'); END",
    "CREATE TRIGGER tg_vo_acceptance_audit_update BEFORE UPDATE ON verification_operator_acceptance_audit "
    "BEGIN SELECT RAISE(ABORT, 'acceptance audit immutable'); END",
    "CREATE TRIGGER tg_vo_acceptance_audit_delete BEFORE DELETE ON verification_operator_acceptance_audit "
    "BEGIN SELECT RAISE(ABORT, 'acceptance audit immutable'); END",
    "CREATE TRIGGER tg_vo_request_acceptance_audit_insert BEFORE INSERT ON verification_operator_requests "
    "WHEN NEW.accept = 1 AND NOT EXISTS (SELECT 1 FROM verification_operator_acceptance_audit a "
    "JOIN verification_operator_acceptances x ON x.key_hash = a.key_hash "
    "JOIN donation_verifications d ON d.intent_id = x.intent_id "
    "WHERE a.key_hash = NEW.key_hash AND x.intent_id = NEW.intent_id AND d.intent_id = NEW.intent_id "
    "AND d.state = 'review' AND d.version = NEW.expected_version "
    "AND NEW.result_version = NEW.expected_version + 1 AND NEW.result_state = 'confirmed') "
    "BEGIN SELECT RAISE(ABORT, 'acceptance request audit missing'); END",
    # -- verification event link --------------------------------------------------------------------
    f"CREATE TRIGGER tg_vo_event_operator_insert BEFORE INSERT ON verification_events WHEN "
    f"((NEW.operator_request_hash IS NOT NULL AND NOT EXISTS (SELECT 1 FROM verification_operator_requests r "
    f"JOIN verification_operator_acceptances x ON x.key_hash = r.key_hash "
    f"JOIN verification_operator_acceptance_audit a ON a.key_hash = r.key_hash "
    f"JOIN verification_operator_identities i ON i.operator_id = a.operator_id "
    f"JOIN verification_operator_credentials c ON c.credential_id = a.credential_id "
    f"JOIN donation_verifications d ON d.intent_id = r.intent_id "
    f"JOIN verification_attempts va ON va.attempt_id = a.source_attempt_id "
    f"JOIN verification_output_claims voc ON voc.intent_id = r.intent_id "
    f"AND voc.txid = d.claimed_txid AND voc.output_pool = d.claimed_output_pool "
    f"AND voc.output_index = d.claimed_output_index "
    f"WHERE r.key_hash IS NEW.operator_request_hash AND r.accept = 1 AND r.intent_id IS NEW.intent_id "
    f"AND NEW.reason IS r.reason AND r.result_state = 'confirmed' AND r.outcome = 'operator_resolved' "
    f"AND r.result_version = d.version AND r.expected_version + 1 = r.result_version "
    f"AND x.intent_id = r.intent_id AND x.accepted_txid IS d.seen_txid "
    f"AND x.accepted_output_pool IS d.seen_output_pool AND x.accepted_output_index IS d.seen_output_index "
    f"AND d.state = 'confirmed' AND d.confirmation_method = 'operator_reviewed' "
    f"AND d.claimed_txid IS x.accepted_txid AND d.claimed_output_pool IS x.accepted_output_pool "
    f"AND d.claimed_output_index IS x.accepted_output_index AND d.last_result_attempt_id IS a.source_attempt_id "
    f"AND c.operator_id = i.operator_id AND c.revoked_at IS NULL AND i.status = 'active' "
    f"AND i.acceptance_capability = 1 AND va.intent_id = d.intent_id AND va.finished_at IS NOT NULL "
    f"AND va.txid IS d.seen_txid AND va.output_pool IS d.seen_output_pool "
    f"AND va.output_index IS d.seen_output_index "
    f"AND ((voc.claimed_by = 'operator' AND voc.operator_request IS r.key_hash) "
    f"OR (voc.claimed_by = 'operator' AND voc.operator_request IS NOT r.key_hash AND EXISTS "
    f"(SELECT 1 FROM verification_operator_requests old_request "
    f"JOIN verification_operator_acceptances old_acceptance ON old_acceptance.key_hash = old_request.key_hash "
    f"WHERE old_request.key_hash = voc.operator_request AND old_request.accept = 1 "
    f"AND old_request.intent_id = r.intent_id AND old_acceptance.intent_id = r.intent_id "
    f"AND old_acceptance.accepted_txid = voc.txid AND old_acceptance.accepted_output_pool = voc.output_pool "
    f"AND old_acceptance.accepted_output_index = voc.output_index)) "
    f"OR (voc.claimed_by = 'verifier' AND EXISTS (SELECT 1 FROM verification_attempts claim_attempt "
    f"WHERE claim_attempt.attempt_id = voc.attempt_id AND claim_attempt.intent_id = voc.intent_id "
    f"AND claim_attempt.finished_at IS NOT NULL AND claim_attempt.outcome = 'applied' "
    f"AND claim_attempt.status = 'confirmed' AND claim_attempt.transition_to = 'confirmed' "
    f"AND claim_attempt.txid = voc.txid AND claim_attempt.output_pool = voc.output_pool "
    f"AND claim_attempt.output_index = voc.output_index))) "
    f"AND {_VA_ELIGIBLE})) "
    f"OR (NEW.operator_request_hash IS NULL AND (NEW.actor IS 'operator' "
    f"OR NEW.action IS 'verification.review_resolved') AND NOT (NEW.actor IS 'operator' "
    f"AND NEW.action IS 'verification.review_resolved' AND NEW.from_state IS 'review' "
    f"AND NEW.to_state IS 'expired')) "
    f"OR (NEW.operator_request_hash IS NULL AND NEW.actor IS 'operator' "
    f"AND NEW.action IS 'verification.review_resolved' AND NEW.from_state IS 'review' "
    f"AND NEW.to_state IS 'expired' AND NOT EXISTS (SELECT 1 FROM verification_operator_requests r "
    f"JOIN donation_verifications d ON d.intent_id = r.intent_id WHERE r.intent_id = NEW.intent_id "
    f"AND r.accept = 0 AND r.result_state = 'expired' AND r.result_version = d.version "
    f"AND r.expected_version + 1 = r.result_version AND NEW.reason IS r.reason AND d.state = 'expired' "
    f"AND NOT EXISTS (SELECT 1 FROM verification_operator_acceptances x WHERE x.key_hash = r.key_hash) "
    f"AND NOT EXISTS (SELECT 1 FROM verification_operator_acceptance_audit a "
    f"WHERE a.key_hash = r.key_hash))) "
    f"OR (NEW.operator_request_hash IS NOT NULL AND (NEW.actor IS NOT 'operator' "
    f"OR NEW.action IS NOT 'verification.review_resolved' OR NEW.from_state IS NOT 'review' "
    f"OR NEW.to_state IS NOT 'confirmed'))) "
    f"BEGIN SELECT RAISE(ABORT, 'operator verification event invalid'); END",
    "CREATE TRIGGER tg_vo_verification_event_update BEFORE UPDATE ON verification_events WHEN "
    "((OLD.operator_request_hash IS NULL AND NEW.operator_request_hash IS NOT NULL) "
    "OR (OLD.operator_request_hash IS NOT NULL AND NEW.operator_request_hash IS NULL) "
    "OR OLD.operator_request_hash IS NOT NEW.operator_request_hash "
    "OR (OLD.operator_request_hash IS NOT NULL AND (NEW.id IS NOT OLD.id "
    "OR NEW.intent_id IS NOT OLD.intent_id OR NEW.at IS NOT OLD.at OR NEW.actor IS NOT OLD.actor "
    "OR NEW.action IS NOT OLD.action OR NEW.from_state IS NOT OLD.from_state "
    "OR NEW.to_state IS NOT OLD.to_state OR NEW.reason IS NOT OLD.reason))) "
    "BEGIN SELECT RAISE(ABORT, 'verification event immutable'); END",
    "CREATE TRIGGER tg_vo_verification_event_delete BEFORE DELETE ON verification_events "
    "WHEN OLD.operator_request_hash IS NOT NULL "
    "BEGIN SELECT RAISE(ABORT, 'linked verification event immutable'); END",
    # -- audited source attempts are permanent -------------------------------------------------------
    "CREATE TRIGGER tg_vo_attempt_acceptance_update BEFORE UPDATE ON verification_attempts "
    "WHEN EXISTS (SELECT 1 FROM verification_operator_acceptance_audit a "
    "WHERE a.source_attempt_id = OLD.attempt_id) "
    "BEGIN SELECT RAISE(ABORT, 'audited source attempt immutable'); END",
    "CREATE TRIGGER tg_vo_attempt_acceptance_delete BEFORE DELETE ON verification_attempts "
    "WHEN EXISTS (SELECT 1 FROM verification_operator_acceptance_audit a "
    "WHERE a.source_attempt_id = OLD.attempt_id) "
    "BEGIN SELECT RAISE(ABORT, 'audited source attempt immutable'); END",
)

_OPERATOR_ACCEPTANCE_OWNERS = {
    "verification_operator_identities": VerificationOperatorIdentity,
    "verification_operator_credentials": VerificationOperatorCredential,
    "verification_operator_identity_events": VerificationOperatorIdentityEvent,
    "verification_operator_acceptance_audit": VerificationOperatorAcceptanceAudit,
    "verification_events": VerificationEvent,
    "verification_attempts": VerificationAttempt,
    "verification_operator_requests": VerificationOperatorRequest,
}

for _statement in OPERATOR_ACCEPTANCE_TRIGGERS:
    _on = _statement.split(" ON ", 1)[1].split()[0]
    event.listen(_OPERATOR_ACCEPTANCE_OWNERS[_on].__table__, "after_create", DDL(_statement))
