from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class OrganizationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    official_url: str
    headquarters: str
    operating_regions: str
    description: str
    verification_status: str
    source_checked_at: str | None
    source_check_note: str | None
    official_donation_url: str | None
    veilcare_authorized: bool


class CampaignUpdateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    date: str
    kind: str
    title: str
    body: str
    evidence_url: str | None
    is_demo: bool


class ProgressOut(BaseModel):
    goal_zat: int | None
    confirmed_testnet_zat: int
    simulated_zat: int
    confirmed_testnet_count: int
    simulated_count: int


class CampaignOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    summary: str
    category: str
    region: str
    countries: list[str]
    listing_type: str
    source_status: str
    source_url: str | None
    source_checked_at: str | None
    source_published_at: str | None
    source_check_note: str | None
    accepts_veilcare_donations: bool
    organization: OrganizationOut | None


class CampaignDetailOut(CampaignOut):
    updates: list[CampaignUpdateOut]
    progress: ProgressOut | None


class DonationIntentIn(BaseModel):
    campaign_id: str = Field(min_length=1, max_length=80)
    amount_zat: int = Field(gt=0, le=1_000 * 100_000_000)
    mode: Literal["simulated", "testnet_manual"]


class DonationIntentOut(BaseModel):
    id: str
    campaign_id: str
    amount_zat: int
    network: str
    mode: str
    simulated: bool
    recipient_address: str | None
    payment_uri: str | None
    reference: str
    status: str
    created_at: datetime
    expires_at: datetime
    confirmed_at: datetime | None
    txid: str | None
    confirmation_method: str | None


class DonationIntentCreated(DonationIntentOut):
    receipt_token: str = Field(description="Shown once. Only its SHA-256 hash is stored.")


class OperatorConfirmIn(BaseModel):
    txid: str = Field(pattern=r"^[0-9a-fA-F]{64}$")


class ReceiptVerifyIn(BaseModel):
    receipt_token: str = Field(min_length=16, max_length=128)


class ReceiptVerifyOut(BaseModel):
    valid: bool
    campaign_title: str | None = None
    amount_zat: int | None = None
    status: str | None = None
    simulated: bool | None = None
    network: str | None = None
    confirmed_at: datetime | None = None
    txid: str | None = None


class AddressCheckIn(BaseModel):
    address: str = Field(max_length=1000)


class AddressCheckOut(BaseModel):
    valid: bool
    network: str | None
    kind: str | None
    reason: str | None


class CredentialIssueIn(BaseModel):
    holder_jwk: dict[str, Any]
    claims: dict[str, Any]


class CredentialIssueOut(BaseModel):
    sd_jwt: str
    jti: str
    issued_at: datetime
    expires_at: datetime
    credential_type: str
    disclaimer: str


class ChallengeIn(BaseModel):
    purpose: str = Field(default="program-eligibility", max_length=80)


class ChallengeOut(BaseModel):
    nonce: str
    audience: str
    purpose: str


class PresentationIn(BaseModel):
    presentation: str = Field(min_length=10, max_length=20_000)
    nonce: str = Field(min_length=16, max_length=64)


class PresentationOut(BaseModel):
    verified: bool
    disclosed_claims: dict[str, Any]
    issuer: str | None = None
    credential_type: str | None = None
    expires_at: datetime | None = None
    error: str | None = None
    method: str = "SD-JWT (RFC 9901) + ES256 signature + key binding. Selective disclosure — not a zero-knowledge proof."


class AuditEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    at: datetime
    actor: str
    action: str
    subject_type: str
    subject_id: str
    detail: str
    prev_hash: str
    hash: str


class AuditChainOut(BaseModel):
    valid: bool
    events_checked: int
    first_broken_id: int | None
