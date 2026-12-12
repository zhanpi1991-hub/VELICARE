from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from ..db import get_db
from ..models import Campaign, DonationIntent, Organization
from ..schemas import CampaignDetailOut, CampaignOut, CampaignUpdateOut, OrganizationOut, ProgressOut

router = APIRouter(prefix="/api", tags=["campaigns"])

CATEGORIES = {"medical_aid", "education", "clean_water", "disaster_relief", "environment", "humanitarian"}
LISTING_TYPES = {"informational", "demonstration", "partner_authorized"}


def _campaign_out(c: Campaign) -> dict:
    return {
        **{k: getattr(c, k) for k in (
            "id", "title", "summary", "category", "region", "listing_type", "source_status", "source_url",
            "source_checked_at", "source_published_at", "source_check_note", "accepts_veilcare_donations",
        )},
        "countries": [x for x in c.countries.split(",") if x],
        "organization": OrganizationOut.model_validate(c.organization) if c.organization else None,
    }


def campaign_progress(db: Session, campaign: Campaign) -> ProgressOut | None:
    if not campaign.accepts_veilcare_donations:
        return None
    rows = db.execute(
        select(DonationIntent.mode, func.count(), func.coalesce(func.sum(DonationIntent.amount_zat), 0))
        .where(DonationIntent.campaign_id == campaign.id, DonationIntent.status == "confirmed")
        .group_by(DonationIntent.mode)
    ).all()
    agg = {mode: (count, total) for mode, count, total in rows}
    return ProgressOut(
        goal_zat=campaign.goal_zat,
        confirmed_testnet_zat=int(agg.get("testnet_manual", (0, 0))[1]),
        simulated_zat=int(agg.get("simulated", (0, 0))[1]),
        confirmed_testnet_count=int(agg.get("testnet_manual", (0, 0))[0]),
        simulated_count=int(agg.get("simulated", (0, 0))[0]),
    )


@router.get("/campaigns", response_model=list[CampaignOut])
def list_campaigns(
    db: Session = Depends(get_db),
    q: str | None = Query(None, max_length=100),
    category: str | None = None,
    country: str | None = Query(None, max_length=10),
    listing_type: str | None = None,
):
    if category and category not in CATEGORIES:
        raise HTTPException(422, f"category must be one of {sorted(CATEGORIES)}")
    if listing_type and listing_type not in LISTING_TYPES:
        raise HTTPException(422, f"listing_type must be one of {sorted(LISTING_TYPES)}")
    stmt = select(Campaign).options(selectinload(Campaign.organization)).order_by(Campaign.listing_type.desc(), Campaign.title)
    if category:
        stmt = stmt.where(Campaign.category == category)
    if listing_type:
        stmt = stmt.where(Campaign.listing_type == listing_type)
    campaigns = list(db.scalars(stmt))
    if country:
        cc = country.upper()
        campaigns = [c for c in campaigns if cc in c.countries.split(",")]
    if q:
        needle = q.lower()
        campaigns = [
            c for c in campaigns
            if needle in c.title.lower() or needle in c.summary.lower() or needle in c.region.lower()
            or (c.organization and needle in c.organization.name.lower())
        ]
    return [_campaign_out(c) for c in campaigns]


@router.get("/campaigns/{campaign_id}", response_model=CampaignDetailOut)
def get_campaign(campaign_id: str, db: Session = Depends(get_db)):
    c = db.scalars(
        select(Campaign).options(selectinload(Campaign.organization), selectinload(Campaign.updates)).where(Campaign.id == campaign_id)
    ).first()
    if not c:
        raise HTTPException(404, "campaign not found")
    return {
        **_campaign_out(c),
        "updates": [CampaignUpdateOut.model_validate(u) for u in c.updates],
        "progress": campaign_progress(db, c),
    }


@router.get("/organizations", response_model=list[OrganizationOut])
def list_organizations(db: Session = Depends(get_db)):
    return list(db.scalars(select(Organization).order_by(Organization.name)))


@router.get("/organizations/{org_id}", response_model=OrganizationOut)
def get_organization(org_id: str, db: Session = Depends(get_db)):
    org = db.get(Organization, org_id)
    if not org:
        raise HTTPException(404, "organization not found")
    return org
