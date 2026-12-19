"""VEILCARE API. Run: uvicorn app.main:app --reload --port 8000 (from backend/)."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select

from .config import Settings, get_settings
from .db import SharedTransactionManager, init_engine, session_factory
from .migrations import ensure_schema
from .models import Campaign, CampaignUpdate, Organization
from .seed_data import CAMPAIGNS, ORGANIZATIONS, UPDATES
from .services import audit
from .services.identity.sdjwt_service import load_or_create_issuer_key


def seed(settings: Settings) -> None:
    db = session_factory()()
    try:
        if db.scalars(select(Organization).limit(1)).first():
            return
        for o in ORGANIZATIONS:
            db.add(Organization(**o))
        for c in CAMPAIGNS:
            db.add(Campaign(**{"source_checked_at": "2026-12-12" if c.get("source_url") else None, **c}))
        db.flush()
        for u in UPDATES:
            db.add(CampaignUpdate(**u))
        audit.record(db, actor="system", action="seed.loaded", subject_type="dataset", subject_id="initial",
                     detail=f"organizations={len(ORGANIZATIONS)} campaigns={len(CAMPAIGNS)}")
        db.commit()
    finally:
        db.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Schema versioning (Phase E2.1): a new database is created from the migrations; an
        # existing one must already be at the head revision, otherwise startup stops with the
        # next step to take. Startup never upgrades or adopts an existing database
        # (docs/architecture/E2_OPERATIONS.md).
        ensure_schema(settings.database_url)
        init_engine(settings.database_url)
        transaction_manager = SharedTransactionManager(settings.database_url)
        app.state.transaction_manager = transaction_manager
        try:
            seed(settings)
            app.state.settings = settings
            app.state.issuer_key = load_or_create_issuer_key(settings.data_dir)
            yield
        finally:
            transaction_manager.dispose()
            app.state.transaction_manager = None

    app = FastAPI(title="VEILCARE API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Authorization"],
    )

    from .routers import campaigns, donations, identity, transparency, verification

    for r in (campaigns.router, donations.router, identity.router, transparency.router, verification.router):
        app.include_router(r)

    # No verification service exists in E1 production: there is no real wallet reader yet.
    # Tests inject one backed by a fake reader and an in-memory store.
    app.state.verification_service = None

    @app.get("/api/health")
    def health():
        return {"status": "ok", "network": "zcash-testnet", "version": "0.1.0"}

    return app


app = create_app()
