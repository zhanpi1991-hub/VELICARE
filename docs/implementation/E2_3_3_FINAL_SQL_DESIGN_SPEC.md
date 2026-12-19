# E2.3.3 Final SQL Design Specification

**Status:** Proposed design only. No migration or application behavior is authorized.

This document supplies literal proposed SQL for migration 0004 review. It does not alter
migration 0003. Where a proposed 0004 invariant cannot be enforced by SQLite, the limitation is
stated explicitly.

## 1. Design invariants

The proposed SQL preserves:

- one active authorized identity for the MVP;
- one active unrevoked credential per identity;
- permanent identity, credential, lifecycle, acceptance, request, claim, and event rows;
- a global unique credential digest;
- no raw bearer credential or idempotency key;
- authentication before replay;
- migration 0003 transaction ordering and frozen triggers;
- production acceptance disabled until separate activation approval.

## 2. Proposed 0004 tables

### 2.1 `verification_operator_identities`

```sql
CREATE TABLE verification_operator_identities (
  operator_id TEXT NOT NULL PRIMARY KEY,
  status TEXT NOT NULL,
  acceptance_capability INTEGER NOT NULL,
  lifecycle_revision INTEGER NOT NULL DEFAULT 0,
  CHECK (
    typeof(operator_id) = 'text'
    AND length(operator_id) = 36
  ),
  CHECK (status IN ('active', 'disabled', 'revoked')),
  CHECK (acceptance_capability IN (0, 1)),
  CHECK (typeof(lifecycle_revision) = 'integer'
         AND lifecycle_revision >= 0),
  CHECK (
    (status = 'active' AND acceptance_capability = 1)
    OR
    (status IN ('disabled', 'revoked') AND acceptance_capability = 0)
  )
);
```

SQLite has no cross-table singleton constraint. The bootstrap trigger and application transaction
must prohibit a second identity row. A privileged direct-SQL writer can still bypass application
prohibition unless the trigger itself sees and rejects any existing identity row.

### 2.2 `verification_operator_credentials`

```sql
CREATE TABLE verification_operator_credentials (
  credential_id TEXT NOT NULL PRIMARY KEY,
  operator_id TEXT NOT NULL,
  credential_digest TEXT NOT NULL,
  created_at TEXT NOT NULL,
  revoked_at TEXT,
  replaces_credential_id TEXT,
  lifecycle_revision INTEGER NOT NULL DEFAULT 0,
  FOREIGN KEY(operator_id)
    REFERENCES verification_operator_identities(operator_id),
  FOREIGN KEY(replaces_credential_id)
    REFERENCES verification_operator_credentials(credential_id),
  CHECK (
    typeof(credential_id) = 'text'
    AND length(credential_id) = 36
  ),
  CHECK (
    typeof(credential_digest) = 'text'
    AND length(credential_digest) = 64
    AND credential_digest NOT GLOB '*[^0-9a-f]*'
  ),
  CHECK (
    typeof(lifecycle_revision) = 'integer'
    AND lifecycle_revision >= 0
  ),
  CHECK (
    typeof(created_at) = 'text'
    AND length(created_at) = 20
    AND substr(created_at, 5, 1) = '-'
    AND substr(created_at, 8, 1) = '-'
    AND substr(created_at, 11, 1) = 'T'
    AND substr(created_at, 14, 1) = ':'
    AND substr(created_at, 17, 1) = ':'
    AND substr(created_at, 20, 1) = 'Z'
    AND substr(created_at, 1, 4) GLOB '[0-9][0-9][0-9][0-9]'
    AND substr(created_at, 6, 2) GLOB '[0-9][0-9]'
    AND substr(created_at, 9, 2) GLOB '[0-9][0-9]'
    AND substr(created_at, 12, 2) GLOB '[0-9][0-9]'
    AND substr(created_at, 15, 2) GLOB '[0-9][0-9]'
    AND substr(created_at, 18, 2) GLOB '[0-9][0-9]'
    AND CAST(substr(created_at, 1, 4) AS INTEGER) BETWEEN 1 AND 9999
    AND CAST(substr(created_at, 12, 2) AS INTEGER) BETWEEN 0 AND 23
    AND CAST(substr(created_at, 15, 2) AS INTEGER) BETWEEN 0 AND 59
    AND CAST(substr(created_at, 18, 2) AS INTEGER) BETWEEN 0 AND 59
    AND
    CASE CAST(substr(created_at, 6, 2) AS INTEGER)
      WHEN 1 THEN CAST(substr(created_at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
      WHEN 2 THEN
        CAST(substr(created_at, 9, 2) AS INTEGER) BETWEEN 1 AND 28
        OR (
          CAST(substr(created_at, 9, 2) AS INTEGER) = 29
          AND (
            (
              CAST(substr(created_at, 1, 4) AS INTEGER) % 4 = 0
              AND CAST(substr(created_at, 1, 4) AS INTEGER) % 100 != 0
            )
            OR CAST(substr(created_at, 1, 4) AS INTEGER) % 400 = 0
          )
        )
      WHEN 3 THEN CAST(substr(created_at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
      WHEN 4 THEN CAST(substr(created_at, 9, 2) AS INTEGER) BETWEEN 1 AND 30
      WHEN 5 THEN CAST(substr(created_at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
      WHEN 6 THEN CAST(substr(created_at, 9, 2) AS INTEGER) BETWEEN 1 AND 30
      WHEN 7 THEN CAST(substr(created_at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
      WHEN 8 THEN CAST(substr(created_at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
      WHEN 9 THEN CAST(substr(created_at, 9, 2) AS INTEGER) BETWEEN 1 AND 30
      WHEN 10 THEN CAST(substr(created_at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
      WHEN 11 THEN CAST(substr(created_at, 9, 2) AS INTEGER) BETWEEN 1 AND 30
      WHEN 12 THEN CAST(substr(created_at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
      ELSE 0
    END
    AND strftime('%Y-%m-%dT%H:%M:%SZ', created_at) IS NOT NULL
    AND strftime('%Y-%m-%dT%H:%M:%SZ', created_at) = created_at
  ),
  CHECK (
    revoked_at IS NULL
    OR (
      typeof(revoked_at) = 'text'
      AND length(revoked_at) = 20
      AND substr(revoked_at, 5, 1) = '-'
      AND substr(revoked_at, 8, 1) = '-'
      AND substr(revoked_at, 11, 1) = 'T'
      AND substr(revoked_at, 14, 1) = ':'
      AND substr(revoked_at, 17, 1) = ':'
      AND substr(revoked_at, 20, 1) = 'Z'
      AND substr(revoked_at, 1, 4) GLOB '[0-9][0-9][0-9][0-9]'
      AND substr(revoked_at, 6, 2) GLOB '[0-9][0-9]'
      AND substr(revoked_at, 9, 2) GLOB '[0-9][0-9]'
      AND substr(revoked_at, 12, 2) GLOB '[0-9][0-9]'
      AND substr(revoked_at, 15, 2) GLOB '[0-9][0-9]'
      AND substr(revoked_at, 18, 2) GLOB '[0-9][0-9]'
      AND CAST(substr(revoked_at, 1, 4) AS INTEGER) BETWEEN 1 AND 9999
      AND CAST(substr(revoked_at, 12, 2) AS INTEGER) BETWEEN 0 AND 23
      AND CAST(substr(revoked_at, 15, 2) AS INTEGER) BETWEEN 0 AND 59
      AND CAST(substr(revoked_at, 18, 2) AS INTEGER) BETWEEN 0 AND 59
      AND
      CASE CAST(substr(revoked_at, 6, 2) AS INTEGER)
        WHEN 1 THEN CAST(substr(revoked_at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
        WHEN 2 THEN
          CAST(substr(revoked_at, 9, 2) AS INTEGER) BETWEEN 1 AND 28
          OR (
            CAST(substr(revoked_at, 9, 2) AS INTEGER) = 29
            AND (
              (
                CAST(substr(revoked_at, 1, 4) AS INTEGER) % 4 = 0
                AND CAST(substr(revoked_at, 1, 4) AS INTEGER) % 100 != 0
              )
              OR CAST(substr(revoked_at, 1, 4) AS INTEGER) % 400 = 0
            )
          )
        WHEN 3 THEN CAST(substr(revoked_at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
        WHEN 4 THEN CAST(substr(revoked_at, 9, 2) AS INTEGER) BETWEEN 1 AND 30
        WHEN 5 THEN CAST(substr(revoked_at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
        WHEN 6 THEN CAST(substr(revoked_at, 9, 2) AS INTEGER) BETWEEN 1 AND 30
        WHEN 7 THEN CAST(substr(revoked_at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
        WHEN 8 THEN CAST(substr(revoked_at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
        WHEN 9 THEN CAST(substr(revoked_at, 9, 2) AS INTEGER) BETWEEN 1 AND 30
        WHEN 10 THEN CAST(substr(revoked_at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
        WHEN 11 THEN CAST(substr(revoked_at, 9, 2) AS INTEGER) BETWEEN 1 AND 30
        WHEN 12 THEN CAST(substr(revoked_at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
        ELSE 0
      END
      AND strftime('%Y-%m-%dT%H:%M:%SZ', revoked_at) IS NOT NULL
      AND strftime('%Y-%m-%dT%H:%M:%SZ', revoked_at) = revoked_at
    )
  )
);

CREATE UNIQUE INDEX ux_vo_credential_digest
ON verification_operator_credentials(credential_digest);

CREATE UNIQUE INDEX ux_vo_one_active_credential
ON verification_operator_credentials(operator_id)
WHERE revoked_at IS NULL;

CREATE UNIQUE INDEX ux_vo_replacement_pair
ON verification_operator_credentials(replaces_credential_id)
WHERE replaces_credential_id IS NOT NULL;
```

The global digest unique index includes revoked credentials.

### 2.3 `verification_operator_identity_events`

```sql
CREATE TABLE verification_operator_identity_events (
  event_id TEXT NOT NULL PRIMARY KEY,
  operator_id TEXT NOT NULL,
  credential_id TEXT,
  related_credential_id TEXT,
  identity_lifecycle_revision INTEGER,
  credential_lifecycle_revision INTEGER,
  actor TEXT NOT NULL CHECK(actor IN ('local_admin')),
  action TEXT NOT NULL CHECK(action IN (
    'first_operator_bootstrapped',
    'identity_disabled',
    'identity_enabled',
    'identity_revoked',
    'credential_revoked',
    'credential_rotated'
  )),
  at TEXT NOT NULL,
  FOREIGN KEY(operator_id)
    REFERENCES verification_operator_identities(operator_id),
  FOREIGN KEY(credential_id)
    REFERENCES verification_operator_credentials(credential_id),
  FOREIGN KEY(related_credential_id)
    REFERENCES verification_operator_credentials(credential_id),
  CHECK (
    typeof(at) = 'text'
    AND length(at) = 20
    AND substr(at, 5, 1) = '-'
    AND substr(at, 8, 1) = '-'
    AND substr(at, 11, 1) = 'T'
    AND substr(at, 14, 1) = ':'
    AND substr(at, 17, 1) = ':'
    AND substr(at, 20, 1) = 'Z'
    AND substr(at, 1, 4) GLOB '[0-9][0-9][0-9][0-9]'
    AND substr(at, 6, 2) GLOB '[0-9][0-9]'
    AND substr(at, 9, 2) GLOB '[0-9][0-9]'
    AND substr(at, 12, 2) GLOB '[0-9][0-9]'
    AND substr(at, 15, 2) GLOB '[0-9][0-9]'
    AND substr(at, 18, 2) GLOB '[0-9][0-9]'
    AND CAST(substr(at, 1, 4) AS INTEGER) BETWEEN 1 AND 9999
    AND CAST(substr(at, 12, 2) AS INTEGER) BETWEEN 0 AND 23
    AND CAST(substr(at, 15, 2) AS INTEGER) BETWEEN 0 AND 59
    AND CAST(substr(at, 18, 2) AS INTEGER) BETWEEN 0 AND 59
    AND
    CASE CAST(substr(at, 6, 2) AS INTEGER)
      WHEN 1 THEN CAST(substr(at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
      WHEN 2 THEN
        CAST(substr(at, 9, 2) AS INTEGER) BETWEEN 1 AND 28
        OR (
          CAST(substr(at, 9, 2) AS INTEGER) = 29
          AND (
            (
              CAST(substr(at, 1, 4) AS INTEGER) % 4 = 0
              AND CAST(substr(at, 1, 4) AS INTEGER) % 100 != 0
            )
            OR CAST(substr(at, 1, 4) AS INTEGER) % 400 = 0
          )
        )
      WHEN 3 THEN CAST(substr(at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
      WHEN 4 THEN CAST(substr(at, 9, 2) AS INTEGER) BETWEEN 1 AND 30
      WHEN 5 THEN CAST(substr(at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
      WHEN 6 THEN CAST(substr(at, 9, 2) AS INTEGER) BETWEEN 1 AND 30
      WHEN 7 THEN CAST(substr(at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
      WHEN 8 THEN CAST(substr(at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
      WHEN 9 THEN CAST(substr(at, 9, 2) AS INTEGER) BETWEEN 1 AND 30
      WHEN 10 THEN CAST(substr(at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
      WHEN 11 THEN CAST(substr(at, 9, 2) AS INTEGER) BETWEEN 1 AND 30
      WHEN 12 THEN CAST(substr(at, 9, 2) AS INTEGER) BETWEEN 1 AND 31
      ELSE 0
    END
    AND strftime('%Y-%m-%dT%H:%M:%SZ', at) IS NOT NULL
    AND strftime('%Y-%m-%dT%H:%M:%SZ', at) = at
  ),
  CHECK (
    identity_lifecycle_revision IS NULL
    OR (
      typeof(identity_lifecycle_revision) = 'integer'
      AND identity_lifecycle_revision >= 0
    )
  ),
  CHECK (
    credential_lifecycle_revision IS NULL
    OR (
      typeof(credential_lifecycle_revision) = 'integer'
      AND credential_lifecycle_revision >= 0
    )
  ),
  CHECK (
    (
      action = 'first_operator_bootstrapped'
      AND credential_id IS NULL
      AND related_credential_id IS NULL
      AND identity_lifecycle_revision IS 0
      AND credential_lifecycle_revision IS NULL
    )
    OR
    (
      action IN ('identity_disabled', 'identity_enabled', 'identity_revoked')
      AND credential_id IS NULL
      AND related_credential_id IS NULL
      AND identity_lifecycle_revision IS NOT NULL
      AND credential_lifecycle_revision IS NULL
    )
    OR
    (
      action = 'credential_revoked'
      AND credential_id IS NOT NULL
      AND related_credential_id IS NULL
      AND identity_lifecycle_revision IS NULL
      AND credential_lifecycle_revision IS NOT NULL
    )
    OR
    (
      action = 'credential_rotated'
      AND credential_id IS NOT NULL
      AND related_credential_id IS NOT NULL
      AND identity_lifecycle_revision IS NULL
      AND credential_lifecycle_revision IS NULL
    )
  )
);

CREATE UNIQUE INDEX ux_vo_identity_event_revision
ON verification_operator_identity_events(operator_id, identity_lifecycle_revision)
WHERE identity_lifecycle_revision IS NOT NULL;

CREATE UNIQUE INDEX ux_vo_credential_revocation_revision
ON verification_operator_identity_events(credential_id, credential_lifecycle_revision)
WHERE action = 'credential_revoked';

CREATE UNIQUE INDEX ux_vo_rotation_new_credential
ON verification_operator_identity_events(related_credential_id)
WHERE action = 'credential_rotated';
```

## 3. Lifecycle event immutability

```sql
CREATE TRIGGER tg_vo_lifecycle_event_update
BEFORE UPDATE ON verification_operator_identity_events
BEGIN
  SELECT RAISE(ABORT, 'lifecycle evidence immutable');
END;

CREATE TRIGGER tg_vo_lifecycle_event_delete
BEFORE DELETE ON verification_operator_identity_events
BEGIN
  SELECT RAISE(ABORT, 'lifecycle evidence immutable');
END;
```

Automatic state/event pairing is guaranteed only for state changes that execute the trigger.
SQLite cannot prove that a direct SQL actor was an authorized human.

## 4. Acceptance audit table

```sql
CREATE TABLE verification_operator_acceptance_audit (
  key_hash TEXT NOT NULL PRIMARY KEY,
  operator_id TEXT NOT NULL,
  credential_id TEXT NOT NULL,
  source_attempt_id TEXT NOT NULL,
  FOREIGN KEY(key_hash)
    REFERENCES verification_operator_acceptances(key_hash)
    ON UPDATE RESTRICT
    ON DELETE RESTRICT,
  FOREIGN KEY(key_hash)
    REFERENCES verification_operator_requests(key_hash)
    DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY(operator_id)
    REFERENCES verification_operator_identities(operator_id),
  FOREIGN KEY(credential_id)
    REFERENCES verification_operator_credentials(credential_id),
  FOREIGN KEY(source_attempt_id)
    REFERENCES verification_attempts(attempt_id)
);
```

The audit table intentionally has no `intent_id`, `expected_version`, `result_version`,
`txid`, `output_pool`, or `output_index`. Those relationships are obtained through the request,
acceptance, verification record, and source attempt.

```sql
CREATE TRIGGER tg_vo_acceptance_audit_insert
BEFORE INSERT ON verification_operator_acceptance_audit
WHEN NOT EXISTS (
  SELECT 1
  FROM verification_operator_acceptances x
  JOIN donation_verifications d
    ON d.intent_id = x.intent_id
  JOIN verification_attempts va
    ON va.attempt_id = NEW.source_attempt_id
  JOIN verification_operator_credentials c
    ON c.credential_id = NEW.credential_id
  JOIN verification_operator_identities i
    ON i.operator_id = NEW.operator_id
  WHERE x.key_hash = NEW.key_hash
    AND d.intent_id = x.intent_id
    AND d.state = 'review'
    AND d.last_result_attempt_id = NEW.source_attempt_id
    AND d.seen_txid IS x.accepted_txid
    AND d.seen_output_pool IS x.accepted_output_pool
    AND d.seen_output_index IS x.accepted_output_index
    AND va.intent_id = d.intent_id
    AND va.finished_at IS NOT NULL
    AND va.txid IS d.seen_txid
    AND va.output_pool IS d.seen_output_pool
    AND va.output_index IS d.seen_output_index
    AND c.operator_id = i.operator_id
    AND c.revoked_at IS NULL
    AND i.status = 'active'
    AND i.acceptance_capability = 1
    AND (
      d.review_reason IS NULL
      OR d.review_reason NOT IN (
        'payment_identity_changed',
        'confirmed_payment_moved',
        'multiple_outputs_carry_reference'
      )
    )
    AND
    (
      (
        va.status = 'confirmed'
        AND va.outcome IN ('applied', 'no_change')
        AND va.output_pool = 4
        AND va.txid IS NOT NULL
        AND va.output_index IS NOT NULL
        AND va.mined_height IS NOT NULL
        AND va.confirmations IS NOT NULL
        AND va.confirmations >= 1
        AND va.reason = 'ok'
        AND va.retry = 'none'
        AND
        (
          (
            va.outcome = 'no_change'
            AND va.transition_from IS NULL
            AND va.transition_to IS NULL
          )
          OR
          (
            va.outcome = 'applied'
            AND va.transition_from = 'confirmed'
            AND va.transition_to = 'review'
          )
        )
      )
      OR
      (
        va.status = 'pending'
        AND va.outcome = 'no_change'
        AND va.output_pool = 4
        AND va.txid IS NOT NULL
        AND va.output_index IS NOT NULL
        AND va.transition_from IS NULL
        AND va.transition_to IS NULL
        AND va.retry = 'later'
        AND
        (
          (
            va.reason = 'unmined'
            AND va.mined_height IS NULL
            AND va.confirmations IS NULL
          )
          OR
          (
            va.reason IN ('scan_incomplete', 'insufficient_confirmations')
            AND va.mined_height IS NOT NULL
            AND va.confirmations IS NOT NULL
          )
        )
      )
      OR
      (
        va.status = 'pending'
        AND va.outcome = 'applied'
        AND va.output_pool = 4
        AND va.txid IS NOT NULL
        AND va.output_index IS NOT NULL
        AND va.retry = 'later'
        AND
        va.transition_from IN (
          'awaiting_payment',
          'pending',
          'expired',
          'confirmed'
        )
        AND va.transition_to = 'review'
        AND
        (
          (
            va.reason = 'unmined'
            AND va.mined_height IS NULL
            AND va.confirmations IS NULL
          )
          OR
          (
            va.reason IN ('scan_incomplete', 'insufficient_confirmations')
            AND va.mined_height IS NOT NULL
            AND va.confirmations IS NOT NULL
          )
        )
      )
      OR
      (
        va.status = 'rejected'
        AND va.output_pool = 4
        AND va.txid IS NOT NULL
        AND va.output_index IS NOT NULL
        AND va.confirmations IS NULL
        AND va.reason IN (
          'wrong_pool',
          'wrong_receiving_account',
          'not_an_external_receipt',
          'underpaid',
          'overpaid_needs_review',
          'intent_expired_payment_needs_review',
          'mined_before_intent_created'
        )
        AND va.retry = 'operator'
        AND
        (
          (
            va.outcome = 'no_change'
            AND va.transition_from IS NULL
            AND va.transition_to IS NULL
          )
          OR
          (
            va.outcome = 'applied'
            AND va.transition_from IN ('awaiting_payment', 'pending', 'expired', 'confirmed')
            AND va.transition_to = 'review'
          )
        )
      )
    )
)
BEGIN
  SELECT RAISE(ABORT, 'acceptance audit invalid');
END;

CREATE TRIGGER tg_vo_acceptance_audit_update
BEFORE UPDATE ON verification_operator_acceptance_audit
BEGIN
  SELECT RAISE(ABORT, 'acceptance audit immutable');
END;

CREATE TRIGGER tg_vo_acceptance_audit_delete
BEFORE DELETE ON verification_operator_acceptance_audit
BEGIN
  SELECT RAISE(ABORT, 'acceptance audit immutable');
END;
```

This trigger binds `key_hash`, operator, credential, source attempt, intent, and exact output
tuple. It rejects unsupported status/outcome combinations and ambiguous review reasons.

## 5. Request audit trigger

```sql
CREATE TRIGGER tg_vo_request_acceptance_audit_insert
BEFORE INSERT ON verification_operator_requests
WHEN NEW.accept = 1
AND NOT EXISTS (
  SELECT 1
  FROM verification_operator_acceptance_audit a
  JOIN verification_operator_acceptances x
    ON x.key_hash = a.key_hash
  JOIN donation_verifications d
    ON d.intent_id = x.intent_id
  WHERE a.key_hash = NEW.key_hash
    AND x.intent_id = NEW.intent_id
    AND d.intent_id = NEW.intent_id
    AND d.state = 'review'
    AND d.version = NEW.expected_version
    AND NEW.result_version = NEW.expected_version + 1
    AND NEW.result_state = 'confirmed'
)
BEGIN
  SELECT RAISE(ABORT, 'acceptance request audit missing');
END;
```

The existing `tg_vor_insert` remains unchanged and decline requests continue to use
`accept=0` with no acceptance/audit row.

## 6. Verification event link

Add migration 0004 column and index:
The concrete migration strategy uses Alembic batch mode because
`verification_events` already exists and this revision must add a foreign key while preserving
the existing `ix_ve_intent` index.

Trigger preservation under batch reconstruction: SQLite table reconstruction
(`recreate="always"`) builds a replacement table and drops the original table. Triggers
attached to the original `verification_events` table are dropped with it and are **not**
preserved or recreated automatically by batch mode.

Existing `verification_events` trigger inventory, established from the migration source
inspected for this specification (no trigger names are invented):

- `backend/migrations/versions/0001_baseline.py` creates no triggers.
- `backend/migrations/versions/0002_verification_state.py` creates `verification_events`
  with index `ix_ve_intent` only (table at lines 138–151); it creates no trigger on
  `verification_events`. Its sole trigger, `tg_dv_created_height_fixed` (lines 42–46, created
  at line 94), is attached to `donation_verifications`, not to `verification_events`.
- `backend/migrations/versions/0003_output_claims.py` creates no trigger on
  `verification_events`. Every trigger in its `TRIGGERS` tuple (lines 71–161) is attached to
  another table: `verification_output_claims`, `verification_operator_acceptances`,
  `verification_operator_requests`, `verification_attempts`, or `donation_verifications`.

Preservation plan: there is no pre-0004 trigger attached to `verification_events` to
recreate after batch reconstruction, so none is recreated. Triggers on other tables are
unaffected because only `verification_events` is reconstructed. The 0004 triggers defined in
this specification for `verification_events` are created after reconstruction; they are not
"preserved" by it.

Unresolved prerequisite: the migration source establishes the triggers present in a database
built by migrations 0001–0003. It cannot by itself prove that a particular existing database
file has no additional manually added trigger on `verification_events`, because no such file
was inspected for this specification. Before 0004 is applied, the migration must either
verify at migration time that no trigger attached to `verification_events` exists beyond the
inventory above (refusing if one does), or capture and recreate any such trigger explicitly.
Automatic preservation must not be claimed.

```python
op.drop_index("ix_ve_intent", table_name="verification_events")

with op.batch_alter_table("verification_events", recreate="always") as batch_op:
    batch_op.add_column(
        sa.Column(
            "operator_request_hash",
            sa.String(64),
            sa.ForeignKey(
                "verification_operator_requests.key_hash",
                name="fk_ve_operator_request_hash",
            ),
            nullable=True,
        )
    )
    batch_op.create_index(
        "ux_ve_operator_request_hash",
        ["operator_request_hash"],
        unique=True,
        sqlite_where=sa.text("operator_request_hash IS NOT NULL"),
    )

op.create_index(
    "ix_ve_intent",
    "verification_events",
    ["intent_id", "id"],
    unique=False,
)
```

The existing `ix_ve_intent` index is explicitly dropped before batch reconstruction and recreated
once afterward. This avoids a duplicate-index reconstruction.

Verified migration-runner behavior (from runner source inspected for this specification, not
assumed): `backend/app/migrations.py` `migration_engine()` (lines 118–126) builds the migration
engine with `foreign_keys=False`; `backend/app/db.py` `immediate_sqlite_engine()` (lines 77–87)
sets `PRAGMA foreign_keys` at connect time, outside any transaction, and starts every transaction
with `BEGIN IMMEDIATE`; `backend/migrations/env.py` (lines 36–47) runs the migrations in one such
transaction and registers `check_foreign_keys_after_step` as the `on_version_apply` hook;
`backend/app/migrations.py` `check_foreign_keys_after_step()` (lines 129–141) runs
`PRAGMA foreign_key_check` after each revision step and raises inside the transaction on any
violation, rolling the whole run back. The runner does not attempt to change
`PRAGMA foreign_keys` from ON to OFF inside an active transaction.

Migration prerequisite: 0004 must be run under that verified behavior — foreign-key enforcement
OFF established before the migration transaction begins (SQLite ignores changes to this setting
inside a transaction), one `BEGIN IMMEDIATE` transaction, and `PRAGMA foreign_key_check` after
the revision step with rollback on violation. If 0004 were ever run through a different runner
whose implementation had not been inspected, the FK-off-before-transaction and
`foreign_key_check` behavior must be treated as a prerequisite to establish and verify, not as
an established fact. Operationally, the migration requires:

1. connect with `PRAGMA foreign_keys=OFF` (before any transaction);
2. begin `BEGIN IMMEDIATE`;
3. run batch DDL and create the request-hash FK/partial index;
4. run `PRAGMA foreign_key_check` after the revision step;
5. if violations exist, raise and roll back the whole transaction;
6. commit only after no migration-step FK violation remains.

Application verification transactions must continue to connect with foreign-key enforcement ON
and start `BEGIN IMMEDIATE`. Deferred foreign keys remain checked at commit.

The resulting partial unique index is:

```sql
CREATE UNIQUE INDEX ux_ve_operator_request_hash
ON verification_events(operator_request_hash)
WHERE operator_request_hash IS NOT NULL;
```

The linked event FK is immediate because the request row is inserted before the event row.

The FK provides existence only; the trigger below supplies semantic equality.

Complete operator event insert trigger:

```sql
CREATE TRIGGER tg_vo_event_operator_insert
BEFORE INSERT ON verification_events
WHEN
  (
    NEW.operator_request_hash IS NOT NULL
    AND NOT EXISTS (
      SELECT 1
      FROM verification_operator_requests r
      JOIN verification_operator_acceptances x
        ON x.key_hash = r.key_hash
      JOIN verification_operator_acceptance_audit a
        ON a.key_hash = r.key_hash
      JOIN verification_operator_identities i
        ON i.operator_id = a.operator_id
      JOIN verification_operator_credentials c
        ON c.credential_id = a.credential_id
      JOIN donation_verifications d
        ON d.intent_id = r.intent_id
      JOIN verification_attempts va
        ON va.attempt_id = a.source_attempt_id
      JOIN verification_output_claims voc
        ON voc.intent_id = r.intent_id
       AND voc.txid = d.claimed_txid
       AND voc.output_pool = d.claimed_output_pool
       AND voc.output_index = d.claimed_output_index
      WHERE r.key_hash IS NEW.operator_request_hash
        AND r.accept = 1
        AND r.intent_id IS NEW.intent_id
        AND NEW.reason IS r.reason
        AND r.result_state = 'confirmed'
        AND r.outcome = 'operator_resolved'
        AND r.result_version = d.version
        AND r.expected_version + 1 = r.result_version
        AND x.intent_id = r.intent_id
        AND x.accepted_txid IS d.seen_txid
        AND x.accepted_output_pool IS d.seen_output_pool
        AND x.accepted_output_index IS d.seen_output_index
        AND d.state = 'confirmed'
        AND d.confirmation_method = 'operator_reviewed'
        AND d.claimed_txid IS x.accepted_txid
        AND d.claimed_output_pool IS x.accepted_output_pool
        AND d.claimed_output_index IS x.accepted_output_index
        AND d.last_result_attempt_id IS a.source_attempt_id
        AND c.operator_id = i.operator_id
        AND c.revoked_at IS NULL
        AND i.status = 'active'
        AND i.acceptance_capability = 1
        AND va.intent_id = d.intent_id
        AND va.finished_at IS NOT NULL
        AND va.txid IS d.seen_txid
        AND va.output_pool IS d.seen_output_pool
        AND va.output_index IS d.seen_output_index
        AND
        (
          (
            voc.claimed_by = 'operator'
            AND voc.operator_request IS r.key_hash
          )
          OR
          (
            voc.claimed_by = 'operator'
            AND voc.operator_request IS NOT r.key_hash
            AND EXISTS (
              SELECT 1
              FROM verification_operator_requests old_request
              JOIN verification_operator_acceptances old_acceptance
                ON old_acceptance.key_hash = old_request.key_hash
              WHERE old_request.key_hash = voc.operator_request
                AND old_request.accept = 1
                AND old_request.intent_id = r.intent_id
                AND old_acceptance.intent_id = r.intent_id
                AND old_acceptance.accepted_txid = voc.txid
                AND old_acceptance.accepted_output_pool = voc.output_pool
                AND old_acceptance.accepted_output_index = voc.output_index
            )
          )
          OR
          (
            voc.claimed_by = 'verifier'
            AND EXISTS (
              SELECT 1
              FROM verification_attempts claim_attempt
              WHERE claim_attempt.attempt_id = voc.attempt_id
                AND claim_attempt.intent_id = voc.intent_id
                AND claim_attempt.finished_at IS NOT NULL
                AND claim_attempt.outcome = 'applied'
                AND claim_attempt.status = 'confirmed'
                AND claim_attempt.transition_to = 'confirmed'
                AND claim_attempt.txid = voc.txid
                AND claim_attempt.output_pool = voc.output_pool
                AND claim_attempt.output_index = voc.output_index
            )
          )
        )
        AND
        (
          (
            va.status = 'confirmed'
            AND va.outcome IN ('applied', 'no_change')
            AND va.output_pool = 4
            AND va.txid IS NOT NULL
            AND va.output_index IS NOT NULL
            AND va.mined_height IS NOT NULL
            AND va.confirmations IS NOT NULL
            AND va.confirmations >= 1
            AND va.reason = 'ok'
            AND va.retry = 'none'
            AND
            (
              (
                va.outcome = 'no_change'
                AND va.transition_from IS NULL
                AND va.transition_to IS NULL
              )
              OR
              (
                va.outcome = 'applied'
                AND va.transition_from = 'confirmed'
                AND va.transition_to = 'review'
              )
            )
          )
          OR
          (
            va.status = 'pending'
            AND va.outcome = 'no_change'
            AND va.output_pool = 4
            AND va.txid IS NOT NULL
            AND va.output_index IS NOT NULL
            AND va.transition_from IS NULL
            AND va.transition_to IS NULL
            AND va.retry = 'later'
            AND
            (
              (
                va.reason = 'unmined'
                AND va.mined_height IS NULL
                AND va.confirmations IS NULL
              )
              OR
              (
                va.reason IN ('scan_incomplete', 'insufficient_confirmations')
                AND va.mined_height IS NOT NULL
                AND va.confirmations IS NOT NULL
              )
            )
          )
          OR
          (
            va.status = 'pending'
            AND va.outcome = 'applied'
            AND va.output_pool = 4
            AND va.txid IS NOT NULL
            AND va.output_index IS NOT NULL
            AND va.retry = 'later'
            AND va.transition_from IN (
              'awaiting_payment',
              'pending',
              'expired',
              'confirmed'
            )
            AND va.transition_to = 'review'
            AND
            (
              (
                va.reason = 'unmined'
                AND va.mined_height IS NULL
                AND va.confirmations IS NULL
              )
              OR
              (
                va.reason IN ('scan_incomplete', 'insufficient_confirmations')
                AND va.mined_height IS NOT NULL
                AND va.confirmations IS NOT NULL
              )
            )
          )
          OR
          (
            va.status = 'rejected'
            AND va.output_pool = 4
            AND va.txid IS NOT NULL
            AND va.output_index IS NOT NULL
            AND va.confirmations IS NULL
            AND va.reason IN (
              'wrong_pool',
              'wrong_receiving_account',
              'not_an_external_receipt',
              'underpaid',
              'overpaid_needs_review',
              'intent_expired_payment_needs_review',
              'mined_before_intent_created'
            )
            AND va.retry = 'operator'
            AND
            (
              (
                va.outcome = 'no_change'
                AND va.transition_from IS NULL
                AND va.transition_to IS NULL
              )
              OR
              (
                va.outcome = 'applied'
                  AND va.transition_from IN ('awaiting_payment', 'pending', 'expired', 'confirmed')
                AND va.transition_to = 'review'
              )
            )
          )
        )
    )
  )
  OR
  (
    NEW.operator_request_hash IS NULL
    AND
    (
      NEW.actor IS 'operator'
      OR NEW.action IS 'verification.review_resolved'
    )
    AND NOT (
      NEW.actor IS 'operator'
      AND NEW.action IS 'verification.review_resolved'
      AND NEW.from_state IS 'review'
      AND NEW.to_state IS 'expired'
    )
  )
  OR
  (
    NEW.operator_request_hash IS NULL
    AND NEW.actor IS 'operator'
    AND NEW.action IS 'verification.review_resolved'
    AND NEW.from_state IS 'review'
    AND NEW.to_state IS 'expired'
    AND NOT EXISTS (
      SELECT 1
      FROM verification_operator_requests r
      JOIN donation_verifications d
        ON d.intent_id = r.intent_id
      WHERE r.intent_id = NEW.intent_id
        AND r.accept = 0
        AND r.result_state = 'expired'
        AND r.result_version = d.version
        AND r.expected_version + 1 = r.result_version
        AND NEW.reason IS r.reason
        AND d.state = 'expired'
        AND NOT EXISTS (
          SELECT 1
          FROM verification_operator_acceptances x
          WHERE x.key_hash = r.key_hash
        )
        AND NOT EXISTS (
          SELECT 1
          FROM verification_operator_acceptance_audit a
          WHERE a.key_hash = r.key_hash
        )
    )
  )
  OR
  (
    NEW.operator_request_hash IS NOT NULL
    AND
    (
      NEW.actor IS NOT 'operator'
      OR NEW.action IS NOT 'verification.review_resolved'
      OR NEW.from_state IS NOT 'review'
      OR NEW.to_state IS NOT 'confirmed'
    )
  )
BEGIN
  SELECT RAISE(ABORT, 'operator verification event invalid');
END;
```

Operator `review -> expired` decline behavior is unchanged: its event has no
`operator_request_hash`, and no operator acceptance audit is created.

Null-safe checks preserve NULL comparisons using `IS` and `IS NOT`.

Verification-event update/delete triggers:

```sql
CREATE TRIGGER tg_vo_verification_event_update
BEFORE UPDATE ON verification_events
WHEN
  (
    OLD.operator_request_hash IS NULL
    AND NEW.operator_request_hash IS NOT NULL
  )
  OR
  (
    OLD.operator_request_hash IS NOT NULL
    AND NEW.operator_request_hash IS NULL
  )
  OR
  (
    OLD.operator_request_hash IS NOT NEW.operator_request_hash
  )
  OR
  (
    OLD.operator_request_hash IS NOT NULL
    AND (
      NEW.id IS NOT OLD.id
      OR NEW.intent_id IS NOT OLD.intent_id
      OR NEW.at IS NOT OLD.at
      OR NEW.actor IS NOT OLD.actor
      OR NEW.action IS NOT OLD.action
      OR NEW.from_state IS NOT OLD.from_state
      OR NEW.to_state IS NOT OLD.to_state
      OR NEW.reason IS NOT OLD.reason
    )
  )
BEGIN
  SELECT RAISE(ABORT, 'verification event immutable');
END;

CREATE TRIGGER tg_vo_verification_event_delete
BEFORE DELETE ON verification_events
WHEN OLD.operator_request_hash IS NOT NULL
BEGIN
  SELECT RAISE(ABORT, 'linked verification event immutable');
END;
```

## 7. Source-attempt eligibility matrix

The exact 0002 contract and reader semantics permit only the following combinations. The
source-attempt eligibility predicate block (`va.*`) is identical in
`tg_vo_acceptance_audit_insert` and `tg_vo_event_operator_insert`: neither trigger adds a
status/outcome-branch predicate the other lacks. The triggers differ only in their surrounding
context (audit-time `d.state = 'review'` versus event-time operator-resolution state), not in
source-attempt eligibility.

| Status | Outcome | Required transition | Required tuple/contract fields |
|---|---|---|---|
| confirmed | no_change | `transition_from IS NULL` and `transition_to IS NULL` | exact full tuple; pool 4; reason='ok'; retry='none'; mined_height IS NOT NULL; confirmations IS NOT NULL and >= 1 |
| confirmed | applied | record moved `confirmed -> review` | exact full tuple; pool 4; reason='ok'; retry='none'; mined_height IS NOT NULL; confirmations IS NOT NULL and >= 1 |
| pending | no_change | `transition_from IS NULL` and `transition_to IS NULL` | exact full tuple; pool 4; retry='later'; `unmined` requires mined_height IS NULL and confirmations IS NULL; `scan_incomplete`/`insufficient_confirmations` require mined_height IS NOT NULL and confirmations IS NOT NULL |
| pending | applied | source state `awaiting_payment`, `pending`, `expired`, or `confirmed`; resulting transition is `-> review` | exact full tuple; pool 4; retry='later'; `unmined` requires mined_height IS NULL and confirmations IS NULL; `scan_incomplete`/`insufficient_confirmations` require mined_height IS NOT NULL and confirmations IS NOT NULL |
| rejected | no_change | `transition_from IS NULL` and `transition_to IS NULL` | exact full tuple; pool 4; reason in (`wrong_pool`, `wrong_receiving_account`, `not_an_external_receipt`, `underpaid`, `overpaid_needs_review`, `intent_expired_payment_needs_review`, `mined_before_intent_created`); retry='operator'; confirmations IS NULL; mined_height not constrained |
| rejected | applied | source state `awaiting_payment`, `pending`, `expired`, or `confirmed`; resulting transition is `-> review` | exact full tuple; pool 4; same seven identity-bearing rejected reasons as rejected/no_change; retry='operator'; confirmations IS NULL; mined_height not constrained |
| not_found | any | no exact candidate | reject |
| error | any | no exact candidate | reject |
| any | stale_discarded | stale result | reject |
| any | reader_error/result_invalid/not_attempted | no supported candidate | reject |

The contract rejects `multiple_outputs_carry_reference` as having no exact output. It also
rejects confirmed results with pool other than 4 or fewer than 1 confirmation.

Allowed applied transitions follow `state.py`:

- `confirmed -> review` may result from a confirmed result that moved output, or from
  pending/rejected results observed while already confirmed.
- `awaiting_payment -> review`, `pending -> review`, and `expired -> review` are
  legitimate pending/applied or rejected/applied paths when the state machine has an exact
  candidate and moves to review.
- `pending -> review` may result from a rejected result or from a pending result whose
  observed output moved identity while in pending state.
- `pending + applied` is supported from source states `awaiting_payment`, `pending`,
  `expired`, and `confirmed`, subject to each branch's exact transition and result fields.

Rejected+applied sources verified independently against `state.py decide()` (each source
confirmed from its own code path, not inferred from the pending paths):

- `awaiting_payment -> review`: a `rejected` result falls through to the `rejected` handling
  returning `Decision(R, result.reason, ...)`; the expired-intent candidate path also returns
  `Decision(R, REVIEW_LATE_PAYMENT, ...)` for rejected results.
- `pending -> review`: the same `rejected` handling returns `Decision(R, result.reason, ...)`;
  a differing observed identity from a seen pending payment also returns
  `Decision(R, REVIEW_PAYMENT_MOVED, ...)`.
- `expired -> review`: `expired` with a candidate result (rejected is a candidate) returns
  `Decision(R, REVIEW_LATE_PAYMENT, observe=ident)`.
- `confirmed -> review`: in `confirmed` state a rejected result is neither the same-identity
  confirmed case nor a non-reorg error, so it returns `Decision(R, REVIEW_CONFIRMED_REJECTED,
  observe=ident)`.
- `review` itself is correctly excluded: results in `review` return an unchanged `Decision(R)`
  (recorded as `no_change`, not applied).

All four sources are therefore retained in the rejected+applied branch of both triggers.

## 8. Audited source-attempt immutability and retention

```sql
CREATE TRIGGER tg_vo_attempt_acceptance_update
BEFORE UPDATE ON verification_attempts
WHEN EXISTS (
  SELECT 1
  FROM verification_operator_acceptance_audit a
  WHERE a.source_attempt_id = OLD.attempt_id
)
BEGIN
  SELECT RAISE(ABORT, 'audited source attempt immutable');
END;

CREATE TRIGGER tg_vo_attempt_acceptance_delete
BEFORE DELETE ON verification_attempts
WHEN EXISTS (
  SELECT 1
  FROM verification_operator_acceptance_audit a
  WHERE a.source_attempt_id = OLD.attempt_id
)
BEGIN
  SELECT RAISE(ABORT, 'audited source attempt immutable');
END;
```

Retention selection must exclude every audit-referenced source attempt:

```sql
AND va.attempt_id NOT IN (
  SELECT source_attempt_id
  FROM verification_operator_acceptance_audit
  WHERE source_attempt_id IS NOT NULL
)
```

The locked deletion recheck repeats this predicate and obtains `_select` inside `BEGIN IMMEDIATE`.
No FK failure may be the only retention protection.

## 9. 0003 compatibility and exact claim DDL

Migration 0003 defines this permanent claim table:

```sql
CREATE TABLE verification_output_claims (
  txid TEXT NOT NULL,
  output_pool INTEGER NOT NULL,
  output_index INTEGER NOT NULL,
  intent_id TEXT NOT NULL,
  claimed_by TEXT NOT NULL,
  attempt_id TEXT,
  operator_request TEXT,
  claimed_at DATETIME NOT NULL,
  PRIMARY KEY(txid, output_pool, output_index),
  FOREIGN KEY(intent_id)
    REFERENCES donation_verifications(intent_id),
  FOREIGN KEY(attempt_id)
    REFERENCES verification_attempts(attempt_id),
  FOREIGN KEY(operator_request)
    REFERENCES verification_operator_requests(key_hash),
  FOREIGN KEY(
    intent_id,
    txid,
    output_pool,
    output_index
  )
  REFERENCES donation_verifications(
    intent_id,
    claimed_txid,
    claimed_output_pool,
    claimed_output_index
  )
  DEFERRABLE INITIALLY DEFERRED,
  UNIQUE(intent_id),
  CHECK(claimed_by IN ('verifier', 'operator')),
  CHECK(
    (claimed_by = 'verifier') = (attempt_id IS NOT NULL)
  ),
  CHECK(
    (claimed_by = 'operator') = (operator_request IS NOT NULL)
  )
);
```

Relevant columns are:

- `verification_output_claims.txid`
- `verification_output_claims.output_pool`
- `verification_output_claims.output_index`
- `verification_output_claims.intent_id`
- `verification_output_claims.claimed_by`
- `verification_output_claims.attempt_id`
- `verification_output_claims.operator_request`
- `verification_output_claims.claimed_at`

An exact permanent claim branch is accepted only if:

1. `voc.intent_id = r.intent_id`
2. `voc.txid/output_pool/output_index = d.claimed_* = accepted tuple`
3. For a new operator claim: `voc.claimed_by='operator'` and
   `voc.operator_request=r.key_hash`
4. For reuse: the pointer was already exact before the update, and `voc` is the exact
   same-intent permanent claim
5. For verifier claim reuse: `voc.claimed_by='verifier'`, `voc.attempt_id` references a valid
   finished applied confirmed attempt, and its exact tuple matches

The pointer-preexistence requirement is enforced by `tg_voa_insert` and
`tg_dv_claim_update`; migration 0003 must remain unchanged.

The approved write order remains:

1. acceptance
2. audit
3. request
4. permanent claim if allowed
5. donation verification record update
6. verification transition event
7. precommit invariant SELECT checks
8. commit

Immediate/deferred behavior:

- acceptance → request: deferred
- audit → request: deferred
- claim → record pointer: deferred
- audit → acceptance: immediate
- audit → identity: immediate
- audit → credential: immediate
- audit → source attempt: immediate
- event → request: immediate
- request/acceptance → intent: immediate

## 10. Downgrade refusal

Downgrade must execute inside `BEGIN IMMEDIATE` and run all checks before destructive DDL:

```sql
SELECT 1 FROM verification_operator_acceptance_audit LIMIT 1;
SELECT 1 FROM verification_operator_acceptances LIMIT 1;
SELECT 1 FROM verification_operator_requests WHERE accept = 1 LIMIT 1;
SELECT 1 FROM verification_output_claims
WHERE claimed_by = 'operator' LIMIT 1;
SELECT 1 FROM verification_events
WHERE operator_request_hash IS NOT NULL LIMIT 1;
SELECT 1 FROM verification_operator_identities LIMIT 1;
SELECT 1 FROM verification_operator_credentials LIMIT 1;
SELECT 1 FROM verification_operator_identity_events LIMIT 1;
```

The downgrade is refused if any row exists. Missing tables or failed queries are also refusal.
No history, claim, or event may be deleted or detached.

## 11. SQL invariant mapping

| Invariant | SQL mechanism |
|---|---|
| Valid UTC timestamps | Complete TEXT/calendar/strftime CHECK clauses |
| Identity only approved transitions | `tg_vo_identity_update` |
| Exactly one event per identity transition | `tg_vo_identity_lifecycle_event` plus revision unique index |
| Identity and credential records permanent | BEFORE DELETE triggers |
| Credential only active→revoked | `tg_vo_credential_update` |
| Credential exact replacement | `replaces_credential_id` FK plus unique index |
| Credential digest never reused | global digest unique index |
| Lifecycle evidence immutable | lifecycle update/delete triggers |
| Rotation/revoke events not duplicated | action-specific revision/credential indexes |
| Audit exact source/operator/credential | audit insert trigger |
| Request requires audit | request audit insert trigger |
| Operator event exact chain | event insert trigger |
| Linked verification event immutable | event update/delete trigger |
| Source attempt immutable | attempt update/delete trigger |
| Permanent claim exact pointer | existing 0003 claim and record triggers |
| Retention does not prune audit source | selection and locked recheck predicates |
| Downgrade preserves history | migration transaction preflight |

## 12. Lifecycle event insert trigger

```sql
CREATE TRIGGER tg_vo_lifecycle_event_insert
BEFORE INSERT ON verification_operator_identity_events
WHEN NOT (
  (
    NEW.action = 'first_operator_bootstrapped'
    AND NEW.actor = 'local_admin'
    AND NEW.credential_id IS NULL
    AND NEW.related_credential_id IS NULL
    AND NEW.identity_lifecycle_revision IS 0
    AND NEW.credential_lifecycle_revision IS NULL
  )
  OR
  (
    NEW.action IN (
      'identity_disabled',
      'identity_enabled',
      'identity_revoked'
    )
    AND NEW.actor = 'local_admin'
    AND NEW.credential_id IS NULL
    AND NEW.related_credential_id IS NULL
    AND NEW.identity_lifecycle_revision IS NOT NULL
    AND NEW.credential_lifecycle_revision IS NULL
  )
  OR
  (
    NEW.action = 'credential_revoked'
    AND NEW.actor = 'local_admin'
    AND NEW.credential_id IS NOT NULL
    AND NEW.related_credential_id IS NULL
    AND NEW.identity_lifecycle_revision IS NULL
    AND NEW.credential_lifecycle_revision IS NOT NULL
  )
  OR
  (
    NEW.action = 'credential_rotated'
    AND NEW.actor = 'local_admin'
    AND NEW.credential_id IS NOT NULL
    AND NEW.related_credential_id IS NOT NULL
    AND NEW.identity_lifecycle_revision IS NULL
    AND NEW.credential_lifecycle_revision IS NULL
  )
)
BEGIN
  SELECT RAISE(ABORT, 'lifecycle event shape invalid');
END;
```

Additional row-specific checks:

```sql
CREATE TRIGGER tg_vo_lifecycle_event_identity_state
BEFORE INSERT ON verification_operator_identity_events
WHEN NEW.action IN (
  'identity_disabled',
  'identity_enabled',
  'identity_revoked'
)
AND NOT EXISTS (
  SELECT 1
  FROM verification_operator_identities i
  WHERE i.operator_id = NEW.operator_id
    AND i.lifecycle_revision = NEW.identity_lifecycle_revision
    AND (
      (
        NEW.action = 'identity_disabled'
        AND i.status = 'disabled'
        AND i.acceptance_capability = 0
      )
      OR
      (
        NEW.action = 'identity_enabled'
        AND i.status = 'active'
        AND i.acceptance_capability = 1
      )
      OR
      (
        NEW.action = 'identity_revoked'
        AND i.status = 'revoked'
        AND i.acceptance_capability = 0
      )
    )
)
BEGIN
  SELECT RAISE(ABORT, 'identity lifecycle event state mismatch');
END;

CREATE TRIGGER tg_vo_lifecycle_event_credential_state
BEFORE INSERT ON verification_operator_identity_events
WHEN NEW.action = 'credential_revoked'
AND NOT EXISTS (
  SELECT 1
  FROM verification_operator_credentials c
  WHERE c.credential_id = NEW.credential_id
    AND c.operator_id = NEW.operator_id
    AND c.revoked_at IS NOT NULL
    AND c.lifecycle_revision = NEW.credential_lifecycle_revision
)
BEGIN
  SELECT RAISE(ABORT, 'credential revoke event mismatch');
END;

CREATE TRIGGER tg_vo_lifecycle_event_rotation
BEFORE INSERT ON verification_operator_identity_events
WHEN NEW.action = 'credential_rotated'
AND NOT EXISTS (
  SELECT 1
  FROM verification_operator_credentials old
  JOIN verification_operator_credentials new
    ON new.credential_id = NEW.related_credential_id
  JOIN verification_operator_identities i
    ON i.operator_id = NEW.operator_id
  WHERE old.credential_id = NEW.credential_id
    AND old.operator_id = NEW.operator_id
    AND old.revoked_at IS NOT NULL
    AND new.operator_id = NEW.operator_id
    AND new.revoked_at IS NULL
    AND new.replaces_credential_id = old.credential_id
    AND i.status = 'active'
    AND i.acceptance_capability = 1
)
BEGIN
  SELECT RAISE(ABORT, 'credential rotation event mismatch');
END;
```

## 13. Identity lifecycle triggers

```sql
CREATE TRIGGER tg_vo_identity_insert
BEFORE INSERT ON verification_operator_identities
WHEN NEW.status IS NOT 'active'
  OR NEW.acceptance_capability IS NOT 1
  OR NEW.lifecycle_revision IS NOT 0
  OR EXISTS (SELECT 1 FROM verification_operator_identities)
BEGIN
  SELECT RAISE(ABORT, 'identity bootstrap invalid');
END;
```

This permits only one initial active identity row. It rejects direct attempts to insert a
second identity or a disabled/revoked bootstrap row.

```sql
CREATE TRIGGER tg_vo_identity_update
BEFORE UPDATE ON verification_operator_identities
WHEN
  NEW.operator_id IS NOT OLD.operator_id
  OR NOT (
    (
      NEW.status IS OLD.status
      AND NEW.acceptance_capability IS OLD.acceptance_capability
      AND NEW.lifecycle_revision IS OLD.lifecycle_revision
    )
    OR
    (
      OLD.status = 'active'
      AND NEW.status = 'disabled'
      AND OLD.acceptance_capability = 1
      AND NEW.acceptance_capability = 0
      AND NEW.lifecycle_revision = OLD.lifecycle_revision + 1
    )
    OR
    (
      OLD.status = 'disabled'
      AND NEW.status = 'active'
      AND OLD.acceptance_capability = 0
      AND NEW.acceptance_capability = 1
      AND NEW.lifecycle_revision = OLD.lifecycle_revision + 1
    )
    OR
    (
      OLD.status = 'active'
      AND NEW.status = 'revoked'
      AND OLD.acceptance_capability = 1
      AND NEW.acceptance_capability = 0
      AND NEW.lifecycle_revision = OLD.lifecycle_revision + 1
    )
    OR
    (
      OLD.status = 'disabled'
      AND NEW.status = 'revoked'
      AND OLD.acceptance_capability = 0
      AND NEW.acceptance_capability = 0
      AND NEW.lifecycle_revision = OLD.lifecycle_revision + 1
    )
  )
BEGIN
  SELECT RAISE(ABORT, 'identity lifecycle transition invalid');
END;

CREATE TRIGGER tg_vo_identity_delete
BEFORE DELETE ON verification_operator_identities
BEGIN
  SELECT RAISE(ABORT, 'identity records are permanent');
END;
```

True no-op updates require unchanged status, capability, and revision. A real transition requires
revision `+1`; revision-only, capability-only, and revoked-state transitions are rejected.

```sql
CREATE TRIGGER tg_vo_identity_lifecycle_event
AFTER UPDATE OF status, acceptance_capability
ON verification_operator_identities
WHEN OLD.status IS NOT NEW.status
BEGIN
  INSERT INTO verification_operator_identity_events
    (
      event_id,
      operator_id,
      credential_id,
      related_credential_id,
      identity_lifecycle_revision,
      credential_lifecycle_revision,
      actor,
      action,
      at
    )
  VALUES
    (
      lower(hex(randomblob(16))),
      NEW.operator_id,
      NULL,
      NULL,
      NEW.lifecycle_revision,
      NULL,
      'local_admin',
      CASE
        WHEN OLD.status = 'active' AND NEW.status = 'disabled'
          THEN 'identity_disabled'
        WHEN OLD.status = 'disabled' AND NEW.status = 'active'
          THEN 'identity_enabled'
        WHEN OLD.status IN ('active', 'disabled') AND NEW.status = 'revoked'
          THEN 'identity_revoked'
      END,
      strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    );
END;
```

The BEFORE trigger and AFTER trigger execute in the same transaction. A direct SQL state change
cannot omit the matching event. It can still be fabricated by direct SQL; SQLite cannot prove
that `local_admin` was an authorized human action.

Bootstrap also requires an automatic event:

```sql
CREATE TRIGGER tg_vo_identity_bootstrap_event
AFTER INSERT ON verification_operator_identities
BEGIN
  INSERT INTO verification_operator_identity_events
    (
      event_id,
      operator_id,
      credential_id,
      related_credential_id,
      identity_lifecycle_revision,
      credential_lifecycle_revision,
      actor,
      action,
      at
    )
  VALUES
    (
      lower(hex(randomblob(16))),
      NEW.operator_id,
      NULL,
      NULL,
      0,
      NULL,
      'local_admin',
      'first_operator_bootstrapped',
      strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    );
END;
```

This guarantees bootstrap evidence for every identity insert. It does not guarantee a credential
row exists in the same transaction. A credential can be inserted by the approved bootstrap
transaction or the direct-SQL credential trigger can be made to require that no credential
exists before first bootstrap. SQLite has no commit-time enforcement that every active identity
has at least one credential.

## 14. Credential lifecycle and rotation triggers

```sql
CREATE TRIGGER tg_vo_credential_insert
BEFORE INSERT ON verification_operator_credentials
WHEN NOT EXISTS (
  SELECT 1
  FROM verification_operator_identities i
  WHERE i.operator_id = NEW.operator_id
    AND i.status = 'active'
    AND i.acceptance_capability = 1
)
OR NOT (
  (
    NEW.replaces_credential_id IS NULL
    AND NEW.revoked_at IS NULL
    AND NEW.lifecycle_revision = 0
    AND NOT EXISTS (
      SELECT 1
      FROM verification_operator_credentials existing
      WHERE existing.operator_id = NEW.operator_id
    )
  )
  OR
  (
    NEW.replaces_credential_id IS NOT NULL
    AND NEW.revoked_at IS NULL
    AND NEW.lifecycle_revision = 0
    AND EXISTS (
      SELECT 1
      FROM verification_operator_credentials old
      WHERE old.credential_id = NEW.replaces_credential_id
        AND old.operator_id = NEW.operator_id
        AND old.revoked_at IS NOT NULL
    )
    AND NOT EXISTS (
      SELECT 1
      FROM verification_operator_credentials active
      WHERE active.operator_id = NEW.operator_id
        AND active.revoked_at IS NULL
    )
  )
)
BEGIN
  SELECT RAISE(ABORT, 'credential insertion invalid');
END;
```

The first branch also permits a first credential when no old credential exists. The replacement
branch permits exactly one old revoked credential and no currently active credential.

```sql
CREATE TRIGGER tg_vo_credential_update
BEFORE UPDATE ON verification_operator_credentials
WHEN
  NEW.credential_id IS NOT OLD.credential_id
  OR NEW.operator_id IS NOT OLD.operator_id
  OR NEW.credential_digest IS NOT OLD.credential_digest
  OR NEW.created_at IS NOT OLD.created_at
  OR NEW.replaces_credential_id IS NOT OLD.replaces_credential_id
  OR NOT (
    (
      NEW.revoked_at IS OLD.revoked_at
      AND NEW.lifecycle_revision IS OLD.lifecycle_revision
    )
    OR
    (
      OLD.revoked_at IS NULL
      AND NEW.revoked_at IS NOT NULL
      AND NEW.lifecycle_revision = OLD.lifecycle_revision + 1
    )
  )
BEGIN
  SELECT RAISE(ABORT, 'credential lifecycle immutability invalid');
END;
```

```sql
CREATE TRIGGER tg_vo_credential_delete
BEFORE DELETE ON verification_operator_credentials
BEGIN
  SELECT RAISE(ABORT, 'credential records are permanent');
END;
```

Revocation event:

```sql
CREATE TRIGGER tg_vo_credential_revoked_event
AFTER UPDATE OF revoked_at
ON verification_operator_credentials
WHEN OLD.revoked_at IS NULL
AND NEW.revoked_at IS NOT NULL
BEGIN
  INSERT INTO verification_operator_identity_events
    (
      event_id,
      operator_id,
      credential_id,
      related_credential_id,
      identity_lifecycle_revision,
      credential_lifecycle_revision,
      actor,
      action,
      at
    )
  VALUES
    (
      lower(hex(randomblob(16))),
      NEW.operator_id,
      NEW.credential_id,
      NULL,
      NULL,
      NEW.lifecycle_revision,
      'local_admin',
      'credential_revoked',
      NEW.revoked_at
    );
END;
```

Rotation event:

```sql
CREATE TRIGGER tg_vo_credential_rotated_event
AFTER INSERT ON verification_operator_credentials
WHEN NEW.replaces_credential_id IS NOT NULL
BEGIN
  INSERT INTO verification_operator_identity_events
    (
      event_id,
      operator_id,
      credential_id,
      related_credential_id,
      identity_lifecycle_revision,
      credential_lifecycle_revision,
      actor,
      action,
      at
    )
  VALUES
    (
      lower(hex(randomblob(16))),
      NEW.operator_id,
      NEW.replaces_credential_id,
      NEW.credential_id,
      NULL,
      NULL,
      'local_admin',
      'credential_rotated',
      strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    );
END;
```

Lifecycle-event uniqueness is action-specific:

```sql
CREATE UNIQUE INDEX ux_vo_identity_event_revision
ON verification_operator_identity_events(
  operator_id,
  identity_lifecycle_revision
)
WHERE identity_lifecycle_revision IS NOT NULL;

CREATE UNIQUE INDEX ux_vo_credential_revocation_revision
ON verification_operator_identity_events(
  credential_id,
  credential_lifecycle_revision
)
WHERE action = 'credential_revoked';

CREATE UNIQUE INDEX ux_vo_rotation_new_credential
ON verification_operator_identity_events(
  related_credential_id
)
WHERE action = 'credential_rotated';
```

The credential revoke event and credential rotation event do not collide: revoke has
`credential_lifecycle_revision` and `credential_id=old`, while rotation has
`credential_lifecycle_revision=NULL`, `credential_id=old`, and
`related_credential_id=new`.
