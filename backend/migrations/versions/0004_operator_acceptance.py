"""Operator identity, credentials, lifecycle evidence and acceptance audit (Phase E2.3.3, Gate 1).

Revision ID: 0004_operator_acceptance
Revises: 0003_output_claims

Schema only: this revision adds the tables, indexes and triggers of the approved E2.3.3 SQL design
(`docs/implementation/E2_3_3_FINAL_SQL_DESIGN_SPEC.md` §§2-14). No application behavior uses them yet
and production operator acceptance stays disabled; there is no production wiring in this revision.

Creates:
* verification_operator_identities        the single MVP operator identity (permanent; the bootstrap
                                          trigger admits exactly one active row)
* verification_operator_credentials       one row per credential generation; only the
                                          domain-separated SHA-256 digest is stored, never the raw
                                          bearer value (permanent; revocation terminal)
* verification_operator_identity_events   append-only `local_admin` lifecycle evidence
* verification_operator_acceptance_audit  operator/credential/source-attempt attribution for one
                                          acceptance; written after the acceptance, before its
                                          request (the FK to the request is checked at COMMIT)
* verification_events.operator_request_hash  the accepting request a resolution event cites

and the verification_events table is rebuilt in place (rename, recreate, copy, drop the held copy)
inside the migration transaction. Batch mode (`recreate="always"`) is deliberately NOT used: it
quotes the table name and reorders clauses, so the rebuilt table would differ byte for byte from
what `app/models.py` produces, and neither fresh-migration parity nor the planner's exact-snapshot
downgrade verification (`app.migrations.downgrade_database`) could hold. The manual rebuild keeps
the CREATE TABLE text identical to the models and to the frozen 0002 definition on downgrade.
`ix_ve_intent` is recreated exactly once; `ux_ve_operator_request_hash` is a partial unique index.

Fail-closed trigger inventory: migrations 0001-0003 create no trigger on `verification_events`
(spec §6). If a database nevertheless holds any trigger on that table, the upgrade refuses before
any DDL (`upgrade_problems`, re-checked inside the transaction) instead of dropping or claiming to
preserve it. The runner contract is the verified one from spec §6: foreign keys OFF before the
transaction, one `BEGIN IMMEDIATE`, `PRAGMA foreign_key_check` after the revision step, rollback on
any violation.

Downgrade refuses if any acceptance, accepting request, operator claim, linked event, identity,
credential or lifecycle evidence exists (spec §10, all checks before any DDL; a missing table or a
failed query also refuses). An empty 0004 downgrades to the exact 0003 schema.

FROZEN once committed: change the schema with a new revision. The DDL must equal what
`app/models.py` produces; tests compare the two byte for byte. The trigger texts are duplicated
here on purpose: a committed migration never imports app code that may change later.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_operator_acceptance"
down_revision = "0003_output_claims"
branch_labels = None
depends_on = None

# Tables this revision's downgrade drops (see app.migrations.downgrade_database).
DOWNGRADE_TABLES = (
    "verification_operator_acceptance_audit",
    "verification_operator_identity_events",
    "verification_operator_credentials",
    "verification_operator_identities",
)

# Strict UTC text (`YYYY-MM-DDTHH:MM:SSZ`): storage class, shape, calendar and round-trip checks.
# Duplicated from app/models.py (see the module docstring: migrations never import app code).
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

# Source-attempt eligibility (spec §7). The identical `va.*` block is used by the acceptance-audit
# insert trigger and by the verification-event insert trigger; neither adds a branch the other lacks.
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

TRIGGERS = (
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
    # Aliases predecessor/successor (not the spec's old/new): SQLite resolves `new.`/`old.` to the
    # trigger pseudo-tables, shadowing FROM aliases of the same name, so the spec text as written
    # can never match (its JOIN would compare the event's own credential_id to related_credential_id).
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


def _trigger_name(statement: str) -> str:
    return statement.split()[2]


# -- upgrade preflight -----------------------------------------------------------------------------
# (category, explanation, SQL returning the affected names). Every category refuses the upgrade.

_NEW_OBJECTS = (
    *DOWNGRADE_TABLES,
    "ux_vo_credential_digest",
    "ux_vo_one_active_credential",
    "ux_vo_replacement_pair",
    "ux_vo_identity_event_revision",
    "ux_vo_credential_revocation_revision",
    "ux_vo_rotation_new_credential",
    "ux_ve_operator_request_hash",
    *(_trigger_name(s) for s in TRIGGERS),
)

PREFLIGHT_CHECKS = (
    ("unexpected_verification_events_triggers",
     "unknown triggers on verification_events (migrations 0001-0003 create none; this revision "
     "refuses rather than drop or claim to preserve one)",
     "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'verification_events'"),
    ("existing_operator_acceptance_objects",
     "schema objects this revision would create already exist (listed by name)",
     "SELECT name FROM sqlite_master WHERE name IN ("
     + ", ".join(f"'{name}'" for name in _NEW_OBJECTS) + ")"),
)


def upgrade_problems(query) -> dict[str, list[str]]:
    """{category: sorted object names} for every refusal reason found. `query(sql)` returns rows.
    Read-only; also run by `app.migrations.upgrade_preflight` on a read-only connection."""
    out = {}
    for category, _text, sql in PREFLIGHT_CHECKS:
        ids = sorted({str(r[0]) for r in query(sql)})
        if ids:
            out[category] = ids
    return out


REFUSAL_CODE = "upgrade_refused_reconciliation_required"


def refusal(problems: dict[str, list[str]]):
    """The typed error for `problems` (category and count only; object names are listed by
    `python -m app.db_admin upgrade`, never in the exception text)."""
    from app.migrations import OPERATIONS_DOC, SchemaError

    text = {c: t for c, t, _sql in PREFLIGHT_CHECKS}
    found = "; ".join(f"{text[c]}: {len(ids)}" for c, ids in sorted(problems.items()))
    return SchemaError(
        REFUSAL_CODE,
        f"Upgrade to {revision} refused: {found}. Unknown triggers are never dropped or silently "
        "preserved, and objects this revision creates are never overwritten. Nothing was changed.",
        f"Run `python -m app.db_admin upgrade` (without --confirm) to list the affected objects, "
        f"investigate them, and restore a verified backup taken before they were written ({OPERATIONS_DOC}).",
    )


# -- verification_events rebuild (see the module docstring for why this is not batch mode) ----------

_EVENT_COLUMNS = "id, intent_id, at, actor, action, from_state, to_state, reason"
_HOLD = "verification_events_0004_hold"


def _create_verification_events(with_operator_request_hash: bool) -> None:
    columns = [
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("intent_id", sa.String(36), sa.ForeignKey("donation_verifications.intent_id"), nullable=False),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("actor", sa.String(10), nullable=False),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("from_state", sa.String(20), nullable=False),
        sa.Column("to_state", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(64), nullable=True),
    ]
    if with_operator_request_hash:
        columns.append(sa.Column(
            "operator_request_hash", sa.String(64),
            sa.ForeignKey("verification_operator_requests.key_hash", name="fk_ve_operator_request_hash"),
            nullable=True))
    op.create_table(
        "verification_events",
        *columns,
        sa.CheckConstraint("actor IN ('verifier','clock','operator')", name="ck_ve_actor"),
        sa.CheckConstraint("action IN ('verification.transition','verification.review_resolved')",
                           name="ck_ve_action"),
    )


def _rebuild_verification_events(with_operator_request_hash: bool) -> None:
    bind = op.get_bind()
    bind.exec_driver_sql(f"ALTER TABLE verification_events RENAME TO {_HOLD}")
    bind.exec_driver_sql("DROP INDEX IF EXISTS ix_ve_intent")
    bind.exec_driver_sql("DROP INDEX IF EXISTS ux_ve_operator_request_hash")
    _create_verification_events(with_operator_request_hash)
    op.create_index("ix_ve_intent", "verification_events", ["intent_id", "id"])
    if with_operator_request_hash:
        op.create_index("ux_ve_operator_request_hash", "verification_events", ["operator_request_hash"],
                        unique=True, sqlite_where=sa.text("operator_request_hash IS NOT NULL"))
        bind.exec_driver_sql(
            f"INSERT INTO verification_events ({_EVENT_COLUMNS}, operator_request_hash) "
            f"SELECT {_EVENT_COLUMNS}, NULL FROM {_HOLD}")
    else:
        bind.exec_driver_sql(
            f"INSERT INTO verification_events ({_EVENT_COLUMNS}) SELECT {_EVENT_COLUMNS} FROM {_HOLD}")
    bind.exec_driver_sql(f"DROP TABLE {_HOLD}")


def upgrade() -> None:
    bind = op.get_bind()
    problems = upgrade_problems(lambda sql: bind.exec_driver_sql(sql).fetchall())
    if problems:  # re-checked inside the migration transaction: an object written after the preflight
        raise refusal(problems)  # still aborts the upgrade; nothing has been changed yet

    op.create_table(
        "verification_operator_identities",
        sa.Column("operator_id", sa.String(36), primary_key=True),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("acceptance_capability", sa.Integer(), nullable=False),
        sa.Column("lifecycle_revision", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.CheckConstraint("typeof(operator_id) = 'text' AND length(operator_id) = 36", name="ck_voi_id"),
        sa.CheckConstraint("status IN ('active', 'disabled', 'revoked')", name="ck_voi_status"),
        sa.CheckConstraint("acceptance_capability IN (0, 1)", name="ck_voi_capability"),
        sa.CheckConstraint("typeof(lifecycle_revision) = 'integer' AND lifecycle_revision >= 0",
                           name="ck_voi_revision"),
        sa.CheckConstraint("(status = 'active' AND acceptance_capability = 1) "
                           "OR (status IN ('disabled', 'revoked') AND acceptance_capability = 0)",
                           name="ck_voi_shape"),
    )
    op.create_table(
        "verification_operator_credentials",
        sa.Column("credential_id", sa.String(36), primary_key=True),
        sa.Column("operator_id", sa.String(36),
                  sa.ForeignKey("verification_operator_identities.operator_id"), nullable=False),
        sa.Column("credential_digest", sa.String(64), nullable=False),
        sa.Column("created_at", sa.String(20), nullable=False),
        sa.Column("revoked_at", sa.String(20), nullable=True),
        sa.Column("replaces_credential_id", sa.String(36),
                  sa.ForeignKey("verification_operator_credentials.credential_id"), nullable=True),
        sa.Column("lifecycle_revision", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.CheckConstraint("typeof(credential_id) = 'text' AND length(credential_id) = 36",
                           name="ck_vo_cred_id"),
        sa.CheckConstraint("typeof(credential_digest) = 'text' AND length(credential_digest) = 64 "
                           "AND credential_digest NOT GLOB '*[^0-9a-f]*'", name="ck_vo_cred_digest"),
        sa.CheckConstraint("typeof(lifecycle_revision) = 'integer' AND lifecycle_revision >= 0",
                           name="ck_vo_cred_revision"),
        sa.CheckConstraint(_UTC20.format(c="created_at"), name="ck_vo_cred_created"),
        sa.CheckConstraint(f"revoked_at IS NULL OR {_UTC20.format(c='revoked_at')}", name="ck_vo_cred_revoked"),
    )
    op.create_index("ux_vo_credential_digest", "verification_operator_credentials", ["credential_digest"],
                    unique=True)
    op.create_index("ux_vo_one_active_credential", "verification_operator_credentials", ["operator_id"],
                    unique=True, sqlite_where=sa.text("revoked_at IS NULL"))
    op.create_index("ux_vo_replacement_pair", "verification_operator_credentials",
                    ["replaces_credential_id"], unique=True,
                    sqlite_where=sa.text("replaces_credential_id IS NOT NULL"))
    op.create_table(
        "verification_operator_identity_events",
        sa.Column("event_id", sa.String(36), primary_key=True),
        sa.Column("operator_id", sa.String(36),
                  sa.ForeignKey("verification_operator_identities.operator_id"), nullable=False),
        sa.Column("credential_id", sa.String(36),
                  sa.ForeignKey("verification_operator_credentials.credential_id"), nullable=True),
        sa.Column("related_credential_id", sa.String(36),
                  sa.ForeignKey("verification_operator_credentials.credential_id"), nullable=True),
        sa.Column("identity_lifecycle_revision", sa.Integer(), nullable=True),
        sa.Column("credential_lifecycle_revision", sa.Integer(), nullable=True),
        sa.Column("actor", sa.String(20), nullable=False),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("at", sa.String(20), nullable=False),
        sa.CheckConstraint("actor IN ('local_admin')", name="ck_voe_actor"),
        sa.CheckConstraint("action IN ('first_operator_bootstrapped', 'identity_disabled', 'identity_enabled', "
                           "'identity_revoked', 'credential_revoked', 'credential_rotated')",
                           name="ck_voe_action"),
        sa.CheckConstraint(_UTC20.format(c="at"), name="ck_voe_at"),
        sa.CheckConstraint("identity_lifecycle_revision IS NULL OR "
                           "(typeof(identity_lifecycle_revision) = 'integer' AND identity_lifecycle_revision >= 0)",
                           name="ck_voe_id_revision"),
        sa.CheckConstraint("credential_lifecycle_revision IS NULL OR "
                           "(typeof(credential_lifecycle_revision) = 'integer' AND "
                           "credential_lifecycle_revision >= 0)", name="ck_voe_cred_revision"),
        sa.CheckConstraint("(action = 'first_operator_bootstrapped' AND credential_id IS NULL "
                           "AND related_credential_id IS NULL AND identity_lifecycle_revision IS 0 "
                           "AND credential_lifecycle_revision IS NULL) "
                           "OR (action IN ('identity_disabled', 'identity_enabled', 'identity_revoked') "
                           "AND credential_id IS NULL AND related_credential_id IS NULL "
                           "AND identity_lifecycle_revision IS NOT NULL "
                           "AND credential_lifecycle_revision IS NULL) "
                           "OR (action = 'credential_revoked' AND credential_id IS NOT NULL "
                           "AND related_credential_id IS NULL AND identity_lifecycle_revision IS NULL "
                           "AND credential_lifecycle_revision IS NOT NULL) "
                           "OR (action = 'credential_rotated' AND credential_id IS NOT NULL "
                           "AND related_credential_id IS NOT NULL AND identity_lifecycle_revision IS NULL "
                           "AND credential_lifecycle_revision IS NULL)", name="ck_voe_shape"),
    )
    op.create_index("ux_vo_identity_event_revision", "verification_operator_identity_events",
                    ["operator_id", "identity_lifecycle_revision"], unique=True,
                    sqlite_where=sa.text("identity_lifecycle_revision IS NOT NULL"))
    op.create_index("ux_vo_credential_revocation_revision", "verification_operator_identity_events",
                    ["credential_id", "credential_lifecycle_revision"], unique=True,
                    sqlite_where=sa.text("action = 'credential_revoked'"))
    op.create_index("ux_vo_rotation_new_credential", "verification_operator_identity_events",
                    ["related_credential_id"], unique=True,
                    sqlite_where=sa.text("action = 'credential_rotated'"))
    op.create_table(
        "verification_operator_acceptance_audit",
        sa.Column("key_hash", sa.String(64),
                  sa.ForeignKey("verification_operator_acceptances.key_hash",
                                onupdate="RESTRICT", ondelete="RESTRICT"),
                  sa.ForeignKey("verification_operator_requests.key_hash",
                                deferrable=True, initially="DEFERRED"),
                  primary_key=True),
        sa.Column("operator_id", sa.String(36),
                  sa.ForeignKey("verification_operator_identities.operator_id"), nullable=False),
        sa.Column("credential_id", sa.String(36),
                  sa.ForeignKey("verification_operator_credentials.credential_id"), nullable=False),
        sa.Column("source_attempt_id", sa.String(36),
                  sa.ForeignKey("verification_attempts.attempt_id"), nullable=False),
    )
    _rebuild_verification_events(with_operator_request_hash=True)
    for statement in TRIGGERS:
        op.execute(statement)


# -- downgrade (spec §10: every check runs before any destructive DDL) ------------------------------

DOWNGRADE_CHECKS = (
    ("verification_operator_acceptance_audit",
     "SELECT 1 FROM verification_operator_acceptance_audit LIMIT 1"),
    ("verification_operator_acceptances",
     "SELECT 1 FROM verification_operator_acceptances LIMIT 1"),
    ("verification_operator_requests (accept = 1)",
     "SELECT 1 FROM verification_operator_requests WHERE accept = 1 LIMIT 1"),
    ("verification_output_claims (claimed_by = 'operator')",
     "SELECT 1 FROM verification_output_claims WHERE claimed_by = 'operator' LIMIT 1"),
    ("verification_events (operator_request_hash IS NOT NULL)",
     "SELECT 1 FROM verification_events WHERE operator_request_hash IS NOT NULL LIMIT 1"),
    ("verification_operator_identities",
     "SELECT 1 FROM verification_operator_identities LIMIT 1"),
    ("verification_operator_credentials",
     "SELECT 1 FROM verification_operator_credentials LIMIT 1"),
    ("verification_operator_identity_events",
     "SELECT 1 FROM verification_operator_identity_events LIMIT 1"),
)


def downgrade() -> None:
    bind = op.get_bind()
    occupied = []
    for label, sql in DOWNGRADE_CHECKS:
        try:
            if bind.exec_driver_sql(sql).fetchall():
                occupied.append(label)
        except Exception:  # a missing table or a failed query is a refusal, never a pass
            occupied.append(label)
    if occupied:
        raise RuntimeError(
            "0004_operator_acceptance cannot be downgraded: "
            + ", ".join(occupied)
            + " hold permanent operator-acceptance history that a downgrade would discard. "
            "Restore the pre-upgrade backup instead (docs/architecture/E2_OPERATIONS.md)."
        )
    for statement in reversed(TRIGGERS):
        op.execute(f"DROP TRIGGER {_trigger_name(statement)}")
    _rebuild_verification_events(with_operator_request_hash=False)
    op.drop_table("verification_operator_acceptance_audit")
    op.drop_table("verification_operator_identity_events")
    op.drop_table("verification_operator_credentials")
    op.drop_table("verification_operator_identities")
