# E2.2 implementation plan: persistent verification state

Status: **approved (U1–U9) and implemented, uncommitted.** §1–§14 are the plan as approved,
written against HEAD `e149bfca2696559e285206485f7eba59fdffe662`; they are kept unchanged as the
record of what was proposed. **§15 records what was actually built and where it differs.** Where §15
and earlier sections disagree, §15 is correct. The demo database was never opened.

Inputs:
* `E2_DATABASE_PERSISTENCE_DESIGN.md` ("design")
* `E2_ARCHITECTURE_DECISION_BRIEF.md` ("brief")
* `E2_1_IMPLEMENTATION_PLAN.md`
* `E2_OPERATIONS.md`
* `E1_VERIFICATION_SERVICE.md`
* the code under `backend/app/services/verification/`, `routers/verification.py`, `db.py`,
  `migrations.py`, `migrations/`
* the tests `test_verification_*.py` and `test_migrations.py`

Labels used throughout:
* **[verified]** checked in the code or by the E2.1 tests at this HEAD.
* **[decision]** already approved (Q10, Q11, D1; Q3, Q4 and Q5 are provisional).
* **[assumption]** believed true and not yet proven; each one names how it will be proven.
* **[recommendation]** new in this plan; needs approval. Each is also listed in §11.

---

## 1. Scope

E2.2 makes the E1 verification state durable:
1. per-intent state;
2. attempt history;
3. versions with optimistic concurrency;
4. duplicate-attempt protection and operator idempotency;
5. recovery after a restart;
6. stale and out-of-order results;
7. retention.

The rules of the E1 state machine (`state.py::ALLOWED`, `decide`) and contract v1 are unchanged.
The only intended rule change is Q4 (§4.4), which needs confirmation.

**Out of scope:**
* output claims and the E2.3 uniqueness system;
* the E2.4 app-wide transaction and race fixes;
* a creation path for `testnet_wallet_verified` intents (E4);
* chain-tip observations (E3/E4);
* the legacy status projection (E4, Q2);
* PostgreSQL;
* any real wallet, key, address, transaction or funds.

---

## 2. Current architecture findings

### 2.1 E1 service and store [verified]

* **The service mutates plain dataclasses inside `store.transaction()`.** `VerificationService`
  (`service.py`) works on `VerificationRecord` and `Attempt` objects that it fetches from dict-like
  attributes of the store: `st.records`, `st.attempts`, `st.audit.append`, `st.idempotency`,
  `st.claim`, `st.claimed_by_other`. `InMemoryVerificationStore.transaction()` is a single `RLock`.
  The service holds no SQL concepts.
* **`recheck` runs two transactions with the reader call between them, outside any lock.**
  * The first transaction: gate (`in_progress`, `cooldown`, `paused`, `not_due`), then create the
    attempt, then set `in_flight_attempt_id` and `in_flight_since`.
  * The second transaction applies the result. The result is treated as stale, and discarded, if
    any of these holds:
    * its attempt is no longer the one in flight;
    * `rec.version != attempt.base_version`;
    * `result.verified_at < rec.last_result_at`.
* **`version` (E1 semantics)** is bumped on every applied result (including `no_change`), on clock
  expiry and on operator resolution. It is **not** bumped when an attempt starts. Operators pass it
  back as `expected_version`.
* **Lease.** A new attempt may start once `in_flight_since + 30 s` has passed. The old attempt is
  **not** marked; when its reply finally arrives it is `stale_discarded`
  (`test_stale_result_after_lease_expiry_is_discarded`).
* **Record creation is lazy.** `recheck` and `expire_if_due` create the record with state
  `awaiting_payment` on first use.
* **Write-only and derived fields.** `last_result` (the full `VerificationResult`) is write-only;
  only `last_result_at` is ever read. `claimed_identity` is per-intent; the global claims live in
  `store.claims: dict[identity, intent_id]`, and an intent may hold two claims
  (`assert len(store.claims) == 2`).
* **Operator idempotency is a global key.** The key maps to `((intent_id, accept,
  expected_version), Outcome)`; a mismatch raises `IdempotencyConflict`.
* **`resolve_review(accept=True)` with no `seen_identity` confirms without a claim.** Q4 says this
  must stop (§4.4).
* **The E1 tests inspect the store directly:** `store.claims == {...}`, `len(store.audit)`,
  `store.attempts[id].reason`, `InMemoryVerificationStore.persistent is False`. Running them
  against a SQL store therefore needs the same read-only inspection surface (§4.2).

### 2.2 Intents, router and wiring [verified]

* **`SqlIntentSource` always returns `created_height=None`**, so with SQL intents the service
  answers `intent_created_height_unknown` and never calls a reader.
* **No API path can create a `testnet_wallet_verified` intent.**
* **`app.state.verification_service` is `None` in production.** The only route,
  `POST …/verification/recheck`, therefore returns 503 unless a test injects a service. The route
  accepts no body and no parameters.
* **E1 never writes `donation_intents`.** `test_confirmed_in_memory_state_never_touches_legacy_status`
  asserts it.
* **`routers/donations.py::_expire_if_needed` expires any `awaiting_payment` intent past its
  expiry, whatever its mode.** Harmless today: no wallet-verified intents exist.

### 2.3 Database layer after E2.1 [verified]

* **The application engine (`db.py`) keeps legacy `sqlite3` transaction control**, where `BEGIN`
  is sent only before the first DML statement, with `PRAGMA foreign_keys = ON` on every connection
  (D1). Changing this is E2.4.
* **Migrations and stamps run on a separate engine (`migrations.migration_engine`)** with
  `isolation_level=None` and `BEGIN IMMEDIATE`: one transaction per run, foreign keys off, and
  `foreign_key_check` after each step.
* **Startup (`ensure_schema`) only creates a new database; it never upgrades one.** Head is
  `0001_baseline`.
* **SQLite datetimes.** `DateTime(timezone=True)` stores naive text on SQLite, and the legacy code
  re-attaches UTC by hand (`_aware`). Microseconds are kept.

### 2.4 Consequences for E2.2

1. **Moving the head breaks existing tests.** As soon as `0002` exists, the head is no longer the
   baseline. Some `test_migrations.py` assertions (`version_rows == [BASELINE]`,
   `len(tables) == 8`, `known_revisions == {baseline}`) and the test-only revisions with
   `down_revision = "0001_baseline"` must follow the head. Otherwise the scratch script folders
   have two heads and `head_revision` raises `migration_heads_invalid`. These are fixture
   adjustments that track the new head; every assertion keeps its meaning. §8.6 lists each one.
2. **Rollback needs a downgrade command.** After a database is upgraded to `0002`, the code at
   `e149bfc` refuses it at startup (`database_revision_unknown`). Rolling back the code therefore
   needs either a restored pre-upgrade backup or an explicit downgrade. `db_admin` has no
   `downgrade` command today (§7, §13).
3. **The demo database (unadopted) stays refused.** After E2.2:
   * unadopted, it is refused with `database_not_adopted`;
   * once adopted at `0001`, it is refused with `database_behind` until
     `db_admin upgrade --confirm` is run.

   Nothing in E2.2 runs either step.

---

## 3. Proposed database schema (revision `0002_verification_state`) [recommendation]

Four new tables. **`donation_intents` is not altered** (design §4.1). Every timestamp is UTC,
stored through one `UTCDateTime` type that refuses naive datetimes on write and returns aware UTC
on read. Its text format sorts correctly, so SQL comparisons on it are valid.

### 3.1 `donation_verifications`: one row per wallet-verified intent

```sql
CREATE TABLE donation_verifications (
    intent_id                 VARCHAR(36) NOT NULL PRIMARY KEY REFERENCES donation_intents (id),
    state                     VARCHAR(20) NOT NULL,
    version                   INTEGER     NOT NULL DEFAULT 0,   -- E1 state version (operators see it)
    row_revision              INTEGER     NOT NULL DEFAULT 0,   -- internal CAS token, bumped on every write
    created_height            INTEGER,                          -- NULL => reader never called
    seen_txid                 VARCHAR(64),
    seen_output_pool          INTEGER,
    seen_output_index         INTEGER,
    seen_mined_height         INTEGER,
    claimed_txid              VARCHAR(64),                      -- per-intent record only; not the uniqueness authority (E2.3)
    claimed_output_pool       INTEGER,
    claimed_output_index      INTEGER,
    confirmation_method       VARCHAR(20),
    review_reason             VARCHAR(64),
    last_result_at            DATETIME,                         -- verified_at of the newest applied result
    last_result_attempt_id    VARCHAR(36),
    consecutive_retryable     INTEGER     NOT NULL DEFAULT 0,
    next_check_after          DATETIME,
    auto_paused               BOOLEAN     NOT NULL DEFAULT 0,
    in_flight_attempt_id      VARCHAR(36),
    in_flight_since           DATETIME,
    last_attempt_id           VARCHAR(36),
    last_attempt_finished_at  DATETIME,
    created_at                DATETIME    NOT NULL,
    updated_at                DATETIME    NOT NULL,
    CONSTRAINT ck_dv_state CHECK (state IN ('awaiting_payment','pending','review','confirmed','expired')),
    CONSTRAINT ck_dv_counters CHECK (version >= 0 AND row_revision >= 0 AND consecutive_retryable >= 0),
    CONSTRAINT ck_dv_height CHECK (created_height IS NULL OR created_height BETWEEN 1 AND 4294967295),
    CONSTRAINT ck_dv_seen CHECK ((seen_txid IS NULL) = (seen_output_pool IS NULL)
                                 AND (seen_txid IS NULL) = (seen_output_index IS NULL)),
    CONSTRAINT ck_dv_claimed CHECK ((claimed_txid IS NULL) = (claimed_output_pool IS NULL)
                                    AND (claimed_txid IS NULL) = (claimed_output_index IS NULL)),
    CONSTRAINT ck_dv_txids CHECK ((seen_txid IS NULL OR (length(seen_txid) = 64 AND seen_txid NOT GLOB '*[^0-9a-f]*'))
                              AND (claimed_txid IS NULL OR (length(claimed_txid) = 64 AND claimed_txid NOT GLOB '*[^0-9a-f]*'))),
    CONSTRAINT ck_dv_method CHECK (confirmation_method IS NULL OR confirmation_method IN ('wallet_verified','operator_reviewed')),
    CONSTRAINT ck_dv_review CHECK (state <> 'review' OR review_reason IS NOT NULL),
    CONSTRAINT ck_dv_in_flight CHECK ((in_flight_attempt_id IS NULL) = (in_flight_since IS NULL))
);
CREATE INDEX ix_dv_due ON donation_verifications (next_check_after)
    WHERE auto_paused = 0 AND next_check_after IS NOT NULL;
```

Notes:
* **Two counters, deliberately.**
  * `version` keeps the exact E1 meaning, so `expected_version`, `base_version` and every E1 test
    are unchanged.
  * `row_revision` is the optimistic-concurrency token for **every** write, including attempt
    starts, which do not bump `version`. Every `UPDATE` is
    `… WHERE intent_id = :id AND row_revision = :loaded`, and rowcount 0 raises `StoreConflict`
    (§4.2).
* **`created_height` is nullable.** This deviates from design §4.3, which had `NOT NULL` plus a
  `tip_observation_id`. Reasons:
  * E1 creates records lazily and already treats a missing height as fail-closed: no reader call,
    outcome `not_attempted`.
  * The tip source is E3/E4.

  A later revision adds `tip_observation_id` and tightens this to `NOT NULL` with a batch copy
  when the creation path exists (U2).
* **`created_height` cannot change once set.** It is an intent fact, so the store never updates it
  after it is set. A trigger makes that a database rule:
  `CREATE TRIGGER tg_dv_created_height_fixed BEFORE UPDATE OF created_height ON
  donation_verifications WHEN OLD.created_height IS NOT NULL AND NEW.created_height IS NOT
  OLD.created_height BEGIN SELECT RAISE(ABORT, 'created_height is immutable'); END;`
* **The `claimed_*` columns hold the E1 `claimed_identity`.** They are a per-intent fact, never
  used to decide uniqueness. Uniqueness is the E2.3 claims table.
* **`last_result_attempt_id` replaces E1's write-only `last_result` object.** The result is rebuilt
  from that attempt row when loaded. There is no foreign key to the attempt: a cycle between the
  two tables would make inserts and pruning awkward on SQLite. Retention never deletes a
  referenced attempt (§6), and a test checks it.
* **No cascading deletes.** Legacy code never deletes intents, and `NO ACTION` foreign keys make
  any attempt to delete an intent that has verification rows fail.

### 3.2 `verification_attempts`: attempt history

```sql
CREATE TABLE verification_attempts (
    attempt_id       VARCHAR(36) NOT NULL PRIMARY KEY,
    intent_id        VARCHAR(36) NOT NULL REFERENCES donation_verifications (intent_id),
    "trigger"        VARCHAR(10) NOT NULL,
    started_at       DATETIME    NOT NULL,
    base_version     INTEGER     NOT NULL,
    superseded_at    DATETIME,          -- lease expired and a newer attempt started
    finished_at      DATETIME,
    outcome          VARCHAR(20),
    status           VARCHAR(10),       -- verifier status, when a valid result arrived
    reason           VARCHAR(64),
    retry            VARCHAR(10),
    txid             VARCHAR(64),
    output_pool      INTEGER,
    output_index     INTEGER,
    mined_height     INTEGER,
    confirmations    INTEGER,
    schema_version   VARCHAR(71),
    verified_at      DATETIME,
    transition_from  VARCHAR(20),
    transition_to    VARCHAR(20),
    CONSTRAINT ck_va_trigger CHECK ("trigger" IN ('donor','operator','sweep')),
    CONSTRAINT ck_va_outcome CHECK (outcome IS NULL OR outcome IN
        ('applied','no_change','stale_discarded','reader_error','result_invalid','not_attempted')),
    CONSTRAINT ck_va_finished CHECK ((finished_at IS NULL) = (outcome IS NULL)),
    CONSTRAINT ck_va_status CHECK (status IS NULL OR status IN ('confirmed','pending','not_found','rejected','error')),
    CONSTRAINT ck_va_retry CHECK (retry IS NULL OR retry IN ('none','later','fix_input','operator')),
    CONSTRAINT ck_va_identity CHECK ((output_pool IS NULL) = (output_index IS NULL)
                                     AND (output_pool IS NULL OR txid IS NOT NULL)),
    CONSTRAINT ck_va_txid CHECK (txid IS NULL OR (length(txid) = 64 AND txid NOT GLOB '*[^0-9a-f]*')),
    CONSTRAINT ck_va_result CHECK ((status IS NULL) = (verified_at IS NULL)),
    CONSTRAINT ck_va_transition CHECK ((transition_from IS NULL) = (transition_to IS NULL)),
    CONSTRAINT ck_va_ranges CHECK ((output_index IS NULL OR output_index >= 0)
                                   AND (mined_height IS NULL OR mined_height >= 1)
                                   AND (confirmations IS NULL OR confirmations >= 0))
);
CREATE UNIQUE INDEX ux_va_running ON verification_attempts (intent_id)
    WHERE finished_at IS NULL AND superseded_at IS NULL;
CREATE INDEX ix_va_intent ON verification_attempts (intent_id, started_at);
CREATE INDEX ix_va_finished ON verification_attempts (finished_at);
```

* **`ux_va_running` is the database's duplicate-attempt guard.** Two un-superseded running
  attempts for one intent are impossible, even for code that skips the service's gate.
* **`superseded_at` keeps E1's lease semantics** (§2.1). Starting an attempt after the lease
  expired sets `superseded_at` on the old one in the same transaction. If its reply arrives later,
  it still records `stale_discarded`, exactly as E1 does. If it never arrives (the process
  crashed), the row stays superseded and unfinished, which is accurate.
* **Result columns follow contract v1 (design §2.5).** The parser has already enforced their shape;
  the CHECKs are a coarser second line of defence. Service failures leave every result column NULL
  and put the service code in `reason`.

### 3.3 `verification_events`: E1 audit entries

```sql
CREATE TABLE verification_events (
    id          INTEGER     NOT NULL PRIMARY KEY AUTOINCREMENT,
    intent_id   VARCHAR(36) NOT NULL REFERENCES donation_verifications (intent_id),
    at          DATETIME    NOT NULL,
    actor       VARCHAR(10) NOT NULL,
    action      VARCHAR(40) NOT NULL,
    from_state  VARCHAR(20) NOT NULL,
    to_state    VARCHAR(20) NOT NULL,
    reason      VARCHAR(64),
    CONSTRAINT ck_ve_actor CHECK (actor IN ('verifier','clock','operator')),
    CONSTRAINT ck_ve_action CHECK (action IN ('verification.transition','verification.review_resolved'))
);
CREATE INDEX ix_ve_intent ON verification_events (intent_id, id);
```

These events are **not** written into the public, hash-chained `audit_events` (U3):
* That chain has a known fork race, which is E2.4's to fix.
* What the public sees of verification events is an E4 privacy decision.

These rows are internal, contain only codes and ids, and are never deleted.

### 3.4 `verification_operator_requests`: operator idempotency

```sql
CREATE TABLE verification_operator_requests (
    key_hash         VARCHAR(64) NOT NULL PRIMARY KEY,   -- sha256(idempotency key), lowercase hex
    intent_id        VARCHAR(36) NOT NULL REFERENCES donation_verifications (intent_id),
    accept           BOOLEAN     NOT NULL,
    expected_version INTEGER     NOT NULL,
    result_state     VARCHAR(20) NOT NULL,
    result_version   INTEGER     NOT NULL,
    outcome          VARCHAR(20) NOT NULL,
    reason           VARCHAR(64),
    created_at       DATETIME    NOT NULL,
    CONSTRAINT ck_vor_outcome CHECK (outcome = 'operator_resolved'),
    CONSTRAINT ck_vor_state CHECK (result_state IN ('confirmed','expired'))
);
CREATE INDEX ix_vor_created ON verification_operator_requests (created_at);
```

* **Only a hash of the key is stored.** The raw key is operator-chosen text, so it never reaches
  the database.
* **Replay is the same as E1's.** The same key with the same `(intent_id, accept,
  expected_version)` returns the stored `Outcome`. With different parameters it raises
  `IdempotencyConflict`. Both hold across restarts.
* **This table moves from E2.3 (design §9) into E2.2 (U4).** It is part of persisting a state
  transition: without it, replaying a request after a restart would answer `state_changed` or
  `not_in_review` instead of the stored outcome.

### 3.5 What E2.2 does not create

* `verification_output_claims` (E2.3).
* `chain_tip_observations` (E3/E4).
* Any column on `donation_intents`.
* The `ux_donation_intents_txid` and `ux_audit_prev_hash` indexes (E2.4).

---

## 4. Service-layer changes [recommendation]

### 4.1 A verification-only SQL engine

`app/db.py` gains `create_verification_engine(url, *, busy_timeout_ms=5000)`, which sets up:
* `NullPool` and `check_same_thread=False`;
* on connect: `isolation_level = None`, `PRAGMA foreign_keys = ON` and `busy_timeout`;
* a `begin` event that emits `BEGIN IMMEDIATE`.

It is a sibling of `migrations.migration_engine` (shared code is factored out) and is used **only**
by the verification store. The application engine and its transaction handling are not touched
(that is E2.4).

Effects:
* Every verification transaction takes the write lock first, so read-check-write inside it is
  atomic across threads and processes.
* The reader call is never inside a transaction (as in E1), so no lock is held while waiting up to
  10 s.
* Not depending on Python's `sqlite3` transaction default also removes the Python 3.16 change for
  this code.

### 4.2 `SqlVerificationStore` (new `services/verification/sql_store.py`)

* **`transaction()` yields a unit of work with the attribute surface the service already uses:**
  * `records` and `attempts`: mappings that load a row into the E1 dataclass on first access and
    remember its `row_revision`;
  * `audit.append`;
  * `idempotency`;
  * `claim` and `claimed_by_other`.
* **On normal exit it flushes and commits.**
  * New records are `INSERT`ed. Changed records are `UPDATE`d with `WHERE row_revision =
    :loaded`, and a rowcount of 0 raises `StoreConflict` and rolls everything back.
  * Attempts are inserted or updated.
  * Events and operator requests are inserted.
  * Then `COMMIT`.
* **On an exception it rolls back,** and none of the in-memory changes are kept.
* **SQL style.** It uses SQLAlchemy Core statements with explicit rowcount checks. ORM models exist
  for schema and metadata only. No `version_id_col`: SQLAlchemy would bump it on every flush,
  which would break E1's `version` semantics.
* **Read-only inspection properties** (`claims`, `audit`, `attempts`, `records`) return snapshots
  for tests and operations, so the E1 tests can assert against either store unchanged.
* **Errors.** `OperationalError` "locked" or "busy" becomes `VerificationBusy`
  (code `verification_busy`; the router already maps unknown codes to 503). A `StoreConflict`
  becomes `VerificationBusy` as well. With `BEGIN IMMEDIATE` it should be unreachable; if it fires,
  nothing has been changed.
* **Codes are checked before writing.** Every reason or review code written is checked against
  `REASON_CODES`, `SERVICE_CODES` and the review constants. An unknown code raises before any SQL
  is sent, so free text cannot be stored.

### 4.3 Claims stay out of E2.2: a seam (U1)

* **A `ClaimRegistry` protocol** (`claim`, `claimed_by_other`, `persistent`) is factored out of
  `InMemoryVerificationStore` with unchanged behaviour. `SqlVerificationStore` takes a registry
  argument.
* **E2.2 ships only `InMemoryClaimRegistry`.** It is not persistent and is used only in tests.
  Claims are staged during the transaction, published after `COMMIT` while holding the registry's
  own lock (taken after `BEGIN IMMEDIATE`, released after publishing), and discarded on rollback.
  So a claim never exists for a transaction that was rolled back, and the existing 8-thread claim
  race test holds.
* **The combination is unusable outside tests.**
  * `SqlVerificationStore.persistent` is `True` only when the registry is persistent (never in
    E2.2).
  * The constructor refuses a non-persistent registry unless `allow_volatile_claims=True` is
    passed explicitly.
  * Nothing in `app/` builds the store; `app.state.verification_service` stays `None`.
* **E2.3 adds `SqlClaimRegistry`,** which inserts into the claims table on the same connection and
  in the same transaction. Only then is a persistent store complete.
* **Alternative:** move the claims table into E2.2. That is simpler and has no temporary registry,
  but it is the E2.3 work you excluded.

### 4.4 Changes to `service.py`

1. **`store` is typed as a `VerificationStore` protocol.** Annotation only.
2. **Superseded attempts.** When `_gate` lets a new attempt start because the lease expired, the
   old attempt gets `superseded_at = now` (a new optional field on `Attempt`, also kept by the
   in-memory store). The reply that arrives later is still `stale_discarded` (E1 test unchanged).
3. **Q4: no operator acceptance without an output identity** [decision, provisional].
   `resolve_review(accept=True)` with `rec.seen_identity is None` raises `OutputIdentityRequired`
   (code `output_identity_required`) before any write. This applies to both stores, and no
   existing test does identity-less acceptance (brief §Q4).

   Accepting an identity the operator supplies needs claims and is therefore E2.3. **This is the
   one intentional rule change; please confirm it is wanted in E2.2 rather than E2.3 (U5).**
4. **Unchanged:** `decide`, `ALLOWED`, pacing, gates, triggers, the contract, schema pinning, the
   reader request, and whether a result counts as stale.

### 4.5 `intents.py`: `SqlIntentSource`

`created_height` is read from `donation_verifications` through a LEFT JOIN; it is `None` when the
intent has no row or the column is NULL. It stays read-only. A test-only helper,
`register_wallet_verified_intent(conn, intent_id, created_height)`, inserts the verification row.
It is the forerunner of the E4 creation path and is not exposed through any route.

### 4.6 Legacy interaction

* **`_expire_if_needed` skips intents whose `mode` is `testnet_wallet_verified`** (design §5.8,
  U7). A one-line guard: it changes nothing today because no such intents exist, and it stops the
  legacy path from changing verification state once they do.
* **No legacy projection.** E2.2 still never writes `donation_intents`
  (`status`/`confirmed_at`/`confirmation_method`). That stays an E4 decision, with Q2 (U9).

---

## 5. API changes

**None.**
* `routers/verification.py` is unchanged.
* Response shapes are unchanged.
* No new route; `test_only_one_new_route` still holds.
* Production keeps `verification_service = None` (503 `verification_unavailable`).
* The browser still cannot submit a result, state, tip or parameter.
* A store `VerificationBusy` surfaces as 503 through the existing mapping.

---

## 6. Retention (Q8, provisional) [recommendation; U6]

| Data | Rule |
|---|---|
| `verification_attempts`, outcome `applied` | Kept for the life of the database. |
| Other finished attempts | Deleted 90 days after `finished_at`, **only** when the intent is `confirmed` or `expired` and the attempt is not the record's `last_attempt_id`, `last_result_attempt_id` or `in_flight_attempt_id`. |
| Superseded, never-finished attempts | Same rule, counted from `superseded_at`. |
| `verification_operator_requests` | Deleted 30 days after `created_at`. A replay after that is treated as a new request, which the version check refuses (`state_changed`). **Superseded (§15.3): kept permanently; never pruned.** |
| `verification_events` | Never deleted. |
| `donation_verifications` | Never deleted. |

How it runs:
* **Explicitly, never automatically:** `python -m app.db_admin prune-verification` (dry run, counts
  only) and `… --confirm`, which makes a verified backup first, deletes in one `BEGIN IMMEDIATE`
  transaction, and prints counts, never contents.
* No scheduler and no startup job.
* Tests prove that applied, referenced and in-flight attempts are never deleted.

If you prefer the brief's "no deletion job until E2.5", E2.2 ships only the policy, the
`ix_va_finished` index and a read-only `prune-verification` dry run.

---

## 7. Migration design [recommendation]

* **`backend/migrations/versions/0002_verification_state.py`.** Hand-written `op.create_table` and
  `op.create_index` calls (partial indexes through `sqlite_where`), plus the immutability trigger
  through `op.execute`. No batch operations are needed, because only new tables are created. It
  runs inside E2.1's single `BEGIN IMMEDIATE` transaction with `foreign_key_check` after the step.
* **The models must reproduce the migration byte for byte.** `app/models.py` gains the four models
  with **identical** DDL output, including named CHECK constraints in the same order and the
  partial indexes. Two existing tests enforce it:
  * `test_fresh_migration_schema_equals_create_all` compares `sqlite_master` text;
  * `test_compare_metadata_reports_no_drift`.

  The trigger is not model metadata. The snapshot comparison covers it because it lists every
  `sqlite_master` object; the plan is to declare the trigger in the models with a DDL event, so
  that `create_all` emits it too.
* **Freezing.** Once approved, each new table's DDL SHA-256 is added to a `FROZEN_0002_DDL` map in
  the tests. The baseline hashes are unchanged.
* **Downgrade.** It refuses if any of the four tables has a row (`RuntimeError`: restore a backup
  instead). Otherwise it drops the trigger, the indexes and the tables in reverse order. Lossless
  by construction.
* **New `db_admin downgrade --to <revision> --confirm`.** Backup first, then one transaction, then a
  check of the version and schema. It refuses a target that isn't an ancestor of the current
  revision, and it refuses `0001_baseline → base`. Without it, rolling the code back to `e149bfc`
  after an upgrade means restoring a backup (§2.4.2, U8).
* **Startup is unchanged.**
  * A fresh database is created straight at `0002`.
  * A database at `0001` is refused with `database_behind`: run `db_admin upgrade --confirm`.
  * An unadopted database is refused with `database_not_adopted`.

  `E2_OPERATIONS.md` gains the `0001 → 0002` step and the downgrade procedure. **Nothing is run
  against the demo database.**

---

## 8. Implementation phases (each step ends with the full suite green)

| Step | Content |
|---|---|
| 1 | `UTCDateTime` type and the four models; `0002` migration and downgrade; head-dependent fixture adjustments in `test_migrations.py` (§8.6); new migration tests. |
| 2 | `create_verification_engine`; `ClaimRegistry` and `InMemoryClaimRegistry`; `SqlVerificationStore` (unit of work, CAS, inspection, error mapping, code checks). |
| 3 | `service.py` protocol, `superseded_at`, Q4 refusal (if confirmed); `SqlIntentSource.created_height`; test helper for registering intents. |
| 4 | Parametrise the E1 service tests over both stores (fixture change only); persistence, restart, concurrency and crash tests. |
| 5 | `_expire_if_needed` guard; `db_admin downgrade` and `prune-verification`; retention tests. |
| 6 | Docs: E1 doc §9/§11, `E2_OPERATIONS.md`, as-built notes here. Fault-injection pass on a scratch copy. |

### 8.6 Existing tests that must change, and why

Each change is mechanical and keeps its assertion's meaning. Nothing is weakened or deleted.

| Test (`test_migrations.py`) | Change |
|---|---|
| `test_head_is_baseline_and_single` | Becomes "single head, equal to `0002_verification_state`; known revisions are exactly {0001, 0002}". |
| `test_fresh_database_is_versioned_at_head`, `test_app_starts_and_seeds_on_fresh_database` | `== [head]` instead of `== [BASELINE]`. |
| `test_baseline_cannot_be_downgraded` | Downgrade to `base` from `0002` still fails as a whole and leaves `[head]` with 12 tables. A new test checks that `0002 → 0001` works on empty tables. |
| Test-only revisions (`0002_test_*`) and `_adopted_synthetic` | Renamed `9xxx_test_*`, `down_revision` set to the computed head; expected versions follow. |
| `test_admin_upgrade_applies_pending_revision_after_backup` | The no-op revision chains from head; the backup glob uses the head label. |

`test_verification_service.py`: the `env` fixture is parametrised over `memory` and `sql`. Tests
that construct `InMemoryVerificationStore()` themselves stay memory-only. No assertion changes.

---

## 9. Acceptance criteria

**Schema and migrations**
* **AC1.** A fresh database migrates to `0002_verification_state`, and its schema equals
  `create_all` exactly, including CHECKs, partial indexes and the trigger.
  `compare_metadata` reports no drift.
* **AC2.** A synthetic database at `0001` with rows upgrades to `0002` with every existing row and
  the baseline DDL hashes unchanged. Downgrading to `0001` on empty new tables restores the
  baseline schema exactly. Downgrading with rows present is refused and changes nothing.
* **AC3.** Startup creates new databases at `0002`, refuses a `0001` database (`database_behind`)
  and an unadopted one (`database_not_adopted`) without writing to them, and never upgrades.
* **AC4.** Each CHECK, the trigger, `ux_va_running` and each foreign key rejects a direct invalid
  `INSERT`/`UPDATE` in a test.

**Behaviour**
* **AC5.** All E1 service tests pass against both stores. All 19 API tests and 165 contract tests
  pass unchanged.
* **AC6.** After a new store and a new engine are built on the same file (a restart), the state,
  `version`, `seen_*`, pacing, the in-flight lease, attempts, events and idempotency replays are
  identical.
* **AC7.** Operator CAS: a stale `expected_version` raises `VersionConflict`. An internal
  `row_revision` mismatch raises `VerificationBusy` and changes nothing.
* **AC8.** Duplicates: 10 concurrent rechecks (threads, separate connections) give one reader call
  and one running attempt; the others are `in_progress`. A direct second running-attempt insert
  fails on `ux_va_running`.
* **AC9.** Stale results: each of the three E1 stale cases is discarded with the SQL store,
  including after a simulated restart between the two transactions.
* **AC10.** Invalid transitions raise `InvalidTransition` before any SQL is sent; nothing is
  written.
* **AC11.** A failure inside the second transaction (an exception injected after the attempt
  update) rolls back the attempt, record, event and staged claim; the next check proceeds normally.
* **AC12.** Crash recovery: an attempt left running by a killed process (simulated by abandoning
  the transaction-1 state) returns `in_progress` until the lease expires. Then a new attempt starts
  and the old one is marked superseded. A late reply is `stale_discarded`.
* **AC13.** Busy: another connection holding `BEGIN IMMEDIATE` makes recheck raise
  `VerificationBusy` (503) after the timeout, with no partial rows.
* **AC14.** If confirmed, Q4: identity-less acceptance raises `output_identity_required` on both
  stores, and state, `version` and idempotency rows are unchanged.
* **AC15.** Retention: dry run deletes nothing; `--confirm` deletes only rows the §6 rule allows,
  after a verified backup. Applied, referenced and in-flight attempts survive; counts are printed,
  never contents.

**Isolation and safety**
* **AC16.** `donation_intents` is unchanged by every verification operation (row compared before
  and after). `_expire_if_needed` leaves a wallet-verified intent alone.
* **AC17.** `SqlVerificationStore` refuses a volatile claim registry without
  `allow_volatile_claims=True`; `persistent` is `False`; nothing under `app/` constructs the store.
* **AC18.** No new route; the flag still defaults off; production service is still `None`.
* **AC19.** Every test uses temporary synthetic databases. The demo-database guard and fingerprint
  check pass, and the demo database's SHA-256 and mtime are unchanged.
* **AC20.** Full backend suite, frontend tests and build, `pip check`, `git diff --check` and the
  secrets scan are clean. No new dependency is added.

---

## 10. Test plan

New files:
* `tests/test_verification_sql_store.py` (store, schema rules, CAS, errors);
* `tests/test_verification_persistence.py` (restart, concurrency, crash, retention);

plus additions to `test_migrations.py` and `test_verification_api.py`. Every test uses
`tmp_path` file databases; `:memory:` is unsuitable because threads need separate connections to
one file.

| Area | Tests |
|---|---|
| Fresh migration | Head `0002`; `create_all` equality; `compare_metadata`; frozen 0002 hashes; idempotent `ensure_schema`. |
| Upgrade/downgrade | Populated `0001` → `0002` data preserved; downgrade on empty tables; downgrade with rows refused; `db_admin downgrade` dry run, confirm, refusal cases, backup. |
| Creation and retrieval | Lazy record creation; registered intent with `created_height`; `SqlIntentSource` join; round trip of every record and attempt field (aware UTC, microseconds). |
| Restart recovery | Build a store, apply results, dispose the engine, build a new one: everything in AC6 is equal; idempotent replay after restart; in-flight lease survives a restart. |
| Version conflicts | Operator stale version; `row_revision` mismatch through a direct `UPDATE` between load and flush (hook in the unit of work) → `VerificationBusy`, nothing written. |
| Duplicate attempts | 10-thread recheck; direct `ux_va_running` violation; supersede after lease; idempotency key replay, conflict, and two concurrent first uses (one row). |
| Stale results | The three E1 cases on SQL; a late reply to a superseded attempt; a result older than `last_result_at` after restart. |
| Invalid transitions | The full `ALLOWED` table against SQL (reuses the E1 parametrised test); a direct invalid-state `UPDATE` refused by `ck_dv_state`. |
| Concurrent updates | Threads mixing operator resolve and rechecks: exactly one state change per version, events in `version` order; 8-thread claim race (registry seam); a legacy write (`operator_confirm` on another intent) concurrent with a verification write both succeed. |
| Failed transactions | Exceptions injected in flush (after the record update, before the event insert) → full rollback; busy timeout → `VerificationBusy`, no partial rows; process-kill simulation for transaction 1. |
| Retention | Each §6 row kept or deleted as specified; dry run changes nothing; counts only in output; backup made before deleting. |
| E1 regression | The whole E1 suite unchanged on the memory store; service suite on the SQL store; API flag, 503/422/401/404/409, and `legacy_status` unchanged; `donation_intents` untouched. |
| Safety | Guard self-test; demo-database fingerprint unchanged; no 64-hex string in any event `reason`; `SqlVerificationStore` refuses a volatile registry by default. |

Fault injection, run on a scratch copy as in E2.1, expected to be caught:
* CAS removed;
* `BEGIN IMMEDIATE` removed;
* `ux_va_running` dropped;
* stale check skipped;
* superseded marking skipped;
* idempotency not persisted;
* reason-code check removed;
* Q4 guard removed;
* retention deleting applied rows;
* `_expire_if_needed` guard removed;
* downgrade allowed with rows present.

---

## 11. Risks and unresolved decisions

### 11.1 Decisions needed (recommendation first)

| # | Question | Recommendation |
|---|---|---|
| U1 | How are claims handled in E2.2, given that claims are excluded? | Claim-registry seam with a test-only in-memory registry, unusable in production (§4.3). Alternative: pull the claims table forward from E2.3. |
| U2 | `created_height` and the tip provenance | Nullable `created_height` with an immutability trigger; `chain_tip_observations` and `tip_observation_id` come with the creation path (E3/E4). Deviates from design §4.3. |
| U3 | Where verification events go | A separate internal `verification_events` table, not the public hash chain, until E2.4 fixes the chain race and E4 decides what is public. Deviates from design §5.3. |
| U4 | Operator idempotency keys | In E2.2, not E2.3 as in design §9; store only the SHA-256 of the key. |
| U5 | Q4 refusal (provisional decision) | Implement the refusal in E2.2 on both stores; the operator-supplied identity follows in E2.3. |
| U6 | Retention implementation | Explicit `prune-verification` command (dry run default, backup first), no scheduler. Alternative: policy and dry run only, deletion in E2.5 (the brief's position). 90/30-day values from Q8 (provisional). |
| U7 | `_expire_if_needed` guard | Include in E2.2 (one-line, no current effect). |
| U8 | Rollback path | Add `db_admin downgrade` in E2.2. |
| U9 | Legacy projection | Not in E2.2; E4, with Q2. |

### 11.2 Risks

* **The unit of work could drift from E1 semantics.** The service is reused unchanged and the full
  E1 suite runs against both stores, but the in-memory store mutates live objects while the SQL
  store persists at commit. A test could pass on one and fail on the other. That is the purpose of
  running both.
* **Models and migration must produce byte-identical DDL.** Hand-written migrations and models can
  diverge in constraint order or quoting; the existing equality test catches it, but iterating
  costs time.
* **SQLite serialises writers.** With `BEGIN IMMEDIATE`, verification writes serialise against each
  other and wait for legacy writers. Legacy transactions under the deferred mode can get
  `SQLITE_BUSY` without the busy handler when SQLite detects a lock-upgrade deadlock. Today legacy
  routes start their transaction at the first DML, so they hold no read lock first. This is the
  reason for the concurrent legacy-plus-verification test [assumption, proven by that test]. Fully
  resolved by E2.4.
* **The temporary claim registry could be mistaken for a production store.** Mitigated by the
  constructor refusal, `persistent = False`, no wiring in `app/`, and a test for each.
* **Timestamps.** Naive datetimes are refused at the type level; sub-microsecond ordering is not
  representable. That is acceptable because contract v1 timestamps have microsecond resolution.
* **Test runtime** roughly doubles for the service suite (file-backed SQLite). Estimated under 30 s
  [assumption].
* **Deploying E2.2 makes every adopted database `database_behind` until upgraded,** by design. The
  operations doc must say so prominently.
* **Multiple processes.** SQL state is correct across processes; the E2.2 in-memory registry is
  not, which is one more reason E2.2 alone is never enabled.
* **No production writer until E3/E4.** E2.2 makes state durable but adds no real verification;
  the reader is still `FakeReader`.

---

## 12. Security and privacy

* **No new route and no new response field.** The browser still cannot submit a status, result,
  tip, height or parameter. Only the service changes state; the flag still defaults off; production
  is still unwired.
* **Stored per attempt:** txid, output pool and index, mined height, confirmations, schema
  fingerprint, timestamps, codes. These are internal tables with no API that reads them.
* **Never stored:** memo text, reference, receipt token, amounts beyond the existing intent row,
  wallet paths, account ids, keys, viewing keys, seed phrases, IPs, user agents. No column exists
  for any of them. Codes are checked against the registries before writing, so free text cannot
  enter `reason` or `review_reason`.
* **Idempotency keys** are stored as SHA-256 hashes only.
* **Errors and `db_admin` output** name databases by file name and print counts, never row
  contents or txids.
* **Backups** now include verification tables containing txids. Same handling as the database
  (git-ignored folder; not copied elsewhere), and `E2_OPERATIONS.md` says so.
* **Synthetic data only.** Tests use `SYNTHETIC_TXID` and similar synthetic values. The demo-DB
  guard from E2.1 stays session-wide.
* **Unchanged:** the single-server trust limitation (design §6.3), the in-database audit chain
  (tamper-evident against naive edits only, not immutable), and the legacy txid exposures (Q1/Q5 ii,
  a separate change).

---

## 13. Rollback strategy

1. **Before upgrade:** `db_admin upgrade --confirm` already takes a verified backup labelled
   `pre-upgrade-0001_baseline`.
2. **Code rollback with empty verification tables** (the expected case, since nothing in
   production writes them): `db_admin downgrade --to 0001_baseline --confirm` (backup first, then
   drops the four tables), then check out `e149bfc`. That code starts normally.
3. **Code rollback with verification rows present:** downgrade refuses. Either keep E2.2 code, or
   restore the pre-upgrade backup (`E2_OPERATIONS.md` §6), losing the verification rows, which are
   synthetic in this phase.
4. **Source rollback:** E2.2 lands as its own commit(s) and is reverted with `git revert`. The E1
   memory store remains and is unaffected.

---

## 14. Exact files expected to change

**New**
* `backend/migrations/versions/0002_verification_state.py`
* `backend/app/services/verification/sql_store.py`
* `backend/app/services/verification/claims.py` (`ClaimRegistry`, `InMemoryClaimRegistry`)
* `backend/tests/test_verification_sql_store.py`
* `backend/tests/test_verification_persistence.py`

**Modified**

| File | Change |
|---|---|
| `backend/app/models.py` | Four new models and the `UTCDateTime` type (or `app/db_types.py`, if preferred). |
| `backend/app/db.py` | `create_verification_engine`; shared engine-setup helper. |
| `backend/app/migrations.py` | Factor out the shared engine helper; downgrade and prune support. |
| `backend/app/db_admin.py` | `downgrade`, `prune-verification`. |
| `backend/app/services/verification/store.py` | `Attempt.superseded_at`; protocol; claims via `InMemoryClaimRegistry` (same behaviour). |
| `backend/app/services/verification/service.py` | Protocol type, superseded marking, Q4 refusal, busy mapping. |
| `backend/app/services/verification/intents.py` | `SqlIntentSource.created_height`; test registration helper. |
| `backend/app/routers/donations.py` | `_expire_if_needed` wallet-verified guard (one condition). |
| `backend/tests/test_verification_service.py` | `env` fixture parametrised over both stores; new Q4 test. |
| `backend/tests/test_verification_api.py` | Added SQL-store variant of the legacy-untouched test; existing tests unchanged. |
| `backend/tests/test_migrations.py` | §8.6 head-tracking adjustments; 0002 tests; frozen 0002 hashes. |
| `docs/architecture/E1_VERIFICATION_SERVICE.md` | §9/§11 updated. |
| `docs/architecture/E2_OPERATIONS.md` | 0001→0002 upgrade, downgrade, prune, backups contain txids. |
| `docs/architecture/E2_2_IMPLEMENTATION_PLAN.md` | As-built notes. |

**Not changed:**
* `routers/verification.py`, `contract.py`, `state.py`, `reader.py`;
* `migrations/env.py`, `0001_baseline.py`;
* `requirements.txt` (no new dependency);
* the frontend;
* the demo database.

---

## 15. As-built notes (E2.2 Steps 1–6)

Everything here was tested only with temporary synthetic SQLite databases, a fake reader and
synthetic intents. No real wallet, key, address, transaction, verifier or network was used, and no
real-Zcash behaviour is claimed.

### 15.1 Implemented and tested

| Area | Where | Notes |
|---|---|---|
| Migration `0002_verification_state` | `migrations/versions/0002_verification_state.py`, `models.py` | four tables, CHECK constraints, partial unique index on running attempts, `created_height` immutability trigger; `downgrade()` re-counts rows in the transaction and raises if any exist |
| Verification-only engine | `db.py` | `BEGIN IMMEDIATE`, FK on, busy timeout |
| SQL store | `services/verification/sql_store.py` | `row_revision` compare-and-set, validation before writes, typed busy/unavailable errors, claims published only after COMMIT |
| Claim seam | `services/verification/claims.py` | `ClaimRegistry` protocol; `InMemoryClaimRegistry` test-only |
| Idempotency keys | `services/verification/idempotency.py` | exact `token_urlsafe(32)` format plus heuristics; SHA-256 stored |
| Service guards | `services/verification/service.py` | `OutputIdentityRequired`, `OutputClaimsUnavailable`, `IdempotencyKeyInvalid`, `VerificationBusy`, `VerificationStoreUnavailable`; all checked before writes |
| `created_height` read | `services/verification/intents.py` | LEFT JOIN on `donation_verifications`; 10-block margin applied once at registration; registration helper is test-only |
| Legacy expiry guard | `routers/donations.py` | wallet-verified intents skipped; conditional `UPDATE`, audit only when a row changed |
| API error mapping | `routers/verification.py` | 503 busy/unavailable, 409 claims/identity, 422 key |
| Downgrade | `migrations.py`, `db_admin.py` | `E2_OPERATIONS.md` §8 |
| Prune | `services/verification/retention.py`, `db_admin.py` | `E2_OPERATIONS.md` §9 |
| Whole-flow reliability | `tests/test_verification_whole_flow.py` | restart, crash before/after commit, lost replies, cross-process races and stale replies, atomicity per statement, locked and unavailable databases |

### 15.2 Test-only, mocked or unavailable

* **Test-only:** `InMemoryClaimRegistry` (and `allow_volatile_claims=True`);
  `register_wallet_verified_intent`; `SqlBackedIntents` and the other fixtures in
  `tests/verification_sql.py`.
* **Mocked:** the reader (`FakeReader`), the chain tip, and every txid (synthetic constants).
* **Unavailable:** persistent claims; operator acceptance on the SQL store; a verification service
  wired into `create_app`; recording `created_height` at intent creation; any API path that creates
  a wallet-verified intent; PostgreSQL.

### 15.3 Differences from §1–§14

| Plan | As built | Why |
|---|---|---|
| §6: delete operator requests after 30 days | **never deleted**; prune touches only `verification_attempts` | Step 5 instruction: never delete operator idempotency records. Stricter, so no safeguard is weakened. |
| §6: prune dry run prints counts only | prints attempt ids (never intent ids or references) and a selection digest; `--confirm` needs the exact digest; selection recomputed before backup and again inside the transaction | Step 5 instruction (exact deterministic selection with digest confirmation) |
| §3.4: key "at least 32 characters" | exactly the `token_urlsafe(32)` format, plus non-randomness heuristics | Step 3 instruction |
| §3.1 / §4.5: `created_height` read through the intent source | stored in `donation_verifications`, LEFT JOINed by `SqlIntentSource`; non-int or out-of-range values are `intent_created_height_unusable` (service code; the verifier's `intent_created_height_invalid` is a different code) | Step 4: no column added to `donation_intents`; avoid a code collision |
| §13: downgrade drops the tables | drops them only when all are empty and the schema matches the revision exactly; there is no force option | Clarification 2 |
| — | `verification_store_unavailable` (503) for a database that cannot be opened or read | whole-flow tests found that a missing or non-database file surfaced as a raw SQLAlchemy error |
| §14: `tests/test_verification_persistence.py` | `tests/test_verification_whole_flow.py`, `test_verification_intents.py`, `test_legacy_expiry.py`, `test_verification_idempotency.py`, `test_db_admin_e22.py`, helper `tests/verification_sql.py` | split by subject |
| §14: `routers/verification.py` not changed | error-code mapping added | new typed errors need HTTP statuses |

### 15.4 Known gaps and risks

* **Claims are volatile, so output exclusivity is not guaranteed.** The test-only in-memory registry
  is lost at every restart and is separate for every store instance, while verification state is
  persistent and shared. Exclusivity therefore cannot be guaranteed for **automatic confirmation**,
  for **operator acceptance**, or between **independent workers** with separate registries (even
  without a restart). The strict `xfail(raises=AssertionError)` test
  `test_one_output_cannot_confirm_a_second_intent_after_restart` shows the restart case for automatic
  confirmation: the same synthetic output confirms a second intent. The independent-workers case is
  not tested. Mitigation in E2.2: production construction refuses the registry, operator acceptance
  is disabled on the SQL store, and no verification service is wired into the application.
* **Crash and restart coverage is in-process:** logical restarts, exceptions raised at chosen
  points, and threads with separate store instances. OS-level process termination, independent OS
  processes, power loss and full-disk behaviour are not tested (`E2_OPERATIONS.md` §10).
* **Backups are sensitive:** they contain txids, output indexes and key hashes, including rows a
  later prune deleted.
* **Downgrade is schema-only** and possible only while the E2.2 tables are empty.
* **Not tested:** power loss, disk-full, filesystem corruption, multiple machines sharing one SQLite
  file, PostgreSQL.
* **The legacy engine** (non-verification writes) is unchanged until E2.4.

### 15.5 Required in E2.3

See `E1_VERIFICATION_SERVICE.md` §12.7: a persistent `UNIQUE (txid, output_pool, output_index)`
claim table written in the same transaction as the state change, its migration and downgrade rules,
then enabling `supports_operator_acceptance` on the SQL store. Its acceptance criteria: persistent
atomic claims protect automatic confirmation and operator acceptance; concurrent workers never
confirm the same output for different intents; restart tests verify cross-intent exclusivity (the
strict expected-failure test passes without `xfail`). E2.3 is not started.
