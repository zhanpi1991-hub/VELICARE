# E2 database and persistence design (Phase E2-A)

Status: **design only**. Nothing in this document is implemented. No migration tool is installed,
no schema has changed and no application code was modified in E2-A.

Baseline inspected: VEILCARE `f4512fd` (E1 `c2d40ee` + E1.1 docs), harness `ef970c4` (contract v1).
Environment inspected: Python 3.15.2, SQLAlchemy 2.1.10, SQLite 3.53.4, FastAPI 0.168.0. No
migration library and no PostgreSQL driver are installed.

Evidence tags, used on every finding:

* **[verified]** current behaviour, read in the code at the stated path (and, where stated,
  confirmed with a read-only query or an in-memory SQLite check);
* **[proposal]** future behaviour this document recommends; not built;
* **[assumption]** unresolved; must be confirmed before or during the phase that depends on it.

Related documents: `IRONWOOD_INTEGRATION_DESIGN.md` (2B-1D design, reviewed in E1.1),
`E1_VERIFICATION_SERVICE.md` (what E1 built), harness `VERIFIER_RESULT_CONTRACT.md` (contract v1).

---

## 1. Executive summary

E2 replaces E1's in-memory verification store with durable, database-enforced state, and fixes
four existing race conditions in the legacy donation and audit paths, plus a fifth of the same kind
in credential presentation (§7). It still connects no wallet
and verifies no real payment.

Key decisions proposed here:

1. **Migration tool: Alembic** (new dependency, needs approval), with hand-written migrations,
   SQLite batch mode, a baseline revision equal to today's schema, and startup that **refuses** to
   run against a database that is not at the expected revision. Fallback if the dependency is not
   approved: a small custom runner (§3.4).
2. **Verification state lives in new tables, not in new `donation_intents` columns.** The legacy
   table gets no new columns. A 1:1 `donation_verifications` table holds state, version and
   provenance; `verification_attempts` holds history; `verification_output_claims` holds output
   identities with a **NOT NULL composite primary key** `(txid, output_pool, output_index)`, so
   uniqueness is enforced identically by SQLite and PostgreSQL without nullable-column caveats.
3. **Every state change is one compare-and-set `UPDATE … WHERE version = :expected`** inside a short
   write transaction that also inserts the claim, the attempt outcome and the audit event. On SQLite
   that transaction starts with `BEGIN IMMEDIATE`.
4. **`created_height` comes only from a backend-recorded chain-tip observation**, stored in its own
   table with source identifier and observation time, and rejected when stale or malformed. It is a
   single-source observation, not independent chain verification.
5. **Legacy races are fixed with conditional updates and unique indexes**, not with prior SELECTs:
   `UNIQUE` on legacy `donation_intents.txid`, `UNIQUE` on `audit_events.prev_hash`, and status
   guards in the `UPDATE` itself.
6. **Transaction IDs on the wallet-verified path are private by default**: never in public API
   responses, never in public audit detail. The existing legacy txid exposures (unauthenticated intent
   endpoint, public audit log, frontend display) are documented for separate handling (§2.3, §8.2).

---

## 2. Current-state findings

### 2.1 Engine, sessions and transactions [verified]

* `app/db.py::init_engine` calls `create_engine(url, connect_args={"check_same_thread": False})`
  for SQLite. No pragmas are set: **foreign keys are not enforced** on SQLite (`PRAGMA foreign_keys`
  defaults to off), no busy timeout beyond the `sqlite3` driver default (5 s), journal mode is the
  file's own (`delete` on the demo database, read-only check).
* Sessions: `sessionmaker(autoflush=False, expire_on_commit=False)`; one session per request via
  `get_db`. Each route mutates ORM objects then calls `db.commit()` once.
* **Python 3.15's `sqlite3` still uses legacy transaction control** (SQLAlchemy 2.1 docs, SQLite
  dialect, "Legacy Transaction Mode"): the driver emits `BEGIN` only before the first DML statement.
  `SELECT`s issued before that run **outside any transaction**. Consequence: every "read, check, then
  write" sequence in the routes reads committed but *non-repeatable* data, and the check and
  the write are not atomic. The SQLAlchemy docs state legacy mode will stop being the default in
  Python 3.16; E2 must not depend on either default (§5.1).
* `autoflush=False` means ORM attribute changes are only sent at `flush()`/`commit()`. In the
  routes, the audit `SELECT` of the last hash runs **before** the intent `UPDATE` is flushed.

### 2.2 Schema management [verified]

* `app/main.py` lifespan runs `Base.metadata.create_all(engine)` on every start, then `seed()`.
  There is no migration tool, no version table, and `PRAGMA user_version` is 0 on the demo database.
* `create_all` only creates missing tables; it never alters existing ones. Adding a column to a model
  would silently not appear in an existing database.
* Demo database `backend/.data/veilcare.db` (read-only inspection): the 7 tables in `models.py`, one
  simulated confirmed intent, no non-null `txid`. `donation_intents` has `UNIQUE(reference)` only.
* `.env.example` mentions `postgresql+psycopg://…` as an option, but no PostgreSQL driver is
  installed and no test runs against PostgreSQL. **PostgreSQL support is untested today.**

### 2.3 Donation intents [verified]

* `models.DonationIntent`: `status` ∈ `awaiting_payment | confirmed | expired`; `mode` ∈
  `simulated | testnet_manual`; `txid String(64)` nullable and **not unique**; `confirmation_method`
  ∈ `simulation | operator_attested`.
* Public exposure of `txid`:
  * `GET /api/donations/intents/{id}` (`get_intent`) is **unauthenticated** and returns `txid`
    (`_out`). The intent id is a UUIDv4 known to the donor's browser.
  * `POST /api/receipts/verify` returns `txid` to anyone holding the receipt token.
  * `GET /api/audit/events` is public and `donation.testnet_confirmed` carries `detail="txid=…"`.
  * The frontend shows a shortened txid on `Donate.tsx` and `Transparency.tsx`.
* Expiry is lazy: `_expire_if_needed` (called from `get_intent`, `simulate_confirmation`,
  `verify_receipt`) sets `expired`, writes an audit event and commits. It applies to **any** mode,
  so after E2 it would also expire `testnet_wallet_verified` intents behind the verification
  service's back unless guarded (§7, E2.2).
* Progress aggregates (`campaigns.campaign_progress`) sum `status='confirmed'` rows grouped by
  `mode` and read only the `testnet_manual` and `simulated` keys; a third mode is currently ignored.
  `impact_summary` counts intents by `status` across all modes.

### 2.4 E1 verification service [verified]

* `services/verification/store.py::InMemoryVerificationStore` (`persistent = False`): records,
  attempts, claims (`identity → intent_id`), audit entries and idempotency keys, serialised by one
  `RLock`. This lock is the stand-in for the database guarantees E2 must provide.
* `service.py::recheck`: gate and attempt creation under the lock; the reader call outside it; result
  application under the lock with a stale check (attempt still in flight, `version == base_version`,
  `verified_at` not older than the last applied result). `version` is bumped on every applied result,
  including `no_change`.
* Claims are never released. An intent can end up holding more than one claim (for example an
  identity claimed at confirmation and a different one accepted by an operator after review).
* `resolve_review(accept=True)` with no `seen_identity` (review reached from `pending_payment_missing`,
  for example) confirms **without any output claim**: an operator attestation, as in the legacy flow.
  E2 must decide whether that stays allowed (open question Q4).
* No E1 code path writes `donation_intents`; no API path can create `testnet_wallet_verified` intents.

### 2.5 Contract v1 shape rules [verified, `contract.py::parse_result_dict`]

| Status | txid | output_pool / output_index | mined_height | confirmations | schema_version |
|---|---|---|---|---|---|
| `confirmed` | required | required (pool = Ironwood) | required | required, ≥ 1 | required |
| `pending` (`unmined`) | required | required | null | null | required |
| `pending` (mined) | required | required | required | required | required |
| `not_found` | null | null | null | null | required |
| `rejected` (`multiple_outputs_carry_reference`) | null | null | null | null | required |
| `rejected` (other) | required | required | optional | null | required |
| `error` | optional | optional (together) | optional | null | optional |

The contract has no attempt id, no wallet scanned height, no tip height and no verifier version.

---

## 3. Migration strategy

### 3.1 Comparison

| Criterion | Alembic | Explicit versioned SQL files | Minimal custom runner |
|---|---|---|---|
| SQLite compatibility | Good, with `render_as_batch=True` for constraint changes (SQLite cannot `ALTER` constraints; batch mode copies the table). Needs the begin/connect event hooks (§5.1) for transactional DDL under legacy transaction control. | Good, but every non-trivial change is a hand-written table copy. | Same as SQL files; the runner must handle transactional DDL itself. |
| PostgreSQL compatibility | Good: same revision scripts, dialect differences handled by the operations API; dialect branches where needed. | Needs **two** script sets or a lowest-common-denominator dialect; divergence risk. | Python migrations can branch on dialect; we own the correctness. |
| Upgrade | `alembic upgrade head`; revision graph; version table `alembic_version`. | Ordered files + a version table we must design. | We design ordering, locking, version table. |
| Rollback | `downgrade` functions per revision; must be written and tested by hand. | Separate down scripts, untooled. | We write down functions and their runner. |
| Transaction safety | One transaction per migration (`transaction_per_migration`); PostgreSQL DDL is transactional; SQLite DDL is transactional **only if `BEGIN` is actually emitted** (§5.1). | Depends on how files are executed; `executescript` in `sqlite3` commits implicitly. | Ours to get right. |
| Testing complexity | Medium: upgrade/downgrade tests on a temp DB; `compare_metadata` to check models = migrations. | Medium–high: no tooling to diff schema against models. | High: the runner itself needs tests. |
| Operational risk | Well-known tool; main risk is trusting autogenerate (we will not) and the `create_all` interaction (§3.3). | Human error in hand-ordering; no lock against concurrent runs. | Bugs in our own runner on the one path that can destroy data. |
| Maintainability | Standard, documented, recognised by contributors. | Simple to read, grows awkward with two dialects. | Small but bespoke; knowledge concentrated. |
| New dependency | Yes (`alembic`, which pulls `Mako`). | No. | No. |

### 3.2 Recommendation [proposal]

**Alembic**, pending your approval of the dependency (pin exact versions; record hashes in the
lock/requirements file). Reasons: the only path in this project that can lose data deserves the
best-tested tool; SQLite batch mode solves the constraint-change problem we will hit (adding a
`CHECK` to the existing `donation_intents` table, §7.2); one set
of scripts covers SQLite and PostgreSQL; downgrade and schema comparison are built in.

Rules for its use:

* Hand-written revisions only. Autogenerate may be used to *check* drift, never to author.
* `render_as_batch=True` on SQLite; `transaction_per_migration=True`.
* Revision `0001_baseline` = exactly the 7 tables `create_all` makes today (empty `upgrade` for an
  existing database, full DDL for a fresh one).
* Each revision ships with a downgrade that drops only what it added, plus a test (§9, E2.5).

### 3.3 Startup and `create_all` [proposal]

`create_all` and migrations cannot both own the schema. Proposed behaviour:

* **Fresh, empty database** (no tables): run migrations to head (equivalent to `create_all`), then
  seed. Tests keep using fresh temporary databases, so the existing 16 tests are unaffected.
* **Existing database without `alembic_version`** (today's demo DB): refuse to start with a clear
  message. An explicit command (`python -m app.db_admin adopt-baseline`) compares the live schema to
  `0001_baseline` (tables, columns, indexes), stamps `0001` only if they match exactly, and refuses
  otherwise. Never stamp blindly.
* **Database behind head**: refuse to start; the operator runs `upgrade` explicitly after a backup.
  No automatic migration at application startup (a web process should not hold DDL rights in a real
  deployment). A development opt-in (`VEILCARE_AUTO_MIGRATE=true`, default false) may be added for
  local convenience.
* **Database ahead of head** (rolled-back code): refuse to start.

### 3.4 Fallback if Alembic is not approved [proposal]

A runner of roughly 150 lines: `schema_migrations(version TEXT PRIMARY KEY, applied_at)`, ordered
Python migration functions using SQLAlchemy Core with dialect branches, each run in one transaction
that also inserts its version row (so a crash leaves either nothing or everything), an exclusive
lock (`BEGIN IMMEDIATE` on SQLite, `pg_advisory_xact_lock` on PostgreSQL) against concurrent runs,
and its own unit tests. Same startup rules as §3.3.

---

## 4. Proposed schema [proposal]

### 4.1 Where each candidate field belongs

| Candidate field | Decision | Where | Why |
|---|---|---|---|
| verification status | required | `donation_verifications.state` | Keeps the legacy `status` column and its 3-value meaning untouched; legacy modes have no row. |
| record version | required | `donation_verifications.version` | CAS happens on the verification row; legacy writers never touch it (§5). |
| created block height | required | `donation_verifications.created_height` | Fact captured at intent creation; needed by every reader request. |
| chain-tip observation timestamp | required, **not on the intent** | `chain_tip_observations.observed_at` (referenced) | One observation serves many intents; avoids duplicating provenance. |
| chain-tip source identifier | required, **not on the intent** | `chain_tip_observations.source_id` | Same. |
| claimed transaction id | required, **not on the intent** | `verification_output_claims.txid` | Writing it to `donation_intents.txid` would publish it through `get_intent` (§2.3). |
| claimed output pool / index | required, **not on the intent** | `verification_output_claims` | NOT NULL composite key; no nullable-uniqueness caveats. |

**`donation_intents` gets no new columns.** The only change to that table is a new allowed `mode`
value (`testnet_wallet_verified`, application-level, and no API creates it until E4) and the unique
index on `txid` (§7.2). For wallet-verified intents the verification transaction also maintains the
legacy projection (`status`, `confirmed_at`, `confirmation_method`; never `txid`) in the same
transaction (§5.9).

### 4.2 `chain_tip_observations`

```sql
CREATE TABLE chain_tip_observations (
    id            INTEGER PRIMARY KEY,                 -- BIGSERIAL / identity on PostgreSQL
    network       VARCHAR(10)  NOT NULL CHECK (network = 'testnet'),
    height        INTEGER      NOT NULL CHECK (height >= 1 AND height <= 100000000),
    block_hash    CHAR(64)     NULL,                   -- display order, lowercase hex, if the source gives it
    source_id     VARCHAR(64)  NOT NULL,               -- configured identifier, e.g. 'sync-supervisor-1'
    observed_at   TIMESTAMP    NOT NULL,               -- when the source says it saw the tip (UTC)
    recorded_at   TIMESTAMP    NOT NULL,               -- when VEILCARE stored it (UTC)
    CHECK (block_hash IS NULL OR length(block_hash) = 64)
);
CREATE INDEX ix_tip_obs_recorded ON chain_tip_observations (network, recorded_at);
```

`source_id` is a configured label, never a URL with credentials, a path or a host name containing
personal data.

### 4.3 `donation_verifications` (1:1 with wallet-verified intents)

```sql
CREATE TABLE donation_verifications (
    intent_id              VARCHAR(36) PRIMARY KEY REFERENCES donation_intents(id),
    state                  VARCHAR(20) NOT NULL
        CHECK (state IN ('awaiting_payment','pending','review','confirmed','expired')),
    version                INTEGER     NOT NULL DEFAULT 0 CHECK (version >= 0),
    created_height         INTEGER     NOT NULL CHECK (created_height >= 1),
    tip_observation_id     INTEGER     NOT NULL REFERENCES chain_tip_observations(id),
    seen_txid              CHAR(64)    NULL,
    seen_output_pool       SMALLINT    NULL,
    seen_output_index      INTEGER     NULL,
    seen_mined_height      INTEGER     NULL,
    confirmation_method    VARCHAR(20) NULL CHECK (confirmation_method IN ('wallet_verified','operator_reviewed')),
    review_reason          VARCHAR(64) NULL,
    last_verified_at       TIMESTAMP   NULL,           -- verified_at of the newest applied result
    in_flight_attempt_id   VARCHAR(36) NULL,
    in_flight_until        TIMESTAMP   NULL,           -- lease expiry
    next_check_after       TIMESTAMP   NULL,
    consecutive_retryable  INTEGER     NOT NULL DEFAULT 0,
    auto_paused            BOOLEAN     NOT NULL DEFAULT FALSE,
    updated_at             TIMESTAMP   NOT NULL,
    CHECK ((seen_txid IS NULL) = (seen_output_pool IS NULL) AND (seen_output_pool IS NULL) = (seen_output_index IS NULL)),
    CHECK ((in_flight_attempt_id IS NULL) = (in_flight_until IS NULL)),
    CHECK (state <> 'review' OR review_reason IS NOT NULL)
);
CREATE INDEX ix_dv_due ON donation_verifications (next_check_after) WHERE auto_paused = FALSE;
```

The row is inserted in the same transaction as the intent (E4 creation path). `created_height` is
NOT NULL: an intent without a valid tip observation is not created in wallet-verified mode (§6).
Only the "review has a reason" invariant is a `CHECK`. Stricter ones are deliberately left out
because E1 does not keep them [verified, `service.py`]: after an operator resolves a review,
`review_reason` is not cleared, and a `confirmed → review → expired` intent keeps the earlier
`confirmation_method`. E2.2 decides whether to clear those fields on resolution (then the CHECKs can
be tightened) or keep them as history.

### 4.4 `verification_attempts`

```sql
CREATE TABLE verification_attempts (
    attempt_id        VARCHAR(36) PRIMARY KEY,         -- uuid4, server-generated
    intent_id         VARCHAR(36) NOT NULL REFERENCES donation_verifications(intent_id),
    trigger           VARCHAR(10) NOT NULL CHECK (trigger IN ('donor','operator','sweep')),
    created_at        TIMESTAMP   NOT NULL,            -- attempt creation
    base_version      INTEGER     NOT NULL,
    lease_until       TIMESTAMP   NOT NULL,
    finished_at       TIMESTAMP   NULL,
    outcome           VARCHAR(20) NULL CHECK (outcome IN
        ('applied','no_change','stale_discarded','reader_error','result_invalid','not_attempted','abandoned')),
    -- contract v1 result; all NULL unless a valid result arrived
    contract_version  SMALLINT    NULL CHECK (contract_version = 1),
    status            VARCHAR(10) NULL CHECK (status IN ('confirmed','pending','not_found','rejected','error')),
    reason_code       VARCHAR(64) NOT NULL DEFAULT 'running',  -- verifier code or service code
    retry_class       VARCHAR(10) NULL CHECK (retry_class IN ('none','later','fix_input','operator')),
    txid              CHAR(64)    NULL,
    output_pool       SMALLINT    NULL,
    output_index      INTEGER     NULL CHECK (output_index >= 0),
    mined_height      INTEGER     NULL CHECK (mined_height >= 1),
    confirmations     INTEGER     NULL CHECK (confirmations >= 0),
    schema_version    VARCHAR(71) NULL,                -- 'sha256:' + 64 hex ("schema fingerprint")
    verified_at       TIMESTAMP   NULL,
    transition_from   VARCHAR(20) NULL,
    transition_to     VARCHAR(20) NULL,
    CHECK ((output_pool IS NULL) = (output_index IS NULL)),
    CHECK (output_pool IS NULL OR txid IS NOT NULL),
    CHECK ((status IS NULL) = (contract_version IS NULL)),
    CHECK ((status IS NULL) = (verified_at IS NULL)),
    CHECK ((transition_from IS NULL) = (transition_to IS NULL))
);
CREATE UNIQUE INDEX ux_attempt_running ON verification_attempts (intent_id) WHERE finished_at IS NULL;
CREATE INDEX ix_attempt_intent ON verification_attempts (intent_id, created_at);
```

Nullability per status: the result columns follow §2.5 exactly; the parser has already enforced the
shape, and the CHECKs above are a second, coarser line. Service failures (`reader_timeout`,
`result_invalid`, …) have `status`, `contract_version`, `verified_at` and all output columns NULL,
with the service code in `reason_code`.

The user-facing name "schema fingerprint" is stored as `schema_version`, the contract's field name.

**Never stored** (no column exists for them, and `reason_code`/`review_reason` are validated
against the code registry so free text cannot be smuggled in): seed phrases, spending keys, viewing
keys (UFVK/UIVK), wallet file paths, account UUIDs, raw memo bytes or memo text, the reference, the
receipt token, donor IP addresses, user agents.

### 4.5 `verification_output_claims`

```sql
CREATE TABLE verification_output_claims (
    txid          CHAR(64)    NOT NULL,
    output_pool   SMALLINT    NOT NULL,
    output_index  INTEGER     NOT NULL CHECK (output_index >= 0),
    intent_id     VARCHAR(36) NOT NULL REFERENCES donation_verifications(intent_id),
    claimed_at    TIMESTAMP   NOT NULL,
    claimed_by    VARCHAR(10) NOT NULL CHECK (claimed_by IN ('verifier','operator')),
    attempt_id    VARCHAR(36) NULL REFERENCES verification_attempts(attempt_id),
    PRIMARY KEY (txid, output_pool, output_index)
);
CREATE INDEX ix_claims_intent ON verification_output_claims (intent_id);
```

### 4.6 Output uniqueness: nullable columns, SQLite and PostgreSQL

* SQLite and PostgreSQL (default `NULLS DISTINCT`) both treat NULLs as distinct in a `UNIQUE`
  constraint. Confirmed for SQLite 3.53.4 with an in-memory check: two rows `(NULL,NULL,NULL)` and two
  rows `('x',1,NULL)` were all accepted under `UNIQUE(a,p,i)`. A unique index over *nullable*
  `claimed_txid/pool/index` columns on the intent would therefore not stop a partially-null identity
  from repeating, and would need extra CHECKs to be safe. [verified]
* SQLite cannot add a `UNIQUE` column with `ALTER TABLE` ("Cannot add a UNIQUE column", same check);
  a separate `CREATE UNIQUE INDEX` works. [verified]
* **Design:** claims get their own table whose key columns are all `NOT NULL` and form the primary
  key. Uniqueness then has the same meaning on both engines, and claiming is a single `INSERT` whose
  failure (`IntegrityError`) is the authoritative "already claimed" signal. [proposal]
* **Rule 8 (one output identity per intent):** enforced by the service (a claim is inserted only on
  the transition to `confirmed`, and an intent in `confirmed` is not re-claimed). Whether to add
  `UNIQUE(intent_id)` depends on Q3 (multiple historical claims per intent, as E1 allows today).
  Recommendation: keep claims as a permanent, never-released history, matching E1, and do **not**
  add `UNIQUE(intent_id)`; instead `donation_verifications` records which claim is current
  (`seen_*` columns plus the confirmed state). [proposal; Q3]
* Legacy `testnet_manual` txids have no output identity and cannot enter this table. Cross-path
  conflicts (the same transaction attested by an operator on a legacy intent and found by the
  verifier for a wallet-verified intent) are handled by a check against `donation_intents.txid` in
  the same transaction, sending the wallet-verified intent to `review` with
  `txid_operator_attested_elsewhere`. [proposal; Q5]

---

## 5. State transitions and concurrency [proposal]

### 5.1 Transaction control (prerequisite for everything below)

Under legacy transaction control (§2.1) a `SELECT` before the first DML is outside any transaction,
so no read-check-write is atomic. E2.1 sets, for SQLite only:

```python
@event.listens_for(engine, "connect")
def _connect(dbapi_conn, _):
    dbapi_conn.isolation_level = None             # driver stops emitting BEGIN itself
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA foreign_keys = ON")       # after a foreign_key_check migration step (E2.1)
    cur.execute("PRAGMA busy_timeout = 5000")
    cur.close()

@event.listens_for(engine, "begin")
def _begin(conn):
    mode = conn.get_execution_options().get("sqlite_begin", "DEFERRED")
    conn.exec_driver_sql(f"BEGIN {mode}")         # mode from a fixed allow-list, never user input
```

Write paths obtain a session whose connection carries `sqlite_begin="IMMEDIATE"`: the write lock is
taken at `BEGIN`, so two writers serialise *before* reading, and the read-check-write inside is
atomic. Read-only paths keep `DEFERRED`. On PostgreSQL the same code runs under `READ COMMITTED`;
correctness there comes from the conditional `UPDATE`s and unique constraints below, which do not
depend on isolation level. Turning on `PRAGMA foreign_keys` changes existing behaviour (today FKs
are not enforced); E2.1 first runs `PRAGMA foreign_key_check` on the existing database and refuses
to proceed if it reports violations. [assumption: the demo DB has none]

### 5.2 Allowed transitions and their guards

| From → To | Actor | Persisted as (single transaction) |
|---|---|---|
| awaiting_payment → pending | verifier | CAS update of state, `seen_*`, `last_verified_at`; attempt row finished |
| awaiting_payment → confirmed | verifier | claim `INSERT`; CAS update; legacy projection; audit event |
| awaiting_payment → expired | verifier (`intent_expired_unpaid`) or clock | CAS update; legacy projection; audit event |
| pending → confirmed | verifier | claim `INSERT`; CAS update; legacy projection; audit event |
| pending → review | verifier | CAS update with `review_reason`; audit event |
| expired → review | verifier (late payment) | CAS update; audit event |
| confirmed → review | verifier (missing / moved / not final / rejected / reorg) | CAS update; legacy projection out of `confirmed`; audit event; claim kept |
| review → confirmed | **operator only** | idempotency row; CAS on operator-supplied `expected_version`; claim `INSERT` if an identity is known; legacy projection; audit event |
| review → expired | **operator only** | idempotency row; CAS; legacy projection; audit event |

Also allowed today by `state.ALLOWED` and kept: awaiting_payment → review (verifier). Every other
pair is refused by `check_transition` before any SQL is issued; the `CHECK (state IN …)` constraint
is the database backstop for unknown values, not for transitions.

### 5.3 Applying a verifier result (atomic claim + CAS + stale rejection)

```sql
BEGIN IMMEDIATE;                                    -- SQLite; plain BEGIN on PostgreSQL
-- 1. finish the attempt only if it is still the one in flight (stale rejection, part 1)
UPDATE donation_verifications
   SET in_flight_attempt_id = NULL, in_flight_until = NULL
 WHERE intent_id = :intent AND in_flight_attempt_id = :attempt;      -- rowcount 0 => not current
-- 2. claim, only when the decision is "confirm"
INSERT INTO verification_output_claims (txid, output_pool, output_index, intent_id, claimed_at, claimed_by, attempt_id)
VALUES (:txid, :pool, :index, :intent, :now, 'verifier', :attempt);   -- IntegrityError => claimed elsewhere => review
-- 3. compare-and-set the state (stale rejection, part 2: version and verified_at order)
UPDATE donation_verifications
   SET state = :new_state, version = version + 1, review_reason = :reason,
       seen_txid = :txid, seen_output_pool = :pool, seen_output_index = :index,
       seen_mined_height = :mined, last_verified_at = :verified_at, updated_at = :now, …
 WHERE intent_id = :intent AND version = :base_version
   AND (last_verified_at IS NULL OR last_verified_at <= :verified_at);  -- rowcount 0 => stale
-- 4. legacy projection (wallet-verified rows only)
UPDATE donation_intents SET status = :legacy_status, confirmed_at = :confirmed_at, confirmation_method = :legacy_method
 WHERE id = :intent AND mode = 'testnet_wallet_verified';
-- 5. attempt outcome + 6. audit event (§7.3)
COMMIT;                                             -- any rowcount 0 in 1 or 3 => ROLLBACK, record stale_discarded in a new short transaction
```

* The claim `INSERT` and the CAS are in the same transaction, so a claim can never exist for a state
  change that did not happen, and two intents racing for one output cannot both succeed: one gets
  `IntegrityError` and is re-decided as `review` (`output_already_claimed`) in a fresh transaction.
* The reader call happens **outside** any transaction (as in E1); no database lock is held while
  waiting up to 10 s for the reader.
* Same-state results (`no_change`) still bump `version` and record the attempt, as E1 does, but write
  no audit event.

### 5.4 Duplicate verification jobs

Starting an attempt is itself a conditional update:

```sql
UPDATE donation_verifications
   SET in_flight_attempt_id = :new_attempt, in_flight_until = :now + :lease
 WHERE intent_id = :intent
   AND (in_flight_attempt_id IS NULL OR in_flight_until < :now);      -- rowcount 0 => join (outcome in_progress)
INSERT INTO verification_attempts (…, finished_at) VALUES (…, NULL);
-- an abandoned predecessor (lease expired) is marked outcome='abandoned', finished_at=:now in the same transaction
```

The partial unique index `ux_attempt_running` makes a second unfinished attempt for one intent
impossible even if a code path skips the conditional update. Donor cooldown and sweep scheduling
read `next_check_after` in the same transaction.

### 5.5 Idempotency (operator actions)

```sql
CREATE TABLE operator_idempotency_keys (
    key           VARCHAR(128) PRIMARY KEY,
    intent_id     VARCHAR(36)  NOT NULL,
    params_hash   CHAR(64)     NOT NULL,     -- sha256 of (intent_id, decision, expected_version)
    outcome_json  TEXT         NOT NULL,     -- codes only, no txid
    created_at    TIMESTAMP    NOT NULL
);
```

The key row is inserted in the same transaction as the transition. Replay with the same parameters
returns the stored outcome; different parameters return `409 idempotency_conflict`; concurrent
first uses race on the primary key, and the loser re-reads the winner's row. Retention 30 days (Q8).

### 5.6 Concurrent operator actions

`expected_version` comes from the operator's last read. The CAS `UPDATE … WHERE version =
:expected_version AND state = 'review'` succeeds for at most one of two concurrent operators; the
other gets `409 state_changed`. No `SELECT … FOR UPDATE` is needed on either engine.

### 5.7 Reorg handling

Reorg detection stays in the verifier (codes in `contract.REORG_ERROR_CODES`) plus the service's own
"seen identity disappeared or changed" checks (`state.decide`). Persistence rules:

* `confirmed → review` keeps the claim row (never deleted), so the output cannot be re-claimed by
  another intent without an operator.
* The legacy projection leaves `confirmed`, so aggregates stop counting it (§5.9; Q2 decides what the
  donor sees).
* `seen_*` and `seen_mined_height` are overwritten only by a newer applied result; history stays in
  `verification_attempts`.
* Contract v1 has no scanned height, so a rollback that happens *between* two checks is only visible
  as a changed or missing output (fail-closed to review). Contract v2 may add it (E1 doc §10).

### 5.8 Clock expiry

`awaiting_payment → expired` by clock is a CAS update `WHERE state = 'awaiting_payment' AND
version = :v` with `expires_at < :now` checked against `donation_intents` in the same transaction.
The legacy `_expire_if_needed` must skip `testnet_wallet_verified` intents (E2.2), otherwise it
would write `donation_intents.status` without touching `donation_verifications`.

### 5.9 Legacy status projection [proposal; Q2]

| verification state | `donation_intents.status` | `confirmation_method` | `confirmed_at` |
|---|---|---|---|
| awaiting_payment, pending | `awaiting_payment` | NULL | NULL |
| confirmed | `confirmed` | `wallet_verified` / `operator_reviewed` | time of transition |
| expired | `expired` | NULL | NULL |
| review | `awaiting_payment` | NULL | NULL |

`txid` is never written for wallet-verified intents. Mapping `review` to `awaiting_payment` keeps the
3-value legacy union and removes a disputed payment from `confirmed` aggregates, but tells a donor
whose payment was confirmed and then reorged that it is "awaiting payment" again. That user-facing
wording is decided with Q2 in E4; E2 only needs the projection to be consistent and atomic.

---

## 6. Chain-tip provenance

### 6.1 Requirements [proposal]

* The browser never supplies or overrides `created_height` or any tip field: `DonationIntentIn` has
  no such field and must not gain one, and the creation route ignores extra fields (Pydantic default)
  — E4 tests assert this.
* The value comes from a backend-controlled source and is stored with `source_id`, `observed_at` and
  `recorded_at` (§4.2).
* An observation is **rejected** when:
  * the height is not an integer in `[1, 100 000 000]`, or the block hash is not 64 lowercase hex;
  * the network is not `testnet`;
  * `observed_at` is in the future by more than 60 s, or older than `max_tip_age` (proposal: 10 min;
    testnet block target is 75 s);
  * the height is lower than the highest height recorded from the same source within the last
    `max_tip_age` by more than `max_reorg_depth` (proposal: 100, matching the wallet's rewind
    limit) — a large drop means a misconfigured or misbehaving source;
  * the source id is not in the configured allow-list.
* When no acceptable observation exists, wallet-verified intent creation fails with
  `503 chain_tip_unavailable`. No fallback height, no estimate.

### 6.2 Options

| Option | Description | Assessment |
|---|---|---|
| A. Query at intent creation | The request handler asks the source for the tip synchronously. | Couples donation creation latency and availability to the source; gives the web process network access to the chain source. Rejected. |
| B. Dedicated backend service | A separate process (the E3 sync supervisor or reader host) writes observations into `chain_tip_observations` on its own schedule. | Clean trust boundary; the web process only reads. Needs the E3 process. |
| C. Cached backend observation | The web process reads the newest acceptable row from `chain_tip_observations` at creation time. | Cheap and simple; correctness depends on freshness rules in §6.1. |

**Recommendation: B writes, C reads.** The E3 supervisor (or, before E3, a test fixture) inserts
observations; intent creation selects the newest acceptable row, copies its height into
`donation_verifications.created_height` and keeps the row id as `tip_observation_id`. Until E3 exists,
no production path inserts observations, so wallet-verified creation stays impossible — consistent
with E1. [proposal]

`created_height` is used as a lower bound for matching (a payment mined below it cannot be for this
intent). Recording a tip slightly *lower* than the true tip is safe (wider window); a tip *higher*
than the truth could exclude a genuine payment and send it to review rather than confirm — so the
error is fail-closed. [proposal; Q6 decides whether to subtract a safety margin]

### 6.3 Trust limitation (stated plainly)

The tip comes from the same single lightwalletd server the wallet syncs from (2B-1D threat M4). A
malicious or faulty server can report a false tip and a false chain. VEILCARE does **not**
independently verify the chain, block headers or proof of work, and the recorded tip is an
observation from one source, not a consensus fact. The staleness and drop checks catch
misconfiguration and gross faults, not a deliberate attacker controlling that server. Multi-source
comparison is out of scope for E2 (Q7).

---

## 7. Existing race conditions

All five (§7.1–7.5) were found by code reading [verified]; none was reproduced by running concurrent requests
in E2-A (reproduction is part of the E2.4 regression tests). Line numbers refer to `f4512fd`.

### 7.1 Operator confirmation lost update and double confirmation

`routers/donations.py::operator_confirm` (lines 144–169), sequence as executed:

1. `db.get(DonationIntent, id)` — SELECT, no transaction open (legacy control).
2. `if intent.status == "confirmed": 409` — check on the loaded object.
3. duplicate-txid SELECT (§7.2).
4. attribute changes (not flushed; `autoflush=False`).
5. `audit.record` → SELECT last audit event, then `flush()` → first DML → driver emits `BEGIN`
   (deferred) → `UPDATE donation_intents SET status, txid, confirmed_at, confirmation_method WHERE
   id=?` and `INSERT audit_events`.
6. `commit()`.

Race: two operator requests for the same intent with different txids both pass step 2, both write;
the last commit wins, and the audit log holds two `donation.testnet_confirmed` events with different
txids for one donation. Also: the route never checks `expires_at`, so it confirms `expired` intents
by design (operator attestation of a late payment). That is policy, not a race, and stays.

Fix [proposal]: conditional update, rowcount checked, inside `BEGIN IMMEDIATE`:

```sql
UPDATE donation_intents
   SET status='confirmed', txid=:txid, confirmed_at=:now, confirmation_method='operator_attested'
 WHERE id=:id AND mode='testnet_manual' AND status IN ('awaiting_payment','expired');
-- rowcount 0 => re-read and return 409 already_confirmed / 404
```

Regression test: two threads, a barrier before step 5, same intent, different txids → exactly one
200, one 409, one audit event, stored txid equals the winner's.

### 7.2 Duplicate txid check

Same route, line 160: `SELECT … WHERE txid = :txid` then later `UPDATE`. Two operators confirming
**different** intents with the **same** txid both see no row and both commit: one transaction is
attested for two donations, double-counting progress.

Fix [proposal]: `CREATE UNIQUE INDEX ux_donation_intents_txid ON donation_intents (txid);` (NULLs
remain allowed on both engines, §4.6). The SELECT stays only to produce a friendly error; the index
is the authority, and `IntegrityError` maps to `409 txid_already_used`. The migration first checks for
existing duplicates (`SELECT txid, count(*) … HAVING count(*) > 1`) and aborts with a report if any
exist — it never deletes or edits rows. Values are lowercase by code (`body.txid.lower()`); a
`CHECK (txid = lower(txid))` is added at the same time (on SQLite a new `CHECK` on an existing
table requires a batch table copy).

Regression test: two threads confirm two intents with one txid → one 200, one 409; a direct
`INSERT`/`UPDATE` bypassing the route also fails.

### 7.3 Audit hash-chain fork

`services/audit.py::record` (lines 26–42): `SELECT … ORDER BY id DESC LIMIT 1` to get `prev_hash`,
compute the hash, `INSERT`. Under legacy transaction control the SELECT runs before `BEGIN`
whenever it is the first statement of the unit of work, which it is in all routes (step 5 above).
Two concurrent writers read the same last hash, both insert events with the same `prev_hash`; ids
are sequential, so `verify_chain` reports the chain **broken** at the second one. Every audited
route is affected (donations and identity; `seed` runs once at startup and flushes before its audit
write, so it is not exposed). On PostgreSQL `READ COMMITTED` the same fork occurs.

Fix [proposal], two layers:

1. Invariant: `CREATE UNIQUE INDEX ux_audit_prev_hash ON audit_events (prev_hash);` — a fork becomes
   an `IntegrityError` on both engines. The genesis hash appears once by construction. Migration
   pre-check: abort if duplicates already exist (would mean the chain is already forked; report it).
2. Serialisation: every transaction that calls `audit.record` begins with `BEGIN IMMEDIATE` on
   SQLite (§5.1); on PostgreSQL `audit.record` takes `pg_advisory_xact_lock(<constant>)` first. With
   (2) in place, (1) should never fire; if it does, the whole unit of work is rolled back and retried
   once.

Regression test: N threads each create a donation intent concurrently → `verify_chain` valid, N
events, all `prev_hash` distinct; plus a test that a hand-inserted duplicate `prev_hash` is refused.

### 7.4 Expiry lost update (confirmed donation overwritten as expired)

`_expire_if_needed` (lines 50–54) runs inside `get_intent`, `simulate_confirmation` and
`verify_receipt`. Sequence that loses a confirmation:

1. Request A (`GET /donations/intents/{id}`) loads the intent: `awaiting_payment`, past expiry.
2. Request B (`operator_confirm`, which does not expire first) commits `status='confirmed'`, txid set.
3. Request A sets `intent.status='expired'`, records `donation.expired`, commits:
   `UPDATE donation_intents SET status='expired' WHERE id=?` — no status condition.

Result: a confirmed donation with a txid and `confirmed_at` now shows `expired`; progress no longer
counts it. The reverse order (B loads, A expires, B confirms) is the accepted policy (§7.1). Two
concurrent GETs of the same overdue intent also write two `donation.expired` events (and can fork
the chain, §7.3). `simulate_confirmation` has the same unconditional-update pattern: two concurrent
calls both pass its status check and write two audit events, and a GET that loaded the intent just
after the expiry boundary can overwrite a simulation confirmed in the meantime (a narrow window,
because `simulate_confirmation` runs the expiry check itself first).

Fix [proposal]:

```sql
UPDATE donation_intents SET status='expired'
 WHERE id=:id AND status='awaiting_payment' AND expires_at < :now
   AND mode <> 'testnet_wallet_verified';
-- audit event only if rowcount = 1
```

and the same pattern (`WHERE status='awaiting_payment'`) for `simulate_confirmation`.

Regression tests: (a) interleave expiry and operator confirm with a barrier → final status
`confirmed`, no `donation.expired` event after the confirmation; (b) two concurrent GETs → one
`donation.expired` event; (c) wallet-verified intent past expiry → `_expire_if_needed` leaves it alone.

### 7.5 Additional finding outside the requested four [verified]

`routers/identity.py::verify_presentation`: SELECT challenge, check `used`, set `used=True`, commit —
two concurrent presentations with one nonce both pass the replay check. Same fix pattern:
`UPDATE presentation_challenges SET used=1 WHERE nonce=:n AND used=0` and proceed only on rowcount 1.
Proposed for E2.4 because it is the same class of bug; out of the verification scope otherwise.

---

## 8. Privacy and audit policy

Principle: **privacy for people, accountability for organizations.**

### 8.1 Policy for the wallet-verified path [proposal]

| Data | Public | Donor (receipt token) | Operator | Stored |
|---|---|---|---|---|
| Transaction id / output identity | **never** | no (E4 may allow the donor's own, Q1) | yes | claims + attempts tables |
| Verification state | no per-intent state publicly; donor sees it via receipt token | coarse state | full state and reason | `donation_verifications` |
| Aggregate totals | yes, per campaign, confirmed only, separated by mode (`wallet_verified` / `operator_attested` / `simulated`) | — | — | derived |
| Verification history (attempts) | never | no | yes | `verification_attempts` |
| Audit events | action, subject id, from/to state, reason code; **no txid, no amount beyond what the intent event already shows** | — | — | `audit_events` |
| Mined height, confirmations | never public (they narrow the transaction to a block) | no | yes | attempts |

Small-number caution: a public per-campaign total that changes by one donation at a time, combined
with a public block-time series, can link a donation to a block. Mitigation proposal: publish
wallet-verified totals with a delay or rounding (Q9). Not built in E2.

### 8.2 Legacy behaviour to handle separately [verified; proposal for handling]

1. `GET /api/donations/intents/{id}` returns `txid` without authentication.
2. `POST /api/receipts/verify` returns `txid` to the token holder (acceptable: the donor's own).
3. `donation.testnet_confirmed` audit events publish `txid=…` through `GET /api/audit/events`, and
   the hash chain covers that text: removing it from existing rows would break the chain.
4. `impact_summary` publishes counts by status across all modes.

E2 does not change these (scope: persistence). Recommendation for a separate, explicitly approved
change: stop returning `txid` from the unauthenticated `get_intent` (frontend reads it from the
receipt path instead), and write future legacy audit events with a keyed hash of the txid instead of
the txid. Existing events stay as they are; the documentation says so. (Q1, Q5.) The frontend's
display of the txid (`Donate.tsx`, `Transparency.tsx`) follows whatever the API returns.

### 8.3 Retention [proposal; Q8]

* `verification_attempts`: 180 days after the intent reaches a terminal state, then delete rows of
  `outcome IN ('no_change','stale_discarded','reader_error','not_attempted','abandoned')`, keep
  `applied` rows (they explain every transition).
* `verification_output_claims`: kept for the life of the database (they prevent double counting).
* `operator_idempotency_keys`: 30 days.
* `chain_tip_observations`: keep rows referenced by intents; delete unreferenced rows after 7 days.
* Audit events: never deleted (deleting breaks the chain). Hence the rule that audit detail must be
  privacy-safe at write time.
* Deletion jobs are E2.5 or later and are themselves audited by count, not by content.

The audit log remains a hash chain inside the same database. It is not independently verifiable
and must not be described as immutable.

---

## 9. Phased implementation plan [proposal]

Each phase is a separate approval. Nothing below has started.

### E2.1 Migration foundation

* Files: `backend/requirements*.txt` / `pyproject` (pin `alembic`), new `backend/alembic.ini`,
  `backend/migrations/env.py`, `backend/migrations/versions/0001_baseline.py`, `app/db.py`
  (connect/begin hooks, write-session helper), `app/main.py` (startup revision check replaces
  `create_all` for existing databases), new `app/db_admin.py` (`upgrade`, `adopt-baseline`,
  `current`), tests `tests/test_migrations.py`.
* Tests: fresh DB → head equals `Base.metadata` (`compare_metadata` reports no diff); adopt-baseline
  on a copy of a `create_all` database succeeds; adopt-baseline on a mismatched schema refuses;
  startup refuses a DB without version / behind / ahead; `BEGIN IMMEDIATE` actually emitted on
  write sessions (SQL capture); `PRAGMA foreign_keys` on, with `foreign_key_check` precondition; all
  16 existing tests and 310 E1 tests unchanged and green.
* Acceptance: no behaviour change for existing routes; demo DB adoptable after backup; flag still off.
* Rollback: remove the version table and hooks; schema is unchanged by `0001`, so old code runs.
* Dependencies: approval of Alembic (or the §3.4 fallback); backup procedure documented.

### E2.2 Persistent verification state

* Files: `app/models.py` (new models only), `migrations/versions/0002_verification_tables.py`
  (`chain_tip_observations`, `donation_verifications`, `verification_attempts`), new
  `app/services/verification/sql_store.py` implementing the same interface as the in-memory store,
  `service.py` (store injection; no rule changes), `routers/donations.py::_expire_if_needed`
  (skip `testnet_wallet_verified`), tests `test_verification_sql_store.py`.
* Tests: the existing 126 service tests run against **both** stores (parametrised fixture); restart
  persistence (state survives a new engine); CAS loser gets `VersionConflict`; attempt lease and
  abandonment; partial unique index rejects a second running attempt inserted directly; legacy
  projection consistent after every transition; `_expire_if_needed` ignores wallet-verified intents.
* Acceptance: SQL store passes every E1 behaviour test; the in-memory store remains for unit tests.
* Rollback: downgrade drops the three new tables (no data in them in production, since no path creates
  wallet-verified intents); code falls back to the in-memory store with the flag off.
* Dependencies: E2.1.

### E2.3 Atomic output claims and idempotency

* Files: `0003_claims_and_idempotency.py` (`verification_output_claims`,
  `operator_idempotency_keys`), `sql_store.py`, `service.py` (map `IntegrityError` to
  `output_already_claimed` review; cross-path legacy txid check).
* Tests: 8- and 20-thread races on one output across intents → exactly one claim, others `review`;
  direct duplicate `INSERT` refused by the primary key; operator accept with a claimed identity →
  `OutputAlreadyClaimed`; idempotency replay / conflict / concurrent first use; claims survive
  `confirmed → review`; cross-path txid conflict → review.
* Acceptance: no application-level check is the sole guard for any uniqueness rule.
* Rollback: downgrade drops the two tables; E2.2 state remains valid.
* Dependencies: E2.2; answer to Q3 and Q5.

### E2.4 Operator and audit concurrency fixes (legacy paths)

* Files: `0004_legacy_constraints.py` (`ux_donation_intents_txid`, `CHECK` lowercase,
  `ux_audit_prev_hash`, each with a duplicate pre-check that aborts), `routers/donations.py`
  (conditional updates in `operator_confirm`, `simulate_confirmation`, `_expire_if_needed`),
  `services/audit.py` (advisory lock on PostgreSQL; retry once on `IntegrityError`),
  `routers/identity.py` (conditional `used` update), tests `test_concurrency_legacy.py`.
* Tests: the regression tests in §7.1–7.5, each run with a thread barrier so the interleaving is
  forced, not left to chance; existing 16 tests unchanged.
* Acceptance: every race in §7 has a failing-before / passing-after test (demonstrated by running
  the new tests against the unfixed route code before applying the fix).
* Rollback: downgrade drops the indexes; route changes are backward compatible.
* Dependencies: E2.1 (transaction hooks). Independent of E2.2/E2.3 and could run before them.

### E2.5 Migration, rollback and failure testing

* Files: `tests/test_migrations.py` (extended), a fixture copy of a `create_all`-built demo DB
  (synthetic data only), `docs/architecture/E2_OPERATIONS.md` (backup, upgrade, downgrade, adopt).
* Tests: upgrade 0001→head and downgrade head→0001 on a populated synthetic DB, data preserved;
  crash injected mid-migration (exception in a revision) leaves the previous revision intact; two
  migration runs at once → one waits or fails cleanly; disk-full / locked database simulated with
  `busy_timeout` exhaustion → clear error, no partial state; PostgreSQL run of the same suite if a
  test server is approved (otherwise documented as untested).
* Acceptance: documented, tested rollback for every revision; operations doc reviewed.
* Dependencies: E2.1–E2.4.

Suggested order: E2.1 → E2.4 → E2.2 → E2.3 → E2.5. E2.4 fixes live legacy bugs and needs only E2.1;
the verification tables have no production writer until E3/E4, so they carry less urgency.

---

## 10. Open questions

1. **Q1** Should the donor see their own transaction id for a wallet-verified donation (receipt
   path only)? Default proposed: no until E4 decides.
2. **Q2** What does a donor see when a confirmed donation goes to `review`? (Legacy projection maps
   it to `awaiting_payment`, §5.9.)
3. **Q3** One claim per intent for life (`UNIQUE(intent_id)`, operator must release) or a permanent
   claim history (E1 behaviour, recommended)?
4. **Q4** May an operator accept a review with **no** output identity (E1 allows it, §2.4)?
5. **Q5** How to treat a transaction attested by an operator on a legacy intent that the verifier
   later finds for a wallet-verified intent (proposed: review), and should legacy audit events stop
   publishing txids?
6. **Q6** Subtract a safety margin from `created_height` (e.g. 10 blocks) to tolerate a tip that is
   slightly ahead?
7. **Q7** Is a second, independent tip source wanted before E5, or is the single-server limitation
   accepted for the testnet demo?
8. **Q8** Retention periods (§8.3).
9. **Q9** Delay or rounding for public wallet-verified totals?
10. **Q10** Approve Alembic (and `Mako`) as dependencies, or use the custom runner?
11. **Q11** Is PostgreSQL a real target for this project, or should E2 declare SQLite-only and drop
    the PostgreSQL line from `.env.example`? Supporting it means a PostgreSQL test run.

## 11. Risks and limitations

* **Unverified on PostgreSQL.** Every PostgreSQL statement here is from design knowledge, not a run.
* **SQLite write serialisation.** `BEGIN IMMEDIATE` on all writers serialises them; acceptable for a
  single-machine demo, not a scaling plan. `busy_timeout` exhaustion surfaces as 503, never as
  silent loss.
* **Python 3.16 change.** The default `sqlite3` transaction behaviour changes in 3.16; the explicit
  hooks in §5.1 remove the dependency on either default, but must be tested on both.
* **Foreign keys switched on** may expose existing inconsistent rows; guarded by
  `foreign_key_check`, but any violation blocks the upgrade until fixed by hand.
* **Single-server trust** (§6.3) and the wallet database / viewing-key trust boundary (2B-1D H1)
  are unchanged by E2.
* **No real verification yet.** E2 makes state durable; the reader is still fake until E3, and no
  real payment is verified until E5.
* **Audit log** is tamper-evident only against naive edits (hash chain inside the same database).
* **Contract v1 gaps** (no scanned height, no attempt id) are handled conservatively; some benign
  sequences end in `review` rather than `confirmed`.
* **Race reproduction.** §7 races are established by code reading; the E2.4 tests must demonstrate
  each one failing before the fix, or the finding is revised.
