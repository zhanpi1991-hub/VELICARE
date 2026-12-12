from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import AuditEvent, Campaign, CredentialRecord, DonationIntent, Organization
from ..schemas import AuditChainOut, AuditEventOut
from ..services import audit
from .campaigns import campaign_progress

router = APIRouter(prefix="/api", tags=["transparency"])


@router.get("/impact/summary")
def impact_summary(db: Session = Depends(get_db)):
    """Aggregates only. No per-donor rows are ever exposed."""
    campaigns = list(db.scalars(select(Campaign)))
    by_listing: dict[str, int] = {}
    by_category: dict[str, int] = {}
    for c in campaigns:
        by_listing[c.listing_type] = by_listing.get(c.listing_type, 0) + 1
        by_category[c.category] = by_category.get(c.category, 0) + 1
    demo = []
    for c in campaigns:
        p = campaign_progress(db, c)
        if p:
            demo.append({"campaign_id": c.id, "title": c.title, **p.model_dump()})
    status_counts = dict(db.execute(select(DonationIntent.status, func.count()).group_by(DonationIntent.status)).all())
    return {
        "organizations": db.scalar(select(func.count()).select_from(Organization)),
        "listings_by_type": by_listing,
        "listings_by_category": by_category,
        "sources_verified": sum(1 for c in campaigns if c.source_status == "official_source_verified"),
        "sources_pending": sum(1 for c in campaigns if c.source_status == "source_check_pending"),
        "veilcare_authorized_partners": db.scalar(
            select(func.count()).select_from(Organization).where(Organization.veilcare_authorized.is_(True))
        ),
        "donation_intents_by_status": status_counts,
        "credentials_issued": db.scalar(select(func.count()).select_from(CredentialRecord)),
        "demo_campaign_progress": demo,
        "note": "Real organizations' figures are not shown: VEILCARE does not process their donations and will not estimate their impact.",
    }


@router.get("/audit/events", response_model=list[AuditEventOut])
def audit_events(db: Session = Depends(get_db), limit: int = Query(50, ge=1, le=200)):
    return list(db.scalars(select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit)))


@router.get("/audit/verify", response_model=AuditChainOut)
def audit_verify(db: Session = Depends(get_db)):
    valid, count, broken = audit.verify_chain(db)
    return AuditChainOut(valid=valid, events_checked=count, first_broken_id=broken)
