"""Database models.

Privacy boundary: nothing in these tables identifies a donor or a beneficiary.
- Donation intents hold an amount, a random reference and a *hash* of the donor's receipt token.
- Credential records hold only a credential id, type and timestamps — never the claims.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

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
