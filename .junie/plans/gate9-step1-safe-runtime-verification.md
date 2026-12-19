---
sessionId: session-261219-011150-11qw
---

# Requirements

### Goal
Design a single transaction manager shared by donation application commands and SQL verification persistence. The manager is the sole owner of an immediate SQLite connection and its transaction; ORM work, verification UOW operations, and future claim checks borrow that same connection.

### Scope
- Cover donation creation, simulation confirmation, expiration triggered during reads, legacy projection-only operator confirmation, verification attempt start and final result application, and the shared output-claim repository contract.
- Preserve the existing fail-closed claim and privileged lifecycle protections. Do not activate verification or operator acceptance.
- Keep historical `verification_output_claims` rows intact; do not copy, relabel, delete, or dual-write claims.
- The current task authorizes implementation of the delivery steps; runtime validation remains proposed for a later separately authorized phase.

### Acceptance Criteria
- Define a minimal manager/context API, exact connection/session/UOW ownership, and one commit-or-rollback path.
- Route every listed donation write or read-that-may-expire through the manager; keep only genuinely read-only paths outside it.
- Keep reader I/O outside both verification write transactions and reload authoritative intent/attempt/lifecycle facts inside each transaction.
- Specify symmetric conflict checks against both claim tables, typed origins, and a migration decision without inspecting live data.

# Technical Design

### Current Architecture (source-confirmed)
- `backend/app/db.py:29-37` creates the ordinary ORM engine and session factory; the web engine enables foreign keys but does not configure `BEGIN IMMEDIATE` (`:19-36,59-67`). The existing `immediate_sqlite_engine()` sets `NullPool`, enables configured foreign keys and busy timeout, disables sqlite3 implicit transaction management, and issues `BEGIN IMMEDIATE` from the SQLAlchemy begin event (`:59-89`). `create_verification_engine()` currently creates a separate immediate engine (`:92-95`).
- `backend/app/main.py:42-53` passes the single `settings.database_url` to schema checking and `init_engine()`. It does not construct a verification store or manager and leaves `app.state.verification_service = None` (`:68-70`). `backend/app/config.py:33-40,52-67` provides the URL and leaves wallet verification and operator acceptance disabled by default. Source does not establish a current verification-store construction path or live database-file identity.
- `backend/app/services/donation_application.py:39-101,104-127,130-190,193-246` implements creation, lookup-triggered expiry, simulation, and expiry using `Session.begin()`. Creation inserts intent/lifecycle/audit together; the lifecycle insert trigger creates the initial event (`backend/app/models.py:1386-1392`). `backend/app/routers/donations.py:78-112,115-159,162-175` calls those service functions, but the legacy operator-confirm route directly updates the intent, writes audit, and commits; its semantics are projection-only.
- `backend/app/services/verification/service.py:269-326` currently reads intent facts before persistence, commits attempt setup in one store transaction, calls the reader outside the transaction, then applies the result in a second store transaction. `_apply()` checks in-flight ownership, verification version, and result-time ordering (`:371-415`). The final transaction must additionally reload authoritative intent facts and lifecycle state.
- `backend/app/services/verification/sql_store.py:938-1010,1014-1036` owns a separate engine connection and transaction per store context. `SqlUnitOfWork` accepts a supplied `Connection` (`:669-681`) but the ordinary store context opens, commits/rolls back, and closes it. New claims/confirmed states are refused before writes (`:790-839`); operator acceptance is disabled at the service and store boundary (`:1024-1053`). Preserve both protections.
- `backend/app/models.py:379-409,422-439` defines immutable historical `verification_output_claims`; `:1156-1189,1498-1515` defines separate canonical claims with unique output tuple and per-intent constraints. Those constraints/triggers are table-local; they do not enforce cross-table uniqueness. Lifecycle model triggers continue to deny the privileged event codes (`:1426-1431`).

### Proposed Manager API and Ownership
Place `SharedTransactionManager` beside the engine helpers in `backend/app/db.py`, constructed from the one configured URL using `immediate_sqlite_engine(database_url, foreign_keys=True, busy_timeout_ms=5000)`.

```python
with manager.write() as tx:
    conn = tx.connection
    session = tx.session
    uow = tx.verification_uow(store)  # borrowed; same conn
    # command stages ORM and/or UOW changes; it never commits
```

- `write()` connects once, calls `Connection.begin()` (whose engine event issues `BEGIN IMMEDIATE` before the first query), then creates a `Session` bound to that exact connection and makes a borrowed-connection verification UOW available. The manager/context is the sole owner of the physical transaction and connection.
- The Session joins the externally owned transaction using `join_transaction_mode="create_savepoint"`; it uses the same connection and no second connection. The manager releases or rolls back this Session savepoint and remains the sole owner of the root transaction. Commands do not call `Session.begin()`, `commit()`, `rollback()`, or `close()`; they use ORM reads/writes and flush only. The project requires SQLAlchemy `>=2.1`.
- The borrowed UOW receives the same `Connection`; it must not connect, commit, rollback, or close. It stages/flushes only. The manager flushes pending ORM rows first, flushes the UOW once in the established dependency order, releases the Session savepoint, then commits the root transaction once. If command work, either flush, savepoint release, or root commit fails, it rolls back the Session savepoint when active, rolls back the active root transaction once, closes the Session, then closes the connection. No nested manager context is permitted.
- The write context must reject/refrain from re-entering an already active transaction. Busy/locked failures become a typed retryable service error (verification currently maps `VerificationBusy` to 503); do not automatically retry a partially attempted command. Preserve operation-specific idempotency behavior.
- Return detached response DTOs or fully materialized values before the manager closes the Session; do not return ORM objects that need lazy access after close.

```mermaid
graph LR
R[Donation and verification commands] --> M[SharedTransactionManager]
M --> C[One BEGIN IMMEDIATE connection]
C --> S[Bound ORM Session]
C --> U[Borrowed Verification UOW]
C --> Q[Shared claim repository]
M --> D[One commit or rollback]
```

### Donation Command Integration Matrix
| Command | Manager requirement | Preserve/adjust |
|---|---|---|
| Create intent | Required: campaign check, intent, lifecycle, trigger-created initial event, receipt hash, and audit share one manager transaction. | Keep current response and hash-only receipt storage. Materialize response before Session close. |
| GET intent | Required because `get_donation_intent()` can expire and mutate lifecycle/status/audit. | Keep 404/expiry response semantics; use one serialized transaction for read/check/write. |
| Receipt verification | Required because receipt lookup can expire. Include any campaign fields needed for the response in the same command or return a DTO. | Receipt-token validation remains; no extra transaction may mutate expiry outside the manager. |
| Simulation confirmation | Required: conditional legacy-status update, lifecycle event/aggregate, and audit commit together. | Preserve `simulated_complete`/`none`; create no proof or output claim. |
| Legacy testnet operator confirmation | Required for its status update and audit, even though it remains projection-only. | Keep legacy token/schema/response behavior and no lifecycle/proof/claim write. Do not treat this route as manual-attestation acceptance. |
| Pure payment config/address checks and genuinely read-only lookups | May remain outside the manager. | Any read path that invokes expiration is not read-only and must use the manager. |

### Verification Two-Phase Flow
1. **Attempt start:** enter manager transaction; reload the intent via the same connection; validate current eligibility, expiry, creation height and immutable request facts; load/create verification record; apply lease/cooldown gate; create attempt with base version and request binding; set in-flight ownership; commit this start transaction. No reader call occurs inside it.
2. **Reader I/O:** call and parse the configured reader after the first transaction has closed. A failure is represented by the existing attempt-result pathway; no connection or transaction is held while waiting.
3. **Final application:** enter a new manager transaction; reload the intent, lifecycle, verification record and exact attempt; verify attempt is still current, unfinished/eligible as expected, not superseded, base versions still match, response freshness is not older than the last applied result, and current intent facts match the request binding. Validate proof in the dedicated service before writes. Query the shared claim boundary for output and intent conflicts across both tables before staging any proof/claim/lifecycle acceptance. Recheck lifecycle state/version and expiry in this transaction.
4. **Stale result:** mark the old attempt `stale_discarded` if it is still safe to finalize, but do not clear a newer attempt’s in-flight marker and do not write proof, claim, verification confirmation, or lifecycle event. Commit only the stale-attempt disposition; otherwise roll back on a conflict/error.
5. Keep `OutputClaimsUnavailable`, `supports_operator_acceptance = False`, generic privileged-event denial, and database guards in place until their proof-aware replacements receive separate approval. The manager is infrastructure, not authorization.

### Shared Claim Repository Contract
Proposed connection-bound API: `claim_output(conn, *, intent_id, identity, provenance, claimed_at) -> ClaimResult`; it neither opens a connection nor commits. Define typed provenance variants for reader acceptance, operator review of reader evidence, and manual operator attestation, each carrying the corresponding attestation reference. Validate that the row purpose, intent, output tuple, attempt/request binding, and claim origin agree; never infer type from actor labels or booleans.

- Under the manager lock, check `verification_output_claims` and `donation_output_claims` by both `(txid, output_pool, output_index)` and `intent_id`. Any match is a conflict unless the caller has already validated an exact idempotent replay; the repository itself must not convert a legacy claim into a canonical one.
- Insert only one new row into `donation_output_claims`; never write the legacy table, dual-write, copy historical rows, or relabel them. A failed/missing table or proof lookup is fail-closed. Preserve every legacy row and its provenance untouched.
- The current service/store claim writers remain disabled. Adding this contract does not enable them.
- Cross-table checks in the repository are race-safe only if every application writer uses this same manager and both tables are in the same SQLite database. For database-level symmetric protection against another SQL insertion path, add `BEFORE INSERT` checks in both table directions; SQLite cannot express a cross-table unique constraint.

### Migration and Data Boundary
The manager and repository API alone require no migration: 0007 already supplies the canonical proof/lifecycle structures in the reviewed baseline. To make cross-table uniqueness a database-enforced invariant, plan a new additive migration after 0007 (provisionally 0008) plus matching model trigger metadata. Its read-only preflight must detect tuple and per-intent collisions and refuse before DDL; it may add only symmetric insert guards and must not inspect, copy, update, delete, rename, or reinterpret historical claim rows. Do not inspect or assume live revision/data state. Leave 0001–0007 unchanged. Until that migration is separately authorized and safely validated, the shared repository and interim fail-closed writer gates are the application boundary.

### Failure, Replay, and Concurrency Rules
- One manager transaction contains all ORM, verification UOW, proof, canonical claim, lifecycle event, and related audit writes for that command. Any failure rolls all of them back; the already committed attempt-start phase is intentionally separate from final-result application.
- `BEGIN IMMEDIATE` serializes writers only when they use the same SQLite database. A second same-output claimant waits or gets busy; after acquiring the lock it sees the first claim and conflicts. Unique constraints remain the final same-table barrier; symmetric triggers/repository checks enforce cross-table policy.
- Preserve existing expiry repetition and status-CAS semantics. Do not promise idempotent intent creation or change legacy operator-confirm conflict behavior without a separate product decision. Keep operator authentication before idempotency replay if acceptance is later enabled. Replays must return the stored result only after request/proof/claim identity validation; same key with changed payload conflicts.
- If a reader returns after another attempt supersedes it, persist only a stale-discard outcome; never allow it to claim an output or update current lifecycle/accounting state. Busy/locked errors do not trigger automatic retries.

### Implementation File Manifest
**Required for manager and wiring:**
- `backend/app/db.py` — manager, write context, immediate engine, shared Session and borrowed-UOW factory.
- `backend/app/main.py` — create manager from `settings.database_url`, expose it to app commands, and dispose its engine on lifespan shutdown; do not construct/activate a production reader.
- `backend/app/routers/donations.py` — pass manager/context to all write-capable donation routes and keep the legacy confirmation semantics projection-only.
- `backend/app/services/donation_application.py` — remove independently owned `Session.begin()` boundaries; route create/simulation/read-triggered expiry through manager context and DTO results.
- `backend/app/services/verification/service.py` — own the two manager transactions around reader I/O and perform final freshness/state checks against reloaded facts.
- `backend/app/services/verification/sql_store.py` — remove independent connection ownership from shared operations; expose borrowed UOW and preserve current fail-closed guards.
- New `backend/app/services/donation_claims.py` — typed, connection-bound dual-table checks and canonical-only insertion contract.

**Conditional for complete structural enforcement or unresolved lookups:**
- `backend/app/models.py` and new `backend/migrations/versions/0008_cross_store_output_claim_guards.py` — symmetric cross-table insert triggers and schema metadata, only if database-level defense in depth is approved; no historical rows changed.
- `backend/app/services/verification/intents.py` — required if its current source cannot reload authoritative intent facts through the borrowed connection; this file was not in the allowed investigation manifest, so its precise change is not established.
- `backend/app/routers/verification.py` — only if the manager is injected directly at the route or receipt-token reads are moved; current service lookup through app state can remain.
- New focused test sources for manager ownership, claim conflicts, migration preflight and rollback; author/run only with separate authorization.
- `backend/app/config.py` — only if a configurable busy timeout is approved; the existing immediate-engine helper accepts a timeout and defaults to 5000 ms.

**Remain untouched:** migrations 0001–0007; historical `verification_output_claims` rows; production feature flags and reader wiring; no trust anchors/finality/manual-evidence policy; no frontend or accounting projections in this manager phase.

# Validation

### Later Synthetic SQLite Validation Plan (Not Run)
Use disposable temporary SQLite databases only after separate authorization; no live database, project `.data`, startup, or production feature is involved.

- **Connection identity/ownership:** assert `tx.connection`, `tx.session.connection()`, and `tx.verification_uow(store)._conn` are the same SQLAlchemy Connection/DBAPI connection. Instrument savepoint and root transaction commit/rollback/close so the manager resolves the root transaction exactly once and borrowers never do.
- **Immediate begin/configuration:** record SQLAlchemy connection events and assert `BEGIN IMMEDIATE` precedes the first `SELECT` or write. On that same connection verify foreign keys are enabled and `busy_timeout` equals the selected setting.
- **Atomic donation commands:** with synthetic schema and trigger-created lifecycle events, inject failures after intent, lifecycle, audit, simulation status, and expiry event stages; assert full rollback. Verify response DTOs remain usable after the manager closes the session.
- **Verification phases:** assert the attempt-start transaction commits before reader invocation and no connection remains checked out during reader I/O; final apply uses a new manager transaction and reloads current intent, attempt, verification version, lifecycle version and state. Inject a superseding attempt and stale result; confirm it cannot change the active attempt or create proof/claim/lifecycle writes.
- **Dual-table claim boundary:** test tuple and intent collisions in each direction (`verification_output_claims` ↔ `donation_output_claims`), typed-origin/proof mismatch, missing tables/records, and unchanged legacy rows. Concurrent claim attempts on two connections to the same scratch file must yield one claim and one conflict or a typed busy result, never two successful claims.
- **Rollback and replay:** inject a failure after proof/claim staging and before commit; compare all touched rows before/after. Verify same-key/same-payload replay returns only the validated prior outcome and changed-payload reuse conflicts. Keep current operator acceptance disabled and confirm manager setup alone does not bypass its gate.
- **Migration, if approved:** 0008 preflight refuses pre-existing synthetic cross-table tuple/intent conflicts without DDL or row changes; successful install enforces both insert directions; injected DDL failure rolls back the migration.

### Limits and Open Validation Dependencies
No runtime behavior is established by this design. Confirm external-transaction Session savepoint/close semantics against the required SQLAlchemy `>=2.1`; prove both layers use the same configured database URL without inspecting any live file; verify lock/busy translation and event-trigger ordering synthetically. Existing source does not prove a production verification-service construction path, and the actual `IntentSource` persistence wiring is outside the allowed inspection manifest.

# Delivery Steps

### ✓ Step 1: Add the shared immediate transaction manager
`db.py` exposes one manager-owned connection and transaction context that can lend the same connection to ORM and verification persistence.
- Build the manager on the existing immediate SQLite engine helper with foreign keys enabled and a defined busy timeout.
- Expose the active `Connection`, an externally bound ORM `Session`, and a borrowed-connection UOW factory.
- Make the manager the sole commit/rollback/close owner; prohibit nested manager transactions and borrower commits.
- Wire manager creation/disposal in `main.py` without constructing or enabling production verification.

### ! Step 2: Route donation and verification writes through the manager
`donation_application.py` and the verification store/service use manager-owned transactions while preserving reader I/O and current fail-closed gates.
- Move create, simulate, GET/receipt-triggered expiry, and legacy projection-only confirmation writes into manager contexts.
- Split verification into manager-owned attempt-start and final-apply transactions with reader I/O between them.
- Reload intent, attempt, verification and lifecycle facts in each write phase; ensure stale results cannot mutate current state.
- Keep claim-dependent confirmation and operator acceptance disabled until separate proof-aware authorization.

###   Step 3: Define the shared canonical claim boundary
All future claim commands use one connection-bound repository that checks both stores and only inserts new canonical claims.
- Add typed reader, operator-review, and operator-manual provenance inputs with exact attestation/intent/output matching.
- Check both claim tables by output tuple and intent; treat unvalidated existing rows as conflicts and never rewrite historical claims.
- If schema-level cross-table enforcement is approved, add model triggers and an additive 0008 preflight/install migration that refuses existing collisions without changing rows.

###   Step 4: Validate ownership, atomicity, and conflict behavior synthetically
Disposable SQLite checks demonstrate one root transaction, correct lock ordering, full rollback, stale-attempt rejection, and cross-table uniqueness.
- Verify connection identity, `BEGIN IMMEDIATE` before the first query, foreign-key and busy-timeout settings, and exactly one manager commit/rollback.
- Inject donation and verifier write failures; test stale results and concurrent output collisions with synthetic data only.
- Add migration refusal/success/rollback checks only if 0008 is approved; do not run any validation without separate authorization.