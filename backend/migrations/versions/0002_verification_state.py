"""Persistent verification state (Phase E2.2).

Revision ID: 0002_verification_state
Revises: 0001_baseline

Creates four internal tables. `donation_intents` and every baseline table are left unchanged:
* donation_verifications          one row per wallet-verified intent (state, versions, pacing)
* verification_attempts           attempt history, one running attempt per intent at most
* verification_events             verification audit entries (internal, never deleted)
* verification_operator_requests  operator idempotency (SHA-256 of the key only)

Output claims are NOT created here (Phase E2.3).

FROZEN once committed: change the schema with a new revision. The DDL is written out by hand and
must equal what `app/models.py` produces; tests compare the two byte for byte.

Downgrade drops the four tables only when every one of them is empty, so it can never discard
verification history or idempotency records. Use `python -m app.db_admin downgrade`.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_verification_state"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None

# Tables this revision's downgrade drops. `app.migrations.downgrade_database` refuses to run a
# downgrade through any revision that does not declare this, or whose tables hold rows.
DOWNGRADE_TABLES = (
    "verification_operator_requests",
    "verification_events",
    "verification_attempts",
    "donation_verifications",
)

_TXID_OK = "(length({c}) = 64 AND {c} NOT GLOB '*[^0-9a-f]*')"

CREATED_HEIGHT_TRIGGER = (
    "CREATE TRIGGER tg_dv_created_height_fixed BEFORE UPDATE OF created_height ON donation_verifications "
    "WHEN OLD.created_height IS NOT NULL AND NEW.created_height IS NOT OLD.created_height "
    "BEGIN SELECT RAISE(ABORT, 'created_height is immutable'); END"
)


def upgrade() -> None:
    op.create_table(
        "donation_verifications",
        sa.Column("intent_id", sa.String(36), sa.ForeignKey("donation_intents.id"), primary_key=True),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("row_revision", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("created_height", sa.Integer(), nullable=True),
        sa.Column("seen_txid", sa.String(64), nullable=True),
        sa.Column("seen_output_pool", sa.Integer(), nullable=True),
        sa.Column("seen_output_index", sa.Integer(), nullable=True),
        sa.Column("seen_mined_height", sa.Integer(), nullable=True),
        sa.Column("claimed_txid", sa.String(64), nullable=True),
        sa.Column("claimed_output_pool", sa.Integer(), nullable=True),
        sa.Column("claimed_output_index", sa.Integer(), nullable=True),
        sa.Column("confirmation_method", sa.String(20), nullable=True),
        sa.Column("review_reason", sa.String(64), nullable=True),
        sa.Column("last_result_at", sa.DateTime(), nullable=True),
        sa.Column("last_result_attempt_id", sa.String(36), nullable=True),
        sa.Column("consecutive_retryable", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("next_check_after", sa.DateTime(), nullable=True),
        sa.Column("auto_paused", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("in_flight_attempt_id", sa.String(36), nullable=True),
        sa.Column("in_flight_since", sa.DateTime(), nullable=True),
        sa.Column("last_attempt_id", sa.String(36), nullable=True),
        sa.Column("last_attempt_finished_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("state IN ('awaiting_payment','pending','review','confirmed','expired')", name="ck_dv_state"),
        sa.CheckConstraint("version >= 0 AND row_revision >= 0 AND consecutive_retryable >= 0", name="ck_dv_counters"),
        sa.CheckConstraint("created_height IS NULL OR created_height BETWEEN 1 AND 4294967295", name="ck_dv_height"),
        sa.CheckConstraint("(seen_txid IS NULL) = (seen_output_pool IS NULL) AND (seen_txid IS NULL) = (seen_output_index IS NULL)",
                           name="ck_dv_seen"),
        sa.CheckConstraint("(claimed_txid IS NULL) = (claimed_output_pool IS NULL) "
                           "AND (claimed_txid IS NULL) = (claimed_output_index IS NULL)", name="ck_dv_claimed"),
        sa.CheckConstraint(f"(seen_txid IS NULL OR {_TXID_OK.format(c='seen_txid')}) "
                           f"AND (claimed_txid IS NULL OR {_TXID_OK.format(c='claimed_txid')})", name="ck_dv_txids"),
        sa.CheckConstraint("confirmation_method IS NULL OR confirmation_method IN ('wallet_verified','operator_reviewed')",
                           name="ck_dv_method"),
        sa.CheckConstraint("state <> 'review' OR review_reason IS NOT NULL", name="ck_dv_review"),
        sa.CheckConstraint("(in_flight_attempt_id IS NULL) = (in_flight_since IS NULL)", name="ck_dv_in_flight"),
        sa.CheckConstraint("auto_paused IN (0, 1)", name="ck_dv_paused"),
    )
    op.create_index("ix_dv_due", "donation_verifications", ["next_check_after"],
                    sqlite_where=sa.text("auto_paused = 0 AND next_check_after IS NOT NULL"))
    op.execute(CREATED_HEIGHT_TRIGGER)

    op.create_table(
        "verification_attempts",
        sa.Column("attempt_id", sa.String(36), primary_key=True),
        sa.Column("intent_id", sa.String(36), sa.ForeignKey("donation_verifications.intent_id"), nullable=False),
        sa.Column("triggered_by", sa.String(10), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("base_version", sa.Integer(), nullable=False),
        sa.Column("superseded_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("outcome", sa.String(20), nullable=True),
        sa.Column("status", sa.String(10), nullable=True),
        sa.Column("reason", sa.String(64), nullable=True),
        sa.Column("retry", sa.String(10), nullable=True),
        sa.Column("txid", sa.String(64), nullable=True),
        sa.Column("output_pool", sa.Integer(), nullable=True),
        sa.Column("output_index", sa.Integer(), nullable=True),
        sa.Column("mined_height", sa.Integer(), nullable=True),
        sa.Column("confirmations", sa.Integer(), nullable=True),
        sa.Column("schema_version", sa.String(71), nullable=True),
        sa.Column("verified_at", sa.DateTime(), nullable=True),
        sa.Column("transition_from", sa.String(20), nullable=True),
        sa.Column("transition_to", sa.String(20), nullable=True),
        sa.CheckConstraint("triggered_by IN ('donor','operator','sweep')", name="ck_va_trigger"),
        sa.CheckConstraint("outcome IS NULL OR outcome IN ('applied','no_change','stale_discarded','reader_error',"
                           "'result_invalid','not_attempted')", name="ck_va_outcome"),
        sa.CheckConstraint("(finished_at IS NULL) = (outcome IS NULL)", name="ck_va_finished"),
        sa.CheckConstraint("status IS NULL OR status IN ('confirmed','pending','not_found','rejected','error')",
                           name="ck_va_status"),
        sa.CheckConstraint("retry IS NULL OR retry IN ('none','later','fix_input','operator')", name="ck_va_retry"),
        sa.CheckConstraint("(output_pool IS NULL) = (output_index IS NULL) AND (output_pool IS NULL OR txid IS NOT NULL)",
                           name="ck_va_identity"),
        sa.CheckConstraint(f"txid IS NULL OR {_TXID_OK.format(c='txid')}", name="ck_va_txid"),
        sa.CheckConstraint("(status IS NULL) = (verified_at IS NULL)", name="ck_va_result"),
        sa.CheckConstraint("(transition_from IS NULL) = (transition_to IS NULL)", name="ck_va_transition"),
        sa.CheckConstraint("(output_index IS NULL OR output_index >= 0) AND (mined_height IS NULL OR mined_height >= 1) "
                           "AND (confirmations IS NULL OR confirmations >= 0)", name="ck_va_ranges"),
    )
    op.create_index("ux_va_running", "verification_attempts", ["intent_id"], unique=True,
                    sqlite_where=sa.text("finished_at IS NULL AND superseded_at IS NULL"))
    op.create_index("ix_va_intent", "verification_attempts", ["intent_id", "started_at"])
    op.create_index("ix_va_finished", "verification_attempts", ["finished_at"])

    op.create_table(
        "verification_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("intent_id", sa.String(36), sa.ForeignKey("donation_verifications.intent_id"), nullable=False),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("actor", sa.String(10), nullable=False),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("from_state", sa.String(20), nullable=False),
        sa.Column("to_state", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(64), nullable=True),
        sa.CheckConstraint("actor IN ('verifier','clock','operator')", name="ck_ve_actor"),
        sa.CheckConstraint("action IN ('verification.transition','verification.review_resolved')", name="ck_ve_action"),
    )
    op.create_index("ix_ve_intent", "verification_events", ["intent_id", "id"])

    op.create_table(
        "verification_operator_requests",
        sa.Column("key_hash", sa.String(64), primary_key=True),
        sa.Column("intent_id", sa.String(36), sa.ForeignKey("donation_verifications.intent_id"), nullable=False),
        sa.Column("accept", sa.Boolean(), nullable=False),
        sa.Column("expected_version", sa.Integer(), nullable=False),
        sa.Column("result_state", sa.String(20), nullable=False),
        sa.Column("result_version", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(_TXID_OK.format(c="key_hash"), name="ck_vor_key_hash"),
        sa.CheckConstraint("outcome = 'operator_resolved'", name="ck_vor_outcome"),
        sa.CheckConstraint("result_state IN ('confirmed','expired')", name="ck_vor_state"),
        sa.CheckConstraint("accept IN (0, 1)", name="ck_vor_accept"),
    )
    op.create_index("ix_vor_created", "verification_operator_requests", ["created_at"])


def downgrade() -> None:
    bind = op.get_bind()
    occupied = [t for t in DOWNGRADE_TABLES if bind.exec_driver_sql(f"SELECT count(*) FROM {t}").scalar()]
    if occupied:
        raise RuntimeError(
            "0002_verification_state cannot be downgraded: "
            + ", ".join(occupied)
            + " hold data that a downgrade would discard. Restore a backup instead (docs/architecture/E2_OPERATIONS.md)."
        )
    op.drop_index("ix_vor_created", table_name="verification_operator_requests")
    op.drop_table("verification_operator_requests")
    op.drop_index("ix_ve_intent", table_name="verification_events")
    op.drop_table("verification_events")
    op.drop_index("ix_va_finished", table_name="verification_attempts")
    op.drop_index("ix_va_intent", table_name="verification_attempts")
    op.drop_index("ux_va_running", table_name="verification_attempts")
    op.drop_table("verification_attempts")
    op.execute("DROP TRIGGER tg_dv_created_height_fixed")
    op.drop_index("ix_dv_due", table_name="donation_verifications")
    op.drop_table("donation_verifications")
