"""Persistent, atomic output claims (Phase E2.3.1).

Revision ID: 0003_output_claims
Revises: 0002_verification_state

Creates two tables, one index and fifteen triggers. No existing table is altered or rebuilt, so the
0001 and 0002 table definitions stay byte for byte as they were:
* verification_output_claims        one row per claimed output, permanent: the primary key
                                    (txid, output_pool, output_index) gives one intent per output,
                                    UNIQUE(intent_id) one output per intent
* verification_operator_acceptances the exact output an operator accepted, written in the same
                                    transaction as its operator request; permanent
* ux_dv_claim_pointer               parent key that lets each claim reference its record's
                                    claimed_* pointer (deferred foreign key, checked at COMMIT)

Triggers enforce, for every writer (not only this application):
* provenance: a verifier claim cites its own applied, confirmed attempt with the same output; an
  operator claim cites its own accepting request and that request's accepted output;
* claims, acceptances and operator requests are never updated or deleted; an attempt that is the
  provenance of a claim is frozen;
* a record may only become confirmed with a matching claim and with evidence matching its
  confirmation method; its claimed_* pointer is first set only by the update that enters
  confirmed, and once set never changes;
* confirmed is entered only from the states the service uses: awaiting_payment / pending
  (wallet_verified) and review (operator_reviewed);
* storage classes: identity values must be TEXT / INTEGER, never BLOB or REAL (U-12).

Upgrade refuses a database that already holds confirmations, claimed pointers, confirmation
methods, accepting operator requests or malformed identity values (`upgrade_problems`): claims are
never reconstructed for historical confirmations. The check runs before the backup (read-only, in
`app.migrations.upgrade_preflight`) and again inside the migration transaction.

Downgrade drops the two tables only while both are empty, so it can never discard a claim.

FROZEN once committed: change the schema with a new revision. The DDL must equal what
`app/models.py` produces; tests compare the two byte for byte.

Deviation from E2.3 architecture revision 4: the accepted output is stored in its own table
instead of three columns added to verification_operator_requests. SQLite's ALTER TABLE ADD COLUMN
writes table text that the models cannot reproduce, and the frozen 0002 table would change.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_output_claims"
down_revision = "0002_verification_state"
branch_labels = None
depends_on = None

# Tables this revision's downgrade drops (see app.migrations.downgrade_database).
DOWNGRADE_TABLES = ("verification_output_claims", "verification_operator_acceptances")

_TXID = "(typeof({c}) = 'text' AND length({c}) = 64 AND {c} NOT GLOB '*[^0-9a-f]*')"
_POOL = "(typeof({c}) = 'integer' AND {c} = 4)"
_INDEX = "(typeof({c}) = 'integer' AND {c} BETWEEN 0 AND 2147483648)"


def _seen_ok(p: str) -> str:
    return (f"({p}.seen_txid IS NULL OR ({_TXID.format(c=p + '.seen_txid')} AND {_POOL.format(c=p + '.seen_output_pool')} "
            f"AND {_INDEX.format(c=p + '.seen_output_index')}))")


def _claimed_ok(p: str) -> str:
    return (f"({p}.claimed_txid IS NULL OR ({_TXID.format(c=p + '.claimed_txid')} "
            f"AND {_POOL.format(c=p + '.claimed_output_pool')} AND {_INDEX.format(c=p + '.claimed_output_index')}))")


TRIGGERS = (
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
    f"CREATE TRIGGER tg_dv_identity_insert BEFORE INSERT ON donation_verifications WHEN NOT {_seen_ok('NEW')} "
    "BEGIN SELECT RAISE(ABORT, 'verification identity malformed'); END",
    f"CREATE TRIGGER tg_dv_identity_update BEFORE UPDATE ON donation_verifications WHEN NOT {_seen_ok('NEW')} "
    f"OR NOT {_claimed_ok('NEW')} "
    "BEGIN SELECT RAISE(ABORT, 'verification identity malformed'); END",
)


# -- upgrade preflight -----------------------------------------------------------------------------
# (category, explanation, SQL returning the affected intent ids). Every category refuses the upgrade.

_ATTEMPT_IDENTITY_BAD = (
    f"(txid IS NOT NULL AND NOT {_TXID.format(c='txid')}) "
    f"OR (output_pool IS NOT NULL AND NOT {_POOL.format(c='output_pool')}) "
    f"OR (output_index IS NOT NULL AND NOT {_INDEX.format(c='output_index')})"
)

PREFLIGHT_CHECKS = (
    ("confirmed_records", "records already confirmed (a claim would have to be invented for them)",
     "SELECT intent_id FROM donation_verifications WHERE state = 'confirmed'"),
    ("claimed_pointers", "records with claimed_* values (claims are never reconstructed)",
     "SELECT intent_id FROM donation_verifications WHERE claimed_txid IS NOT NULL OR claimed_output_pool IS NOT NULL "
     "OR claimed_output_index IS NOT NULL"),
    ("confirmation_methods", "records with a confirmation method",
     "SELECT intent_id FROM donation_verifications WHERE confirmation_method IS NOT NULL"),
    ("malformed_seen_identity", "records whose seen_* output has the wrong storage class or range",
     f"SELECT intent_id FROM donation_verifications WHERE NOT {_seen_ok('donation_verifications')}"),
    ("malformed_claimed_identity", "records whose claimed_* output has the wrong storage class or range",
     f"SELECT intent_id FROM donation_verifications WHERE NOT {_claimed_ok('donation_verifications')}"),
    ("malformed_attempt_identity", "attempts whose output has the wrong storage class or range",
     f"SELECT DISTINCT intent_id FROM verification_attempts WHERE {_ATTEMPT_IDENTITY_BAD}"),
    ("unsupported_operator_requests", "operator requests that accept, or whose result does not match the decision",
     "SELECT DISTINCT intent_id FROM verification_operator_requests WHERE accept <> 0 OR result_state <> 'expired'"),
    ("existing_claim_objects", "schema objects this revision would create already exist (listed by name)",
     "SELECT name FROM sqlite_master WHERE name IN ('verification_output_claims', 'verification_operator_acceptances', "
     "'ux_dv_claim_pointer') OR (type = 'trigger' AND (name LIKE 'tg_voc_%' OR name LIKE 'tg_voa_%' "
     "OR name LIKE 'tg_vor_%' OR name LIKE 'tg_va_claim_%' OR name LIKE 'tg_dv_claim_%' OR name LIKE 'tg_dv_identity_%'))"),
)


def upgrade_problems(query) -> dict[str, list[str]]:
    """{category: sorted intent ids} for every refusal reason found. `query(sql)` returns rows.
    Read-only; also run by `app.migrations.upgrade_preflight` on a read-only connection."""
    out = {}
    for category, _text, sql in PREFLIGHT_CHECKS:
        ids = sorted({str(r[0]) for r in query(sql)})
        if ids:
            out[category] = ids
    return out


REFUSAL_CODE = "upgrade_refused_reconciliation_required"


def refusal(problems: dict[str, list[str]]):
    """The typed error for `problems` (category and count only; intent ids are listed by
    `python -m app.db_admin upgrade`, never in the exception text)."""
    from app.migrations import OPERATIONS_DOC, SchemaError

    text = {c: t for c, t, _sql in PREFLIGHT_CHECKS}
    found = "; ".join(f"{text[c]}: {len(ids)}" for c, ids in sorted(problems.items()))
    return SchemaError(
        REFUSAL_CODE,
        f"Upgrade to {revision} refused: {found}. Claims are never reconstructed for existing "
        "confirmations, and malformed identity data is never repaired automatically. Nothing was changed.",
        f"Run `python -m app.db_admin upgrade` (without --confirm) to list the affected intents, investigate "
        f"them, and restore a verified backup taken before they were written ({OPERATIONS_DOC}).",
    )


def upgrade() -> None:
    bind = op.get_bind()
    problems = upgrade_problems(lambda sql: bind.exec_driver_sql(sql).fetchall())
    if problems:  # re-checked inside the migration transaction: a row written after the preflight
        raise refusal(problems)

    op.create_index("ux_dv_claim_pointer", "donation_verifications",
                    ["intent_id", "claimed_txid", "claimed_output_pool", "claimed_output_index"], unique=True)
    op.create_table(
        "verification_operator_acceptances",
        sa.Column("key_hash", sa.String(64),
                  sa.ForeignKey("verification_operator_requests.key_hash", deferrable=True, initially="DEFERRED"),
                  primary_key=True),
        sa.Column("intent_id", sa.String(36), sa.ForeignKey("donation_verifications.intent_id"), nullable=False),
        sa.Column("accepted_txid", sa.String(64), nullable=False),
        sa.Column("accepted_output_pool", sa.Integer(), nullable=False),
        sa.Column("accepted_output_index", sa.Integer(), nullable=False),
        sa.CheckConstraint(_TXID.format(c="key_hash"), name="ck_voa_key_hash"),
        sa.CheckConstraint(_TXID.format(c="accepted_txid"), name="ck_voa_txid"),
        sa.CheckConstraint(_POOL.format(c="accepted_output_pool"), name="ck_voa_pool"),
        sa.CheckConstraint(_INDEX.format(c="accepted_output_index"), name="ck_voa_index"),
    )
    op.create_table(
        "verification_output_claims",
        sa.Column("txid", sa.String(64), primary_key=True),
        sa.Column("output_pool", sa.Integer(), primary_key=True),
        sa.Column("output_index", sa.Integer(), primary_key=True),
        sa.Column("intent_id", sa.String(36), sa.ForeignKey("donation_verifications.intent_id"), nullable=False),
        sa.Column("claimed_by", sa.String(10), nullable=False),
        sa.Column("attempt_id", sa.String(36), sa.ForeignKey("verification_attempts.attempt_id"), nullable=True),
        sa.Column("operator_request", sa.String(64), sa.ForeignKey("verification_operator_requests.key_hash"),
                  nullable=True),
        sa.Column("claimed_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["intent_id", "txid", "output_pool", "output_index"],
            ["donation_verifications.intent_id", "donation_verifications.claimed_txid",
             "donation_verifications.claimed_output_pool", "donation_verifications.claimed_output_index"],
            name="fk_voc_pointer", deferrable=True, initially="DEFERRED"),
        sa.UniqueConstraint("intent_id", name="uq_voc_intent"),
        sa.CheckConstraint(_TXID.format(c="txid"), name="ck_voc_txid"),
        sa.CheckConstraint(_POOL.format(c="output_pool"), name="ck_voc_pool"),
        sa.CheckConstraint(_INDEX.format(c="output_index"), name="ck_voc_index"),
        sa.CheckConstraint("claimed_by IN ('verifier','operator')", name="ck_voc_by"),
        sa.CheckConstraint("(claimed_by = 'verifier') = (attempt_id IS NOT NULL)", name="ck_voc_attempt"),
        sa.CheckConstraint("(claimed_by = 'operator') = (operator_request IS NOT NULL)", name="ck_voc_request"),
    )
    for statement in TRIGGERS:
        op.execute(statement)


def _trigger_name(statement: str) -> str:
    return statement.split()[2]


def downgrade() -> None:
    bind = op.get_bind()
    occupied = [t for t in DOWNGRADE_TABLES if bind.exec_driver_sql(f"SELECT count(*) FROM {t}").scalar()]
    if occupied:
        raise RuntimeError(
            "0003_output_claims cannot be downgraded: "
            + ", ".join(occupied)
            + " hold permanent claims or operator acceptances that a downgrade would discard. "
            "Restore the pre-upgrade backup instead (docs/architecture/E2_OPERATIONS.md)."
        )
    for statement in reversed(TRIGGERS):
        op.execute(f"DROP TRIGGER {_trigger_name(statement)}")
    op.drop_table("verification_output_claims")
    op.drop_table("verification_operator_acceptances")
    op.drop_index("ux_dv_claim_pointer", table_name="donation_verifications")
