# VEILCARE E2.3.3 Stage 0: Compatibility and Source Audit

**Audit date:** 2026-12-15  
**Scope:** Read-only source/documentation audit; no tests, services, migrations, or database operations.  
**Verified Git HEAD:** `a9530d7f0dfc3bdad7648aa689fed8fc966e1ae2`  
**Source migration head:** `0003_output_claims` (derived from revision metadata; no database was queried).

## 1. Executive verdict

**SOURCE COMPATIBILITY READY; FINAL SQL DESIGN READY FOR REVIEW; STAGE 1 NOT AUTHORIZED**

The source provides suitable foundations for E2.3.3: SQLite-only persistent verification,
`BEGIN IMMEDIATE` transactions with foreign keys, permanent SQL output claims, frozen migration
0003 triggers, typed integrity errors, explicit migration administration, and a disabled
production verification service. No operator-acceptance API, per-operator identity/credential
tables, or SQL acceptance path currently exists. Implementing E2.3.3 therefore requires a new
revision and new service/store, CLI, retention, API, and test work; none can be inferred from the
legacy shared token or test-only in-memory store.

The superseded Stage 0 blockers have been resolved in the authoritative architecture and
implementation plan:

1. **Claim reuse is resolved.** Reuse requires an already-set exact record pointer and an exact
   same-intent permanent claim; an unset or inconsistent pointer fails closed. Migration 0003
   compatibility remains as documented in `docs/implementation/E2_3_3_FINAL_SQL_DESIGN_SPEC.md`.
2. **The HTTP status/error mapping is approved.** Route/path/payload shape and public
   error-code names remain separately provisional and must pass implementation compatibility
   review.

Additional lifecycle, digest, timestamp, credential-rotation, and SQL predicate corrections are
represented by the final design spec. They are design decisions, not evidence of implemented
migration 0004 code. No source migration 0004 exists.

The source migration head is verifiable from checked-in revision metadata only. The applied
revision of any database was intentionally not inspected. No tests were run, and no test baseline
is asserted.

## 2. Files inspected

All paths below are repository-relative and were read as source text; this list excludes protected
data and secret files.

**Approved planning documents**

- `docs\architecture\E2_3_3_OPERATOR_ACCEPTANCE_PLAN.md`
- `docs\implementation\E2_3_3_IMPLEMENTATION_PLAN.md`

**Migrations and persistence**

- `backend\migrations\versions\0001_baseline.py`
- `backend\migrations\versions\0002_verification_state.py`
- `backend\migrations\versions\0003_output_claims.py`
- `backend\migrations\env.py`
- `backend\app\models.py`
- `backend\app\db.py`
- `backend\app\migrations.py`
- `backend\app\db_admin.py`

**Verification, retention, API, and configuration**

- `backend\app\services\verification\service.py`
- `backend\app\services\verification\state.py`
- `backend\app\services\verification\sql_store.py`
- `backend\app\services\verification\idempotency.py`
- `backend\app\services\verification\integrity.py`
- `backend\app\services\verification\retention.py`
- `backend\app\services\identity\sdjwt_service.py`
- `backend\app\routers\verification.py`
- `backend\app\routers\donations.py`
- `backend\app\schemas.py`
- `backend\app\main.py`
- `backend\app\config.py`

**Test configuration and relevant existing tests (source inspection only)**

- `backend\tests\conftest.py`
- `backend\tests\test_migrations.py`
- `backend\tests\test_output_claims_processes.py`
- `backend\tests\test_output_claims_schema.py`
- `backend\tests\test_verification_sql_store.py`

## 3. Architecture and implementation-plan consistency

| Requirement | Source/plan comparison | Audit result |
|---|---|---|
| Operator identity and credentials | Both documents propose opaque identity and credential records, one active acceptance-capable operator for the MVP, no client-provided identity, and no raw credential persistence. No such model or service exists in source. | Aligned as future work; no current implementation. |
| Credential lifecycle | The plan limits rotation to an existing, still-authorized identity; disabling blocks acceptance until explicitly authorized enable; revocation is terminal; replacement identity creation after terminal revocation requires separate approval. Architecture Section 19 marks replacement details provisional and requiring approval, notwithstanding the provisional replacement path discussed in Section 6. | Consistent if Section 19's approval requirement controls. Keep replacement out of Stage 1 unless separately approved. |
| Credential format and authentication | Architecture and plan agree on a 32-byte random secret, canonical `vcop1_` base64url representation, domain-separated SHA-256 digest, and authentication/authorization inside the acceptance transaction before replay. | Aligned proposal; no per-operator authentication exists. |
| Idempotency | Both retain the globally unique 0002 request `key_hash`, authenticate before lookup, replay only for the same operator and canonical request, reject changed ownership/parameters, and persist no raw key. | Aligned proposal; current resolver has no operator identity or output tuple in its idempotency parameters. |
| Verifier provenance | Both require the acceptance audit source attempt to equal the current persisted `last_result_attempt_id`, be finished and same-intent, and exactly match `seen_*` and the accepted tuple. Neither claims this is enforced by 0003. | Aligned proposal; current pointer is not a foreign key and no trigger binds it to `seen_*`. |
| Permanent claim authority | Both retain SQL claims as the only production authority and prohibit transfer/release. The implementation plan and later architecture corrections require pointer-plus-claim equality for reuse. | **Resolved by the pointer-qualified architecture correction.** |
| Acceptance ordering | Both documents use acceptance, attribution, request, claim if validly needed, record update, event, pre-commit validation, then commit. 0003 supports the new-claim and already-pointer-matched cases; it does not support a pre-existing claim with an unset pointer as a general reuse case. | Ordering is conditionally compatible; reuse condition must be made unambiguous in the authoritative architecture. |
| Rollback and uncertain commit | Both require whole-transaction rollback on pre-commit/constraint failure, success only after commit, and same-key authenticated reconciliation after an uncertain result. | Existing store does whole-transaction rollback on ordinary failures, but does not implement E2.3.3's explicit pre-commit checks or a distinct uncertain-commit result protocol. |
| Retention | Both require acceptance-audited attempts to be excluded from selection and deletion, even after they stop being current pointers. | Future change required; current retention has no audit-reference exclusion. |
| Downgrade | Both require fail-closed checks before destructive DDL and refusal when acceptance/event/operator/audit data exists. | Future 0004 downgrade logic and tests required. Existing runner has read-only preflight and migration-transaction downgrade checks for declared tables. |
| Production disablement | Both keep the verification service unset, prohibit automatic operator provisioning/migration, and require separate activation approval. | Verified in `main.py`; acceptance cannot be activated by this stage. |
| API details | Architecture Sections 5 and 11 approve the HTTP status mapping and keep route, request/response shape, field names, and public error-code names provisional. | HTTP status mapping is resolved; route/payload compatibility remains a prerequisite before API implementation. |

## 4. Migration 0003 compatibility findings

The checked-in chain is linear: `0001_baseline` → `0002_verification_state` →
`0003_output_claims` (`revision` / `down_revision` declarations in the three revision files).
There is no 0004 migration in the inspected source inventory. The source head is therefore
`0003_output_claims`; the actual revision stored in any database is unknown.

Migration 0002 defines the persisted verification record, attempts, events, and operator requests
(`backend\migrations\versions\0002_verification_state.py:49-168`):

- `donation_verifications.last_result_attempt_id` is a nullable `String(36)` with **no foreign
  key** (`:57-91`).
- `verification_attempts` stores intent, finished/outcome/status, and candidate tuple
  (`:96-136`).
- `verification_events` stores intent, time, actor, action, from/to state and reason. It has actor
  and action checks but no event-version or operator-request column, and 0002/0003 add no event
  immutability trigger (`:138-151`).
- `verification_operator_requests.key_hash` is globally primary-keyed and stores decision,
  expected/result versions and outcome (`:153-168`).

Migration 0003 creates `verification_operator_acceptances`, `verification_output_claims`, the
parent-pointer unique index, and the following 15 triggers (`backend\migrations\versions\
0003_output_claims.py:71-160`; corresponding model DDL is in
`backend\app\models.py:350-505`):

| Trigger | Actual condition/effect | Rows/ordering dependency |
|---|---|---|
| `tg_voc_provenance` | On claim insert, verifier provenance must be a finished, applied, confirmed attempt with matching intent/tuple; operator provenance must resolve to a matching accepting request and acceptance. | Operator request and acceptance must already exist. |
| `tg_voc_no_update` | Rejects any claim update. | None. |
| `tg_voc_no_delete` | Rejects any claim delete. | None. |
| `tg_voa_insert` | Rejects if request already exists; requires intent in `review`, exact `seen_*` tuple, and either no claimed pointer or a pointer equal to the accepted tuple. | Existing record must be in review. It does not validate source-attempt provenance. |
| `tg_voa_no_update` | Rejects any acceptance update. | None. |
| `tg_voa_no_delete` | Rejects any acceptance delete. | None. |
| `tg_vor_insert` | Requires an existing review record at `expected_version`, `result_version = version + 1`, and valid outcome. Decline requires `expired` and no acceptance; accept requires `confirmed` and a matching acceptance/seen tuple. | Acceptance must precede an accepting request. **It does not require a claim or operator attribution audit.** |
| `tg_vor_no_update` | Rejects any request update. | None. |
| `tg_vor_no_delete` | Rejects any request delete. | None. |
| `tg_va_claim_frozen` | Rejects attempt update when a claim references it as `attempt_id`. | Protects only verifier-claim provenance, not a future audit-only source reference. |
| `tg_va_claim_kept` | Rejects attempt deletion when a claim references it as `attempt_id`. | Same limitation as above. |
| `tg_dv_claim_insert` | Rejects inserting a verification record already confirmed, with a claim pointer, or with a confirmation method. | Records begin unconfirmed/unclaimed. |
| `tg_dv_claim_update` | Prevents a confirmed record without claim/method; freezes an existing claim pointer; requires any non-null pointer to have an exact same-intent claim; allows confirmation only through verifier or operator evidence matching the request/acceptance. On a first pointer assignment, the operator branch requires a matching operator claim tied to the request. | Claim must exist before record update; an existing pointer may be retained only if unchanged. |
| `tg_dv_identity_insert` | Rejects malformed seen-output storage classes/ranges. | None. |
| `tg_dv_identity_update` | Rejects malformed seen/claimed output storage classes/ranges. | None. |

Foreign-key timing in 0003 (`:234-270`):

- Acceptance `key_hash -> verification_operator_requests.key_hash` is
  `DEFERRABLE INITIALLY DEFERRED`; acceptance `intent_id -> donation_verifications.intent_id` is
  immediate.
- Request `intent_id -> donation_verifications.intent_id` is immediate.
- Claim intent, attempt, and operator-request references are immediate when present. Its composite
  `fk_voc_pointer` to the record's `(intent_id, claimed_*)` key is deferred until commit.
- The pointer's unique parent index is required for that composite FK.

The migration runner uses one `BEGIN IMMEDIATE` transaction and disables FK enforcement during
migration DDL, then executes `PRAGMA foreign_key_check` after each revision step before the
transaction can complete (`backend\migrations\env.py:8-13,29-47`;
`backend\app\migrations.py:118-141`). Revision 0003 also reruns upgrade preflight inside its
transaction and refuses unsafe existing confirmations rather than reconstructing claims
(`0003_output_claims.py:163-225,226-239`). Existing 0002/0003 downgrades declare tables that must
be empty (`0002_verification_state.py:33-38,172-185`;
`0003_output_claims.py:54,280-293`). A 0004 downgrade must add its own semantic preflight before
destructive DDL; a table-count-only declaration is not enough for event/request/claim conditions.

### Trigger-order analysis

The proposed order is compatible with actual 0003 under the following conditions:

1. **Acceptance:** insert while the record is in review with exact `seen_*`, before request.
2. **Attribution audit:** proposed 0004 only; acceptance and referenced identity, credential, and
   source attempt must already exist. Its request FK must be deferred if request insertion is later.
3. **Request:** insert after acceptance/audit; 0003 validates review/version and acceptance but
   does not require a claim.
4. **Claim:** insert after request only if there is no existing claim and the record pointer is
   unset. The claim provenance trigger needs request and acceptance.
5. **Record update:** after the required claim exists; the update sets/retains the pointer and
   satisfies the deferred claim-pointer FK.
6. **Event:** insert after record update; proposed 0004 trigger must validate the exact event link.
7. **Application pre-commit checks, then commit:** ordinary triggers run at statements, not commit;
   deferred FKs are checked at commit.

The attribution-before-request and claim-after-request dependencies are necessary because the
proposed 0004 request trigger will require attribution, while 0003's claim trigger requires both
request and acceptance. The event belongs last because its proposed trigger needs the updated
record plus request, acceptance, claim and attribution rows.

## 5. Existing models and service compatibility

### Models and verifier lifecycle

- `DonationVerification` contains state/version/row revision, `seen_*`, `claimed_*`,
  `last_result_attempt_id`, and timing fields (`backend\app\models.py:181-233`).
- `VerificationAttempt` persists the intent, attempt lifecycle and candidate result
  (`models.py:245-291`).
- `VerificationEvent`, `VerificationOperatorRequest`, `VerificationOperatorAcceptance`, and
  `VerificationOutputClaim` map the existing event/request/acceptance/claim schema
  (`models.py:294-402`). No identity, credential, lifecycle-event, or acceptance-attribution
  model exists.

`VerificationService._apply` stores each verifier attempt, applies the state machine, and updates
the persisted candidate when `decision.observe` is present (`backend\app\services\verification\
service.py:370-414`). When state is already `review`, the state machine returns `Decision(R)` without
changing `seen_identity` (`backend\app\services\verification\state.py:114-116`). The SQL store
records the latest result's attempt pointer when persisting a changed result
(`backend\app\services\verification\sql_store.py:395-420,656-663`). Consequently, a current
result attempt and remembered `seen_*` may differ; 0004 acceptance must compare all full tuples
and fail closed rather than infer that they match.

The existing service pieces that can be reused are the pure transition checks, candidate syntax
validation (`acceptable_identity`), state/version checks, idempotency key syntax/hash helpers, and
typed error base hierarchy. `resolve_review` currently checks idempotency before loading/checking
current state, then checks state/version and candidate. It has no authenticated operator, submitted
tuple, audit attribution, or source-attempt equality. It rejects SQL acceptance through
`supports_operator_acceptance` and stages no persistent acceptance (`service.py:457-502`).
SQL-backed acceptance remains explicitly disabled both there and in
`SqlVerificationStore` (`sql_store.py:561-580,757-780`); this is a safe starting guard, not an
implementation of E2.3.3.

### Transaction and connection management

The verification-specific engine uses `NullPool`, sets SQLite foreign keys on, applies the
configured busy timeout, disables the driver's implicit transaction management, and issues
`BEGIN IMMEDIATE` at transaction start (`backend\app\db.py:59-95`). The SQL store loads records
under that lock and performs row-revision compare-and-set updates (`sql_store.py:390-420,630-640`).
Its unit-of-work flush writes records/attempts/requests/claims/events in an existing order, but
explicitly refuses review-to-confirmed operator acceptance (`sql_store.py:561-663`).

`_Transaction.__exit__` flushes and commits on clean exit, rolls back ordinary exceptions, and
translates database failures (`sql_store.py:669-743`). E2.3.3 still needs explicit same-transaction
pre-commit semantic SELECTs and careful handling of a commit exception whose outcome may be
uncertain. Existing rollback/translation alone does not establish the proposed idempotent
reconciliation contract.

The application's ordinary SQLAlchemy engine only enables SQLite foreign keys; it is not the
verification engine's `BEGIN IMMEDIATE` engine (`db.py:19-31,59-95`). The web application's legacy
write path therefore has no E2.4 cross-path serialization guarantee. Keep that limitation explicit.

### Existing authorization

There is no per-operator authentication or authorization subsystem. `VEILCARE_OPERATOR_TOKEN` is a
single shared token used by the distinct `testnet_manual` donation confirmation route
(`backend\app\config.py:33-65`; `backend\app\routers\donations.py:160-182`); it cannot establish
which person accepted a verifier-observed output and must not be reused. SD-JWT identity credentials
are unrelated (`backend\app\services\identity\sdjwt_service.py`).

`create_app` sets `verification_service = None`; the lifespan performs schema checks, initializes
the application engine and loads/creates the separate issuer key (`backend\app\main.py:39-70`).
Production operator acceptance is not wired. No service startup was performed.

## 6. Claim reuse compatibility analysis

The implementation plan's pointer-qualified rule is required by 0003:

- `tg_voa_insert` permits acceptance only when the record pointer is NULL or already equals the
  accepted tuple (`0003_output_claims.py:90-97`).
- `tg_dv_claim_update` requires an exact claim row for a non-NULL pointer. If the old pointer is
  NULL and the update first assigns one, the operator-confirmation branch requires an operator
  claim whose `operator_request` is the current request (`:132-154`).
- Claim rows have a unique output tuple primary key and `UNIQUE(intent_id)`; a pre-existing row
  cannot be replaced with a second claim (`:247-270`).
- The existing test `test_operator_reconfirmation_reuses_the_claim` demonstrates the supported
  same-intent case: the record already has a pointer to the verifier-owned permanent claim before
  it returns to review (`backend\tests\test_output_claims_schema.py:560-573`).

Thus:

| Existing state before acceptance | Compatible with 0003? | Required behavior |
|---|---|---|
| No claim; record pointer unset | Yes, for a new claim inserted after request and before record update. | Create claim, then update pointer. |
| Exact claim belongs to this intent and record pointer already equals exact tuple | Yes, including a prior verifier claim on reconfirmation. | Reuse without inserting another claim; preserve original claim provenance. |
| Claim exists but record pointer is unset | No general reuse path. A first pointer update requires a current-request operator claim; duplicate tuple insertion is impossible. | Fail closed; do not repair or bypass 0003. |
| Pointer and claim disagree, pointer lacks its claim, or claim belongs to another intent | No. | Fail closed. |

**Approved architecture decision:** Pointer-qualified reuse is resolved and requires an
already-set exact pointer plus an exact same-intent permanent claim. An unset pointer with a
pre-existing claim fails closed; migration 0003 is not modified.

## 7. Retention and audit compatibility

Retention is an explicit `python -m app.db_admin prune-verification` operation; it is not scheduled
or run at startup (`backend\app\services\verification\retention.py:1-26`). `_select` considers
final-state intents, old finished/superseded unchanged attempts, in-flight status and the three
record pointers (`:88-120`). The final delete is performed under a separate `BEGIN IMMEDIATE`
transaction after re-selection/digest checks (`:183-224`); the current recheck does not query any
acceptance-audit table.

Verification events and operator requests are explicitly retained; verification attempts may be
pruned when eligible. 0003 additionally freezes only attempts referenced by
`verification_output_claims.attempt_id` (`0003_output_claims.py:119-125`). Neither protects a future
source attempt referenced only by an acceptance audit. 0004 must therefore:

- exclude every `verification_operator_acceptance_audit.source_attempt_id` from deterministic
  selection, regardless of whether it remains a current record pointer;
- repeat the exclusion in the locked deletion/recheck path; and
- prevent update and delete of an audited attempt with statement-time triggers.

The proposed FK supplies row existence and may make deletion fail when FK enforcement is enabled;
it is not a retention policy and must not replace the explicit selection/deletion protection.
Acceptance and operator audit rows also need immutable/delete-refusal constraints. No such rows or
references exist in current source.

## 8. API compatibility findings

`backend\app\routers\verification.py:23-85` exposes only donor recheck. It requires the wallet
verification setting and configured service, rejects request bodies/query parameters, authenticates
with a receipt token, and maps known service error codes through `_STATUS_BY_CODE`. There is no
operator acceptance endpoint or operator API schema. The existing donation operator route
(`routers\donations.py:160-182`) is a separate legacy `testnet_manual` path, accepts a txid-only
body, and uses the shared token; it is not compatible evidence for this feature.

Compatibility points requiring implementation review (not invented here):

- The architecture approves the HTTP status mapping below, but the route, request/response shape,
  field names, and public error-code names remain provisional.
- Approved HTTP status mapping:
  malformed request or invalid format 400;
  missing, invalid, disabled, or revoked credential 401;
  intent not found 404;
  expected client-resolvable eligibility/version/state conflict 409;
  unexpected persistence, integrity, trigger, invariant, or unknown internal failure 500;
  temporary SQLite busy/unavailable 503;
  successful acceptance or permitted authenticated replay 200.
- The new endpoint must be disabled when its SQL service is unconfigured and must not inherit the
  legacy shared-token authorization.
- Existing `_STATUS_BY_CODE` maps `verification_state_conflict` to 409 and
  `verification_state_invalid` / unknown integrity errors to 500. The architecture's proposed
  behavior says unexpected persistence/state conflicts should be 500. Decide a new endpoint's
  mapping without silently changing donor-recheck behavior.
- Authentication failures must not reveal operator existence or idempotent results. The accepted
  tuple, raw credential, raw key, SQL detail and driver text must not leak into responses/logs.
- The request body may include the exact output tuple under the proposal, unlike the existing
  review resolver. The SQL service must still compare it with persisted candidate/provenance.

## 9. Test-isolation findings

No tests were run. The current backend autouse fixture in
`backend\tests\conftest.py:47-97` computes a before/after fingerprint of
`backend\.data\veilcare.db`; when that path exists, `_demo_fingerprint()` calls `Path.read_bytes()`
(`:53-60,81-97`). This reads the protected database file even though the fixture also monkeypatches
SQLite connections to refuse that database (`:82-90`). Therefore running tests in this checkout
would violate the absolute no-access rule before a test-specific temporary DB can make the suite
safe. The test-specific “guard blocks every access path” test also exercises protected-path
connections from source (`backend\tests\test_migrations.py:746-765`); it was not run.

Future backend tests require an approved disposable source-only checkout with:

- no `backend\.data` directory and no protected issuer key;
- no copying of protected data/key files and no weakening/bypassing the existing guard;
- all tests pointed at disposable synthetic temporary SQLite databases;
- no service startup or migration command against protected paths.

The current tests do have reusable synthetic fixtures and migration/claim/process tests, but their
presence does not make this checkout safe to execute. Existing process tests cover competing
verifier claim writers and termination after claim insertion before commit, not E2.3.3 operator
acceptance, auth, source attribution, event attribution, or lost-response behavior
(`backend\tests\test_output_claims_processes.py:1-14,53-149`). Existing SQL tests assert acceptance
is refused (`test_verification_sql_store.py:248-310`). These tests are evidence of current coverage
only; none were executed in this audit.

## 10. Blockers and required corrections

1. **No migration 0004 implementation exists.** This is the expected preimplementation state.
   The Stage 0 source audit and final SQL design review do not authorize implementation.
2. **Route/payload compatibility remains provisional.** Route/body/success shape and public code
   names require implementation-level compatibility review. The HTTP status mapping is approved and
   must not be weakened.
3. **No applied-database/test baseline is available safely.** Database applied revision and current
   test results must not be obtained in violation of the protection boundary.
4. **Replacement identity remains separately approval-gated.** It is not a Stage 1 implementation
   item.

The original claim-reuse and API-status blockers are superseded by later approved architecture
clarifications. No source 0004 SQL implementation is present or claimed.

## 11. Recommended Stage 1 implementation sequence

The literal proposed SQL design is in
`docs/implementation/E2_3_3_FINAL_SQL_DESIGN_SPEC.md`. It is design-only and does not authorize
creation or execution of migration 0004.

This sequence is conditional on resolving the blockers above and receiving implementation
authorization. It is not authorization to begin Stage 1.

1. **Freeze implementation inputs:** retain the approved pointer-qualified claim rule and HTTP
   status mapping; complete implementation-level route/payload/error-code compatibility review;
   review exact 0004 table/column/FK/index/trigger names and downgrades. Keep identity replacement
   out of scope unless separately approved.
2. **Build 0004 schema and migration tests:** leave 0001-0003 unchanged; add the proposed identity,
   credential, lifecycle, acceptance-attribution tables, event request link and semantic triggers.
   Add upgrade preflight for unsafe historical acceptance-shaped events and acceptance state. Add
   fail-closed downgrade preflight before any destructive DDL, all within the migration transaction.
   Test FK timing and post-revision `foreign_key_check` on synthetic SQLite only.
3. **Implement identity lifecycle and credential parsing:** add one-time local bootstrap and
   authorized lifecycle operations, exact credential encoding/digest, immutable lifecycle events,
   and safe one-time secret display after commit. Do not expose a route or provision on startup.
4. **Implement SQL acceptance transaction:** authenticate and authorize before replay; validate
   source-attempt pointer and exact tuple; apply the approved pointer-qualified claim handling;
   perform the verified 0003-compatible write order; add 0004 event/audit triggers and repeat
   semantic checks before commit; roll back the whole transaction on any failure.
5. **Extend retention and failure classification:** protect audited attempts both in selection and
   locked delete rechecks; add attempt update/delete refusal; map only exact new constraint/trigger
   identifiers to fixed typed errors with redacted logs.
6. **Add API only after approval:** keep service unset by default, preserve existing route behavior,
   add authenticated acceptance route and approved response/error contract, with auth-before-replay
   and no raw secrets in logs/responses.
7. **Run isolated verification and independent review:** only in an approved source-only checkout
   without protected files; use synthetic DBs for migration, trigger, lifecycle, rollback,
   concurrency, process termination, retention and API tests. Perform independent review before any
   separate production-activation decision.

## 12. Definition of DoD for Stage 0

- [x] Architecture and implementation plan read and compared.
- [x] Source migration head identified from checked-in metadata as `0003_output_claims`; applied
      database revision not inspected.
- [x] Relevant 0003 triggers, FK timing, service/store, retention, API, CLI and test-guard source
      inspected.
- [x] Approved pointer-qualified claim reuse documented and reconciled.
- [x] Approved HTTP status mapping documented separately from provisional route/payload decisions.
- [x] Recommended conditional Stage 1 sequence documented.
- [x] No backend tests, database operations, migrations, or services run.
- [x] Only this audit report was created; no existing source/document was modified.

## 13. Safety confirmation

`backend\.data\veilcare.db` and `backend\.data\issuer_key.jwk.json` were never opened, read,
inspected, hashed, fingerprinted, copied, backed up, migrated, or otherwise accessed. No tests,
application startup, migration command, database administration, or service was run. No wallet,
key, seed phrase, viewing key, real Zcash network, or transaction was used. No application code,
migration, test, configuration, approved planning document, or Git metadata was modified. The only
created file is `docs\implementation\E2_3_3_STAGE_0_COMPATIBILITY_AUDIT.md`.
