"""Tamper-evident audit log: each event commits to the previous event's SHA-256 hash."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AuditEvent

GENESIS = "0" * 64


def _digest(prev_hash: str, at: datetime, actor: str, action: str, subject_type: str, subject_id: str, detail: str) -> str:
    canonical = json.dumps(
        [prev_hash, at.isoformat(), actor, action, subject_type, subject_id, detail],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def record(db: Session, *, actor: str, action: str, subject_type: str, subject_id: str, detail: str = "") -> AuditEvent:
    last = db.scalars(select(AuditEvent).order_by(AuditEvent.id.desc()).limit(1)).first()
    prev_hash = last.hash if last else GENESIS
    at = datetime.now(UTC).replace(microsecond=0)
    event = AuditEvent(
        at=at,
        actor=actor,
        action=action,
        subject_type=subject_type,
        subject_id=subject_id,
        detail=detail,
        prev_hash=prev_hash,
        hash=_digest(prev_hash, at, actor, action, subject_type, subject_id, detail),
    )
    db.add(event)
    db.flush()
    return event


def verify_chain(db: Session) -> tuple[bool, int, int | None]:
    """Returns (valid, events_checked, first_broken_id)."""
    prev = GENESIS
    count = 0
    for ev in db.scalars(select(AuditEvent).order_by(AuditEvent.id)):
        at = ev.at if ev.at.tzinfo else ev.at.replace(tzinfo=UTC)
        expected = _digest(prev, at, ev.actor, ev.action, ev.subject_type, ev.subject_id, ev.detail)
        if ev.prev_hash != prev or ev.hash != expected:
            return False, count, ev.id
        prev = ev.hash
        count += 1
    return True, count, None
