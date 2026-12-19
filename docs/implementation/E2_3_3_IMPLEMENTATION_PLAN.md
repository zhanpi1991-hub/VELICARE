# E2.3.3 Implementation Plan: Persistent Operator Acceptance

**Status:** Planning only. This document authorizes no implementation, migration, service startup,
or production activation. The approved architecture proposal
(`docs\architecture\E2_3_3_OPERATOR_ACCEPTANCE_PLAN.md`) is authoritative; where this plan and
the proposal differ, the proposal controls.

## 1. Executive summary

E2.3.3 will add persistent, authenticated, attributable operator acceptance of one exact
verifier-observed output, atomically bound to a review-to-confirmed transition and permanent SQL
claim. Implementation must preserve frozen migrations 0001-0003, keep SQLite as the sole target,
and keep production verification/acceptance disabled.

The current SQL store already provides `BEGIN IMMEDIATE`, row-revision compare-and-set, durable
output claims, typed integrity failures, and explicit refusal of SQL-backed acceptance. E2.3.3
therefore extends the current SQL transaction path; it must not replace SQL ownership with a process
registry or route around the store's safety checks.

The central implementation risks are the acceptance transaction's ordered trigger dependencies,
semantic binding of the source attempt and transition event, credential lifecycle races, and
retention of audited attempts. Every implementation stage requires synthetic temporary SQLite
databases and focused failure tests. Do not activate production acceptance as part of this phase.

## 2. Verified baseline

### Repository and migration state

- Expected source revision is `0003_output_claims`, following
  `0002_verification_state` and `0001_baseline`: revision metadata is in
  `backend\migrations\versions\0001_baseline.py:19-22`,
  `0002_verification_state.py:3-4`, and `0003_output_claims.py:3-4,48-51`.
  This is the **source migration head**; no protected database was queried for its applied
  revision.
- There is no `alembic.ini`. `backend\migrations\env.py:1-13,29-47` requires a programmatically
  supplied URL and describes a single `BEGIN IMMEDIATE` migration transaction. Migration
  connections have foreign-key enforcement off; `backend\app\migrations.py:118-141` runs
  `PRAGMA foreign_key_check` after each revision step and aborts the transaction on violations.
- Normal migration administration is explicit, backup/preflight guarded, and separate from
  startup (`backend\app\migrations.py:1-10,263-275,618-626,740-752`;
  `backend\app\db_admin.py:108-152,185-203`). Application startup refuses to upgrade an existing
  behind-head database (`backend\app\main.py:42-50`).

### Schema and integrity

- `backend\app\models.py:181-233` models `donation_verifications`, including `version`,
  `row_revision`, `seen_*`, `last_result_attempt_id`, and claim fields. The result-attempt pointer
  is a nullable string, not a foreign key. Its DDL is frozen in
  `backend\migrations\versions\0002_verification_state.py:50-91`.
- `backend\app\models.py:245-291` and
  `backend\migrations\versions\0002_verification_state.py:96-136` describe persisted attempts.
  `verification_events` has intent, timestamp, actor, action, state endpoints and reason, but no
  event-version column or operator-request link (`models.py:294-313`;
  `0002_verification_state.py:138-151`).
- Migration 0003 is frozen and adds permanent output claims and operator acceptances. The claim
  table uses the output tuple as its primary key and `UNIQUE(intent_id)`; the claim-to-record-pointer
  FK is deferred (`backend\app\models.py:372-402`;
  `backend\migrations\versions\0003_output_claims.py:234-270`).
- The 15 migration-0003 triggers are defined at
  `backend\migrations\versions\0003_output_claims.py:71-160`: `tg_voc_provenance`,
  `tg_voc_no_update`, `tg_voc_no_delete`, `tg_voa_insert`, `tg_voa_no_update`,
  `tg_voa_no_delete`, `tg_vor_insert`, `tg_vor_no_update`, `tg_vor_no_delete`,
  `tg_va_claim_frozen`, `tg_va_claim_kept`, `tg_dv_claim_insert`, `tg_dv_claim_update`,
  `tg_dv_identity_insert`, and `tg_dv_identity_update`. These validate the rules recorded in the
  approved proposal, but do **not** bind an operator acceptance to a verifier source attempt or
  attribute a transition event to an operator request.
- `backend\app\services\verification\integrity.py:1-20,36-61,109-142` classifies known SQLite
  integrity failures using fixed schema/trigger identifiers and safe labels. New 0004 constraints
  and trigger messages will need deliberate, exact classifier and API mapping updates.

### Service, store, API, authorization, and CLI

- `backend\app\services\verification\state.py:41-69,114-162` owns the pure state machine.
  Operator transitions allowed by the model are `review -> confirmed` and `review -> expired`;
  E2.3.3 must add only the approved acceptance path and preserve decline behavior.
- `backend\app\services\verification\service.py:213-228,244-257,268-325,370-414,457-502`
  validates the in-memory candidate, persists verifier results through the store abstraction, and
  implements review resolution. The current review resolver checks state/version and key
  idempotency, but accepts without a caller tuple and does not perform per-operator authentication.
- `backend\app\services\verification\sql_store.py:15-35,390-420,561-663,681-780` implements
  SQLite persistence. `BEGIN IMMEDIATE`, a 5-second default busy timeout, foreign keys, and
  `row_revision` compare-and-set are provided by `backend\app\db.py:59-95`. Store flush rejects
  review-to-confirmed acceptance and `SqlVerificationStore.supports_operator_acceptance` is
  `False` (`sql_store.py:561-580,757-780`). It persists output claims in SQL and has no production
  volatile claim registry (`sql_store.py:23-35`).
- `backend\app\services\verification\store.py:78-97` contains the explicitly test-only in-memory
  reference store. `service.py:140-147` rejects non-durable/non-test-only stores; do not make that
  store a runtime fallback.
- Existing idempotency uses 32 random bytes encoded as unpadded base64url and stores only a SHA-256
  digest (`backend\app\services\verification\idempotency.py:1-27,35-50,61-81`).
- The only verification route is donor recheck, not operator acceptance
  (`backend\app\routers\verification.py:1-7,60-85`). App wiring leaves
  `verification_service` unset (`backend\app\main.py:63-70`).
- The global `VEILCARE_OPERATOR_TOKEN` authenticates only the separate legacy
  `testnet_manual` confirmation route; it is shared and does not identify a person
  (`backend\app\config.py:33-47,50-65`;
  `backend\app\routers\donations.py:160-182`). The SD-JWT identity routes
  (`backend\app\routers\identity.py`) are unrelated to operator authorization. Do not reuse either
  mechanism as acceptance identity.
- Existing admin commands use `python -m app.db_admin`, `--confirm`, explicit preflight/backup,
  and read-only dry runs (`backend\app\db_admin.py:1-21,108-152,185-203`). E2.3.3 should follow
  these conventions without adding credentials to command arguments or environment variables.

### Attempts, retention, and tests

- The service applies verifier results and updates `seen_identity` on observed candidates
  (`backend\app\services\verification\service.py:370-414`). While already in review, the state
  machine records results without changing the remembered candidate
  (`state.py:114-116`). The SQL store reconstructs `last_result` through
  `last_result_attempt_id` but does not have a database FK tying that pointer to the attempt
  (`sql_store.py:395-420,655-663`).
- Retention is an explicit CLI operation, not an automatic job. Its selection protects
  `last_attempt_id`, `last_result_attempt_id`, and `in_flight_attempt_id`, but does not know about
  future acceptance-audit references
  (`backend\app\services\verification\retention.py:1-26,88-120,155-179`).
- Existing SQL schema tests include direct-SQL acceptance ordering and 0003 trigger coverage
  (`backend\tests\test_output_claims_schema.py:139-179,549-617,659-720,835-901`). SQL service
  tests explicitly assert acceptance is still refused
  (`backend\tests\test_verification_sql_store.py:229-308`). Process tests cover competing claim
  writers and termination between claim insertion and commit, using spawned OS processes and a
  temporary database (`backend\tests\test_output_claims_processes.py:1-14,33-149`;
  `backend\tests\claims_process_workers.py`).
- Migration tests cover frozen DDL, FK enforcement, migration rollback, explicit admin behavior,
  and the database guard (`backend\tests\test_migrations.py:167-210,496-617,673-763`).
  Integrity tests cover classification, redaction, rollback, persistence, no-memory-fallback, and
  traceback non-leakage (`backend\tests\test_integrity_errors.py:101-210,343-408,468-537,642-669,
  772-858,980-1040`).
- The backend test fixture creates temporary SQLite databases, but its autouse guard fingerprints
  the protected database with `Path.read_bytes()` if the file exists
  (`backend\tests\conftest.py:47-60,80-97`). Under the current prohibition on accessing
  `backend\.data\veilcare.db`, no backend tests were run. For implementation testing, use a
  disposable source-only checkout without `backend\.data` or
  `backend\.data\issuer_key.jwk.json`; point all fixtures at temporary synthetic databases. Do not
  access or copy protected files into it, and do not weaken the existing guard to establish readiness.
- Historical results from the earlier development session are not a current rerun: 920 backend
  tests passed, 13 skipped, 2 deselected; 2 process tests passed; 6 frontend tests passed; frontend
  production build succeeded. They are reported as historical, not re-verified here.

## 3. Architecture-to-code mapping

| Approved architecture requirement | Current code location | Implementation implication |
|---|---|---|
| New schema in revision 0004; leave 0003 frozen | `backend\migrations\versions\0003_output_claims.py`; `backend\app\models.py`; `backend\tests\test_migrations.py` | Add one revision after 0003; synchronize metadata, revision DDL, constraints, indexes and triggers without changing 0003. |
| Operator identity, credential, lifecycle history and acceptance attribution | No corresponding tables currently; current request/acceptance models at `backend\app\models.py:294-369` | Add the proposed identity/credential/lifecycle/audit model set and immutable lifecycle evidence. Credential rotation is only for an existing, still-authorized identity; disabling blocks acceptance until explicitly authorized enable; terminal revocation is irreversible. Creating a replacement identity after terminal revocation is out of scope and requires separate explicit approval. |
| Credential hashing and authentication before replay | Shared token in `backend\app\routers\donations.py:160-182`; idempotency helpers at `idempotency.py` | Add per-operator credential parsing, domain-separated digest lookup and current authorization checks. Authenticate inside the write transaction before idempotency replay. |
| Atomic SQL acceptance | `service.py:457-502`; `sql_store.py:561-663,681-780` | Replace the SQL acceptance refusal only after a dedicated SQL-backed operation stages and validates the whole approved write set in one unit of work. |
| Source-attempt provenance | `models.py:201-203,245-291`; `service.py:370-414`; `sql_store.py:395-420,655-663` | Add an audit FK and 0004 trigger/application checks for pointer equality, finished same-intent attempt and exact tuple equality; protect source attempts from mutation/pruning. |
| Exact transition event attribution | `models.py:294-313`; event flush in `sql_store.py:651-653` | Add nullable event request link and statement-time 0004 checks, plus pre-commit validation. Event version must be checked through request vs record; no `event.version` exists. |
| Permanent output authority | `models.py:372-402,415-505`; `0003_output_claims.py:71-160,90-97,132-154,259-264` | Keep `verification_output_claims` as the sole production ownership authority; insert any new permanent claim through the SQL acceptance transaction. Reuse an existing same-intent claim only when the record's already-set `claimed_*` pointer and the permanent claim row both match the exact complete tuple and intent. If the pointer is unset/inconsistent or has no matching claim, fail closed; never repair or transfer a claim, use a volatile in-memory registry, or modify/bypass 0003. |
| Attempt retention and immutability | `retention.py:88-120,155-179`; 0003 attempt triggers | Exclude audit-referenced attempts from retention; 0004 must refuse attempt update/delete when an acceptance audit references it. |
| Fail-closed downgrade | `0002_verification_state.py:172-185`; `0003_output_claims.py:280-293`; `app\migrations.py:740-752` | Add all architecture-required 0004 preflights before any destructive DDL, under the migration transaction; do not erase or detach history. |
| API, sanitized errors and disabled production path | `routers\verification.py:23-39,60-85`; `main.py:63-70`; `integrity.py` | Use the approved HTTP classification with endpoint-specific typed-error mapping; preserve donor-recheck behavior. Route and payload shape remain provisional; keep production service unset. |
| Explicit local lifecycle CLI | `app\db_admin.py:1-21,108-203` | Add confirmed local bootstrap/rotation/disable/authorized-enable/revoke lifecycle commands; rotate credentials only for an existing, still-authorized identity; revocation is irreversible. Emit a new secret once only after commit to an interactive terminal. Creating a replacement identity after terminal revocation is out of scope and requires separate explicit approval. |

## 4. Requirement-to-code gap matrix

"Existing" below identifies verified current behavior. A proposed 0004 constraint is not an existing
guarantee until implemented and tested.

| Requirement | Existing implementation | Missing implementation | Likely files | Required tests | Dependencies / blockers |
|---|---|---|---|---|---|
| 0004 schema and migration parity | 0001-0003 revision chain and metadata parity tests; migration runner uses explicit transactions | Identity, credential, lifecycle, acceptance-attribution tables; event request link; indexes, checks, FKs, triggers, migration parity tests | `backend\app\models.py`; new `backend\migrations\versions\0004_operator_acceptance.py`; `backend\tests\test_migrations.py` | Fresh upgrade, upgrade from 0003 synthetic DB, metadata/schema parity, exact indexes/FKs/triggers, rollback after injected failure, FK check | Confirm exact proposed schema against approved architecture before coding; no 0003 edits |
| Upgrade preflight | Existing revisions use preflight patterns and recheck inside migration transaction | Reject unsafe acceptance-shaped existing state and unlinked operator `review -> confirmed` events; preserve old rows | 0004 migration; `app\migrations.py` only if shared runner extension is required | Each refusal shape; race between read-only preflight and locked recheck; no DDL/data changes on refusal | Existing user data must never be used in tests; no data backfill/inference |
| Credential generation/representation | No per-operator credential subsystem; global legacy token only | 32 OS-random bytes; `vcop1_` + canonical 43-char unpadded base64url; strict decode/re-encode; SHA-256 over `ASCII("VEILCARE:operator-bearer:v1") || 0x00 || decoded_32_bytes`; persist 64 lowercase hex digest only | New operator credential/auth service; model/migration; CLI module or `db_admin.py`; focused tests | Invalid prefix/alphabet/padding/length/noncanonical encoding; fixed known digest vector; random generation; raw secret absent from DB/log/errors | Exact format and digest are approved architecture constraints; no weak fallback |
| Operator identity/lifecycle | No operator identity tables or per-person auth | Single-use bootstrap; active/disabled/terminally revoked identity; capability; credential rotation/revocation; immutable lifecycle events; concurrency-safe uniqueness. Identity transitions are active↔disabled, active→revoked, and disabled→revoked only; revoked is terminal. Credential transitions are active→revoked only. | New operator service/CLI; models; 0004; `db_admin.py` | Interactive confirmation/stdin/stdout; bootstrap rerun; concurrent bootstrap; rotation/revoke/disable/enable; direct-SQL forbidden transitions; immutable lifecycle evidence | Creating a replacement identity after terminal revocation is out of scope and requires separate explicit approval; no replacement command is authorized |
| Authentication | `VEILCARE_OPERATOR_TOKEN` is one shared token for legacy testnet-manual flow | Parse and hash the credential, require exactly one globally unique digest match, verify identity ownership and active/authorized state, then authenticate before replay. Any missing, ambiguous, inconsistent, revoked, or disabled result is generic 401. | New auth/service module; acceptance router; errors/tests | Missing/duplicate/ambiguous digest; missing identity; ownership mismatch; revoked credential; disabled identity; valid active identity; exact-one-row lookup; no secret/digest in logs | Never reuse global token or client-supplied operator ID |
| Authentication before replay | Durable global request hash exists; resolver currently checks in-memory idempotency map before record state | Per-operator authenticated replay; same key/same operator/request replays; any different actor/request conflicts; invalid/revoked credential cannot replay | `service.py`; `sql_store.py`; router; tests | Restart replay; changed actor/intent/version/output conflict; revoked credential cannot replay; a rotated credential for the same existing, still-authorized identity can replay | Existing global unique request key must remain global |
| Atomic acceptance | SQL store starts `BEGIN IMMEDIATE`; flush refuses operator confirmation; manual SQL tests exercise 0003 order | One SQL unit of work for auth, replay, state/version, exact output/provenance, claims, request, acceptance, attribution, record, event, pre-commit checks | `service.py`; `sql_store.py`; possibly focused new store helper | Failure injection before/after each write and at commit; full rollback; no duplicate event on replay | Preserve approved write order below; no intermediate commits/connections |
| Exact source-attempt provenance | `last_result_attempt_id` is persisted but not FK-bound; `seen_*` can differ from result output in review | Derive source from current pointer; require current pointer, finished same-intent attempt, allowed outcome/status and exact tuple equality with both `seen_*` and accepted tuple; fail closed if missing/stale/ambiguous/mismatched | 0004; `models.py`; acceptance service/store; retention; tests | Missing/dangling/current-pointer mismatch, wrong intent, unfinished attempt, invalid outcome/status, tuple/pool/index mismatch, attempt mutation/deletion | No arbitrary age policy; stale is pointer/state/version/provenance mismatch only |
| Event attribution | Event has no request link, identity, credential, or version; current SQL flush writes simple events | 0004 nullable `operator_request_hash` FK and unique non-NULL index; exact statement-time actor/action/from/to, intent, request/record result version, acceptance/claim tuple, and operator/credential attribution checks; app pre-commit repeat | 0004; `models.py`; `sql_store.py`; `integrity.py`; tests | Missing/wrong link; wrong actor/action/from/to/intent; result version mismatch; incorrect acceptance, claim, identity, credential; attempted update/delete | No `event.version` column. Event FK proves existence only. Trigger is statement-time, not commit-time. |
| Output claim ownership | SQL claim table/trigger is already sole production authority; in-memory store is test-only | Reuse only when the record's already-set non-null pointer and the permanent claim both match the exact complete tuple and same intent. A new claim requires an unset pointer and no permanent claim for the output or intent. Never enable a volatile production registry. | `service.py`; `sql_store.py`; tests | Exact same-intent pointer/claim reuse; existing claim with unset pointer fails closed; pointer/claim mismatch, missing claim, other-intent claim, multiple/unsupported state fail closed; duplicate output race; no memory fallback | Respect 0003 trigger requirements and deferred pointer FK; no repair, attachment, transfer, deletion, or replacement |
| 0003-trigger-compatible order | 0003 request trigger requires review/version and prior acceptance, but not a claim; claim trigger requires request+acceptance; record trigger needs a claim when first setting the pointer | Implement attribution audit before request; insert a new claim after request only when the pointer is unset and no claim exists; reuse only a claim already matched by the record pointer; update record after any new claim; event last; preserve deferred acceptance/request and claim/pointer FKs | `sql_store.py`; 0004 trigger DDL; transaction tests | Positive ordered writes and negative reordering/direct SQL tests, including no repair of unset/inconsistent pointers | Do not modify 0003; 0004 request-trigger addition must preserve decline semantics |
| Fail-closed downgrade | 0002/0003 refuse when tables they drop are populated | Before destructive DDL, transactionally refuse on linked event, any acceptance, accepted request, operator claim, or rows in each 0004-owned table | 0004 downgrade; migration tests | Independent populated-case test per check; failure/query/table absence refusal; empty successful downgrade; no deletion/rewrite | Existing admin makes backup before the migration transaction; downgrade refusal must happen before revision DDL |
| Attempt immutability/retention | 0003 protects attempts used by verifier claims; retention protects three record pointers only | 0004 update/delete guard for audited source attempts; selection excludes every audit-referenced attempt even if no longer current pointer | 0004; `retention.py`; retention tests | Update/delete source attempt after attribution; dry-run selection and confirmed deletion; old pointer no longer current | Audit FK is not a retention policy; do not rely on FK failure |
| Error classification/logging | Fixed-label classification, rollback, and driver-error detachment are implemented | Add distinct typed categories for expected eligibility/version conflicts, unexpected persistence/integrity/invariant failures, temporary DB unavailability/busy, and authentication failures; map only known categories with endpoint-specific logic | `integrity.py`; `service.py`; router; tests | 400 malformed format; generic 401 authentication; 404 missing intent; 409 expected client-resolvable conflict only; 500 unexpected persistence/integrity/invariant or unknown internal failure; 503 temporary DB unavailable; 200 success/replay; redacted logs | Preserve existing donor-recheck mapping; unexpected `verification_state_conflict` must not become operator-endpoint 409 |
| Process-level safety | Existing spawned-process claim race and kill-before-commit coverage | Acceptance races on same key/output and same-intent alternatives; crash before commit and after commit-before-response; uncertain commit retry | New/extended process tests and worker code | One logical acceptance; replay; no partial writes; reopened DB integrity/FK checks | Process tests use only synthetic temp files; no claims about power-loss or multi-host guarantees |
| Production activation boundary | `create_app` sets verification service to `None`; no reader is wired | Keep service unset and acceptance unavailable by default; no configuration flag or CLI should silently enable production acceptance | `main.py`; API wiring tests; docs | Startup/API regression test proves 503/unavailable with no service; no wallet/network work | Separate approval required for any later activation |

## 5. Proposed file change inventory

These are likely change locations, not authorization to edit them during this planning task.

| File | Expected E2.3.3 work |
|---|---|
| `backend\app\models.py` | Add SQLAlchemy models/constraints/indexes for identities, credentials, lifecycle events, and acceptance attribution; add nullable `operator_request_hash` event column and event/attempt immutability triggers. Keep 0003 DDL unchanged. |
| `backend\migrations\versions\0004_operator_acceptance.py` *(new)* | Implement upgrade preflight, new tables/column/indexes/triggers, source/event semantics, downgrade preflight and DDL. Keep migration self-contained and explicit. |
| `backend\app\services\verification\service.py` | Add an acceptance operation compatible with the approved API and state machine; preserve all decline and verifier behavior. |
| `backend\app\services\verification\sql_store.py` | Add transaction-local identity/auth/replay/provenance/claim handling; implement the approved write order and same-transaction pre-commit queries; retain `BEGIN IMMEDIATE`, CAS, full rollback, and safe exception translation. |
| `backend\app\services\verification\integrity.py` | Register exact new 0004 trigger/constraint names and fixed labels; do not infer classifications from arbitrary text. |
| `backend\app\services\verification\retention.py` | Exclude audited source attempts in both deterministic selection and final delete conditions/rechecks. |
| `backend\app\routers\operator_verification.py` *(new, provisional)* or existing verification router | Implement the proposed authenticated acceptance endpoint only if compatibility review approves the route; no client-supplied operator ID; service-unavailable response while not configured. |
| `backend\app\main.py` | Include the acceptance router if approved, but keep `verification_service` unset; do not wire a real verifier/reader. |
| `backend\app\db_admin.py` and a small operator-admin service module *(new if separation is useful)* | Add explicit, confirmed local bootstrap and approved lifecycle commands following existing CLI conventions. Never accept a secret as a command argument or env var. |
| `backend\tests\test_migrations.py` | Assert migration head, new schema/model parity, safe preflight, rollback, FK behavior and fail-closed downgrade cases. |
| `backend\tests\test_output_claims_schema.py` or a focused new acceptance-integrity test | Exercise the exact ordered SQL path and all 0003/0004 trigger predicates using synthetic DBs. |
| `backend\tests\test_verification_sql_store.py` | Replace only acceptance-specific refusal expectations with durable SQL acceptance tests; retain other refusal and rollback coverage. |
| `backend\tests\test_integrity_errors.py` | Cover 0004 classification, error secrecy, rollback and no exception leakage. |
| `backend\tests\test_verification_api.py` or a focused operator API test | Cover auth-before-replay, HTTP contract, status mapping, redaction, disabled path and no operator identity input. |
| `backend\tests\test_output_claims_processes.py` and `backend\tests\claims_process_workers.py` *(or new acceptance process test/worker)* | Cover independent-process races and process termination around commit using temporary synthetic SQLite only. |
| Retention test file *(new or existing retention suite)* | Verify audited-attempt protection after the record pointer moves and through the actual selection/deletion path. |
| `docs\architecture\E2_OPERATIONS.md` and E2.3.3 implementation report *(as approved in implementation phase)* | Document explicit operator lifecycle, backup/restore sensitivity, migration and rollback procedure, and limitations; no claim of production activation. |

No frontend change is expected: the architecture explicitly excludes a new operator UI. No dependency
or configuration-manifest change is presently identified. Reassess only if implementation-level
compatibility review establishes a concrete need.

## 6. Migration 0004 implementation plan

1. **Freeze the baseline.** Keep revisions 0001, 0002 and 0003 byte-for-byte unchanged. Add
   `revision = "0004_operator_acceptance"` with `down_revision = "0003_output_claims"`. Update
   expected-head/schema tests; retain frozen baseline and 0003 trigger fingerprints.
2. **Finalize proposed table definitions before code.** Implement the approved opaque identity,
   credential digest, immutable lifecycle event, and acceptance-attribution records; indexes for at
   most one active acceptance-capable identity and the MVP's one unrevoked credential; enumerated
   states/actions; required FK timing. Add a global `UNIQUE` constraint or unique index on
   `credential_digest` across identities and credential states, with no reuse after revocation.
   Do not add PII or raw secrets.
3. **Add event link.** Add nullable `verification_events.operator_request_hash`, FK to the request
   primary key, and a unique index over non-NULL values. Historical events and declines remain
   NULL. Preflight refuses acceptance-shaped historical operator events that cannot be attributed.
4. **Add semantic triggers.** Add statement-time triggers for:
   - attribution insertion: active identity/credential relation and capability; source attempt equals
     current `last_result_attempt_id`; attempt exists, finished, same intent, permitted result
     outcome/status, and exact output tuple equals record `seen_*` and acceptance tuple;
   - request insertion: accepting requests require the preceding attribution row, without changing
     the existing decline path;
   - event insertion: exact `operator` / `verification.review_resolved` / `review -> confirmed`;
     event intent equals request intent; request result version equals current record version;
     request, acceptance, output claim, record pointer, identity and credential links all match.
     There is no `event.version` column; no trigger or test may imply one exists;
   - immutable attribution and linked event rows; source-attempt update/delete refusal when audited.
   - lifecycle state and evidence protection: valid identity and credential states;
     active→disabled, disabled→active, active→revoked, and disabled→revoked identity transitions
     only; credential active→revoked only; revocation timestamp cannot be cleared or reversed;
     identity/credential ownership cannot change after creation; every identity/credential
     record and lifecycle event row is retained and cannot be updated or deleted to rewrite evidence.
     Same-state updates are no-op-only; protected fields and acceptance capability cannot change.
     Every identity and credential row is retained; no direct delete or delete/reinsert recovery
     path is permitted. Credential ID, ownership, digest, creation timestamp, and revocation
     timestamp are immutable as specified by the architecture.
5. **Use only the approved write order.** On one connection and one transaction:
   1. insert acceptance;
   2. insert attribution audit row;
   3. insert operator request;
   4. insert the operator output claim only if the record pointer is unset and no permanent claim
      exists for the output or intent; if a claim exists, skip insertion only when the record's
      already-set non-null `claimed_*` pointer and the permanent claim row both match the exact
      complete accepted tuple and intent;
   5. update verification record and version;
   6. insert linked transition event;
   7. run application pre-commit SELECT checks; commit.

   This matches actual 0003 triggers: acceptance requires review/exact `seen_*` and no request;
   request requires the acceptance and review/version but **not** a claim; operator claim
   provenance requires both request and acceptance; record update requires the claim when first
   setting the pointer. `tg_dv_claim_update` permits an operator confirmation without inserting a
   new operator claim only when the old record pointer is already non-NULL and the permanent claim
   belongs to that intent with the exact same complete tuple. If a claim row exists while the
   pointer is unset, do not insert a duplicate or attach/repair the pointer; fail closed. The same
   fail-closed rule applies to pointer/claim mismatches, missing claims, claims owned by another
   intent, and multiple or unsupported claim states. Preserve existing claim provenance; never
   transfer, delete, or replace claims and do not bypass 0003. The deferred composite
   claim-to-pointer FK is checked at commit. The acceptance-to-request FK and
   claim-to-record-pointer FK are deferred; the audit-to-request FK is proposed deferred because
   the audit precedes the request. Audit-to-acceptance and other
   existing-row references are immediate. SQLite checks deferred FKs at commit. Do not add or assume
   deferred triggers.
6. **Migration FK behavior.** Existing migration runner deliberately turns FK enforcement off
   during revision DDL and calls `PRAGMA foreign_key_check` after each step inside the one
   `BEGIN IMMEDIATE` transaction (`backend\migrations\env.py:8-13,36-47`;
   `backend\app\migrations.py:118-141`). Keep this mechanism intact and ensure the new revision
   leaves no violations.
7. **Preflight and downgrade.** Read-only upgrade preflight must refuse unsafe legacy acceptance
   state and be repeated under the migration transaction. The 0004 downgrade must run all
   fail-closed checks before any destructive DDL, inside the migration transaction. Refuse if:
   - any `verification_events.operator_request_hash` is non-NULL;
   - any `verification_operator_acceptances` row exists;
   - any `verification_operator_requests.accept = 1` row exists;
   - any `verification_output_claims.claimed_by = 'operator'` row exists;
   - any row exists in `verification_operator_identities`,
     `verification_operator_credentials`, `verification_operator_identity_events`, or
     `verification_operator_acceptance_audit`.

   A missing expected table/column, failed preflight query, or uncertain transaction boundary is
   refusal. Do not detach, delete, rewrite, or backfill rows to permit downgrade. Existing admin
   backup-before-confirm behavior remains; no live database is used for migration tests.
8. **Schema/model parity.** Keep the SQLAlchemy model and migration DDL synchronized and test
   constraints, FK names/timing, indexes and trigger definitions. Document SQLite-specific
   limitations and preflight behavior.

## 7. Operator authentication and CLI plan

### Credential handling

- Generate exactly 32 secret bytes from an OS-backed cryptographic generator. Present the credential
  as `vcop1_` plus canonical unpadded base64url of those bytes (43 payload characters; 49 total).
- Parse exact prefix and alphabet, strictly decode to 32 bytes, re-encode and require exact payload
  equality. Hash the decoded bytes with SHA-256 over the exact byte string
  `ASCII("VEILCARE:operator-bearer:v1") || 0x00 || secret_bytes`. Persist only the lowercase
  64-character digest. Never store or log the raw credential.
- If the proposed credential row includes a creation timestamp, 0004 must make it immutable:
  direct SQL cannot set it initially after insertion, NULL it, rewrite it, or replace it. The
  architecture does not add a separate identity creation timestamp; identity creation evidence
  remains the immutable lifecycle event.
- Never pass credentials through argv, environment, request/error logging, tracing, clipboard,
  support bundle or file. The CLI displays a newly minted value once, only after commit, and only
  when interactive terminal checks pass. The host terminal remains a trusted boundary; document
  recording risks rather than claiming they can all be detected.
- Authenticate and authorize inside the acceptance transaction, before looking up idempotency.
  Parse and validate the credential, derive the exact domain-separated digest, query by exact
  digest, require exactly one credential row, verify the identity exists and owns that credential,
  verify the credential is active and not revoked, and verify the identity is active with acceptance
  capability. Missing, duplicate, ambiguous, inconsistent, invalid, disabled, or revoked
  credentials/identities, including an identity lacking acceptance capability, receive the same
  generic 401. Never reveal whether an identity or credential exists. The shared legacy token is
  not accepted.

### Local administration

- Add a single-use, explicit local first-operator bootstrap. Require an interactive terminal and
  typed confirmation; under `BEGIN IMMEDIATE`, verify no identity or lifecycle history exists,
  create the opaque identity/credential IDs, digest and `local_admin` lifecycle event, then commit.
  Roll back and do not display a secret on any failure.
- Follow `app.db_admin`'s explicit `--confirm`, dry-run, backup and safe diagnostic conventions.
  Do not auto-provision during startup, seed an identity, or expose bootstrap through an API.
- Rotate a credential only for an existing, still-authorized operator identity; revoke the prior
  credential atomically with creation of its replacement, with no overlapping unrevoked credentials
  in the MVP. Disabling an identity blocks acceptance until an explicitly authorized enable
  operation. Credential revocation and identity revocation are terminal and irreversible.
  Identity updates may permit only active→disabled, disabled→active, active→revoked, and
  disabled→revoked. Revoked identity updates to active or disabled are forbidden. Credential
  updates may permit only active→revoked; timestamps, ownership, and lifecycle evidence cannot be
  cleared or rewritten.
- Creating a replacement identity after terminal identity revocation is out of scope and requires
  separate explicit approval. Do not implement or authorize `replace-revoked-operator`, add a
  generic "add operator" command, or silently convert bootstrap into rotation.
- The operator acceptance endpoint and any administrative lifecycle commands remain unavailable
  from production startup unless the separately approved activation prerequisites are met.
- Identity acceptance capability must remain consistent with lifecycle state: active identities
  have acceptance capability, disabled and revoked identities do not. 0004 `CHECK` constraints and
  update triggers must reject independent capability elevation or capability changes that bypass
  the approved transition matrix. Re-enabling a disabled identity must use disabled→active and
  restore capability atomically without credential replacement. Authentication must verify both
  identity state and acceptance capability before replay.

### Lifecycle transition matrix

| Entity | Current state | Requested state/action | Allowed? | Required result |
|---|---|---|---:|---|
| Identity | active | disabled | Yes | Append lifecycle event; block acceptance until re-enabled. |
| Identity | disabled | active | Yes | Append lifecycle event; explicitly re-authorize acceptance. |
| Identity | active | revoked | Yes | Append terminal revocation event; credential remains terminally revoked or separately revoked atomically. |
| Identity | disabled | revoked | Yes | Append terminal revocation event; no automatic re-enable or replacement. |
| Identity | revoked | active | No | Reject update and lifecycle evidence. |
| Identity | revoked | disabled | No | Reject update and lifecycle evidence. |
| Identity | active/disabled/revoked | identity ownership or ID change | No | Reject direct SQL or application update. |
| Credential | active | revoked | Yes | Set revocation timestamp once; append lifecycle event; reject subsequent activation. |
| Credential | revoked | active | No | Reject clearing or changing revocation evidence. |
| Credential | active/revoked | owner change | No | Reject direct SQL or application update. |
| Credential | any | duplicate digest | No | Global unique constraint rejects the row. |
| Identity | active/disabled/revoked | same state, unchanged protected fields | Yes only as true no-op | Permit no mutation of protected fields or capability. |
| Identity | active/disabled/revoked | same state, protected field change | No | Reject ownership, ID, timestamp, revocation evidence, or capability rewrite. |
| Credential | active/revoked | same state, unchanged protected fields | Yes only as true no-op | Permit no mutation of protected fields. |
| Credential | active/revoked | same state, protected field change | No | Reject ID, ownership, digest, creation/revocation timestamp, or state evidence rewrite. |
| Identity | active/disabled/revoked | delete | No | Permanent retention; reject direct SQL deletion and reinsertion. |
| Credential | active/revoked | delete | No | Permanent retention; reject direct SQL deletion and reinsertion. |

0004 must implement identity and credential transitions with `CHECK` constraints, update triggers,
and append-only lifecycle events. Same-state updates may be true no-ops only. Revocation timestamps
and lifecycle evidence cannot be cleared, deleted, or rewritten. Credential deletion and identity
row deletion are forbidden for every state, and protected lifecycle history is immutable.

## 8. Atomic acceptance transaction plan

1. Parse request shape and credential/key formats without logging supplied values. Compute credential
   and idempotency digests in memory.
2. Start the existing SQL store's `BEGIN IMMEDIATE` transaction with foreign keys enabled and bounded
   busy timeout. Do not read acceptance state on a second connection.
3. Resolve the credential digest, identity and current capability/status in the transaction. Reject
   before replay if invalid, revoked, disabled or unauthorized.
4. Look up the global key hash. Replay only when authenticated operator and canonical request match;
   conflict on any changed operator/request. Do not expose the prior result to an invalid credential.
5. For a new key, verify review state and expected version. Derive the candidate from persisted
   `seen_*` and `last_result_attempt_id`, not the caller alone. Require a finished, same-intent
   attempt with an allowed result and exact tuple equality across source attempt, `seen_*`, and
   accepted output. Reject missing/stale/ambiguous/mismatched provenance. There is no maximum-age
   threshold; stale is a current-pointer/state/version/provenance mismatch.
6. Separately verify claim ownership and pointer consistency. A claim may be reused only when the
   permanent claim row belongs to this intent for exactly this tuple and the record's existing
   `claimed_*` pointer already equals the same tuple. A new claim may be inserted only when no claim
   exists and the record pointer is unset. If a claim exists while the pointer is unset or
   inconsistent, or a pointer exists without its exact claim, fail closed; do not repair or bypass
   frozen 0003 behavior. Never transfer or release an existing claim.
7. Execute the exact write order from Section 6. Any statement/trigger/integrity failure rolls back
   the whole transaction. A successful response is impossible before successful commit.
8. Before commit, use same-transaction SELECTs to revalidate request, identity/credential attribution,
   acceptance, source attempt/current pointer, record state/version, claim owner and exact event
   fields. Compare request result version to record version and event intent to request intent; do
   not query an event-version field.
9. Commit and return success only after commit reports success. On deferred-FK failure, explicitly
   roll back the still-open transaction. On ambiguous commit I/O outcome, report unavailable without
   claiming success or definite rollback; discard the connection and reconcile only through an
   authenticated retry with the same idempotency key.

Preserve the current `row_revision` compare-and-set and exact error translation. Add typed labels for
new known constraints; keep unknown failures internal. Authentication, SQL and response logging
must never include raw credential/key, their digest, output tuple, SQL parameters, filesystem path or
raw SQLite exception text.

## 9. Testing strategy and test matrix

All database tests use isolated synthetic temporary SQLite files and the existing schema/intent
fixtures. Never use wallet data, secrets, issuer keys, real transactions, network access, PostgreSQL,
or protected files. All future backend tests must run in a disposable source-only checkout without
`backend\.data` or `backend\.data\issuer_key.jwk.json`, using only temporary synthetic databases.
Under the current restriction, backend tests in this checkout are not safe to run because
`tests\conftest.py` reads the protected database bytes for its fingerprint. Never weaken the
existing guard or access/copy protected files to establish readiness. Keep process tests marked and
run separately.

| Area | Synthetic test cases and pass condition |
|---|---|
| Upgrade/schema | Upgrade fresh and 0003 temporary DBs; ensure new head, parity, exact FKs/indexes/triggers, `foreign_key_check` empty; refusal preflight and injected DDL failures leave old schema/data intact. Startup never upgrades. |
| Downgrade | Individually populate each refusal category: linked event, acceptance, accepted request, operator claim, each 0004-owned table. Every case refuses before DDL and preserves rows. Missing table/column or query error refuses. Empty 0004 schema downgrades cleanly. |
| Trigger dependencies | Positive exact order; direct-SQL attempts for acceptance without review/candidate, request without acceptance/audit, claim without request/acceptance, record confirmation without correct claim, event with incorrect semantic links; assert statement refusal and transaction rollback. Include negative reordering cases documenting why each order fails. |
| Credentials/parser | Deterministic known digest vector; 32-byte random generation; strict prefix/alphabet/length/padding/canonical/decoded-size checks; stored digest format; missing/invalid/unknown/disabled/revoked credential or identity, including no capability, generic 401. |
| Bootstrap/lifecycle | Noninteractive refusal; missing confirmation refusal; first bootstrap success; rerun refusal; two process bootstrap race has at most one winner; rotation only for an existing, still-authorized identity; revoked credential/identity is terminal and irreversible; disabled identity cannot accept until explicitly authorized enable; no replacement-identity command; lifecycle rows immutable; raw secret appears only in one-time captured output after commit and nowhere in database/log/error artifacts. Direct SQL must reject revoked→active or revoked→disabled identity transitions, revoked credential→active, clearing either revocation timestamp, changing identity/credential ownership, deleting any active/disabled/revoked identity or credential row, reinsertion after attempted deletion, recreating an existing credential digest, changing `credential_id` or creation timestamp, rewriting lifecycle evidence, same-state protected-field changes, and independent acceptance-capability elevation. |
| Credential digest/auth | Global digest uniqueness rejects duplicate insertion across operators and across revoked/active credentials; revocation does not free a digest; exact digest lookup requires exactly one row; no match, duplicate/ambiguous match, missing identity, ownership mismatch, invalid state, revoked credential, and disabled identity return generic 401; valid active identity authenticates. Authentication occurs before key lookup. |
| Auth/replay | Authentication occurs before key lookup; same operator/request replays after restart; changed operator, intent, expected version, or tuple conflicts; invalid/revoked credential never replays; a rotated credential for the same existing, still-authorized identity can replay; historical identity-less request cannot be adopted. |
| Candidate/provenance | Require `source_attempt_id == last_result_attempt_id` at acceptance; reject missing/dangling/stale pointer, unfinished attempt, wrong intent, unsupported outcome/status, candidate absent/ambiguous, and every mismatch among attempt, `seen_*`, and accepted tuple. Do not reject solely due elapsed time. |
| Claim integrity | Reuse only when the record already has a non-null `claimed_*` pointer and the permanent claim belongs to the same intent and matches the exact complete tuple. A new claim is allowed only with an unset pointer and no existing permanent claim for the output or intent. Existing claim with unset pointer, pointer/claim mismatch, pointer with missing claim, other-intent claim, multiple/unsupported state, or different tuple fails closed without repair. SQL remains sole owner; no process-local registry; database uniqueness wins across store/process instances. |
| Event attribution | Enforce exact actor/action/from/to; request/event intent equality; request result version equals current record version; acceptance/claim tuple and operator/credential audit linkage all match. Test wrong/missing request link, wrong actor/action/state, and attempted update/delete. Confirm no event-version column is queried. |
| Atomic rollback | Inject failure before/after every insert/update, during trigger execution, pre-commit validation and commit/deferred-FK check. Assert either all request/acceptance/attribution/claim/state/event rows commit or none; store remains usable after refusal. |
| Concurrency/process | Spawn independent processes using one temporary SQLite DB. Race identical key, same output/different intents, and distinct outputs for one intent. Assert one valid transition/claim, deterministic replay/refusal, no partial data, and valid integrity/FK checks after reopen. |
| Crash/uncertain commit | Kill process before commit; reopened DB contains no partial acceptance. Simulate commit succeeded but response lost; authenticated same-key retry returns stored outcome and no duplicate event. Simulate ambiguous commit error without claiming definite state. |
| Retention/immutability | An audited source attempt is excluded from dry-run selection even after the record pointer advances; update and delete are refused; actual synthetic delete path preserves FK integrity and history. Retain all other existing retention criteria. |
| Error/privacy | Verify approved mapping: malformed request format 400; generic authentication failure 401; missing intent 404; only expected client-resolvable eligibility/version/state conflicts 409; unexpected persistence/integrity/trigger/invariant and unknown internal failures 500; temporary SQLite busy/unavailability 503; success and permitted authenticated replay 200. Use distinct typed categories and endpoint-specific mapping; preserve donor-recheck behavior. Authentication responses do not reveal operator existence. Never expose the accepted output tuple unless explicitly required by the approved success response. Verify responses, logs, exception chain/traceback and CLI output contain no raw credential/idempotency key, digest, SQL, parameters, path, trigger details or internal exception detail; logs are bounded and redacted. Complete backup handling treats all application rows as sensitive. |
| Regression | Existing verification, decline, claim, state, idempotency, migration and API tests pass; in-memory tests remain explicitly test-only. No E2.4 behavior or frontend operator UI is introduced. |

Do not run the suite against the restored worktree while its autouse fixture would fingerprint the
protected database. Future isolated-runner setup is a prerequisite, not a reason to weaken the guard
or temporarily rename/alter protected files.

## 10. Phased execution sequence

### Stage 0 - Compatibility and implementation approval

- **Objective:** Resolve the provisional route/request/response schema and public code names, confirm
  exact DDL details and CLI command names, and approve a protected-data-free test-isolation
  location. The HTTP status/error classification is approved and is not an open Stage 0 decision.
- **Files:** Planning/architecture documents only; no application changes.
- **Dependencies:** Approved architecture proposal and implementation approval.
- **Tasks:** Confirm the route and payload shape against existing FastAPI conventions; use the
  approved endpoint-specific status mapping without changing donor-recheck behavior; decide a
  source-only disposable test checkout; do not include or implement a replacement-identity command.
  Any future proposal to create a replacement identity after terminal revocation requires separate
  explicit approval.
- **Tests:** None; documentation review only.
- **Acceptance:** No conflict with Section 19 decisions; test execution demonstrably avoids all
  protected paths.
- **Recovery:** No code or database changes exist to reverse.

### Stage 1 - 0004 schema, triggers and rollback

- **Objective:** Introduce identity/credential/lifecycle/attribution schema and database enforcement,
  without enabling acceptance.
- **Files:** `models.py`, new migration 0004, migration tests, focused integrity tests.
- **Dependencies:** Stage 0; exact table and constraint review.
- **Tasks:** Implement parity, upgrade preflight, event link, source-attempt and event semantic
  triggers, immutability, downgrade checks, exact error labels, lifecycle state and timestamp
  protections, immutable lifecycle evidence, and a global credential-digest unique index. Keep
  0003 unchanged.
- **Tests:** Synthetic migration upgrade/downgrade, all trigger predicates, FK timing, rollback,
  migration race/preflight recheck, schema parity, lifecycle transition matrix, terminal
  revocation/direct-SQL write/delete protection, immutable evidence, and duplicate digest insertion.
- **Acceptance:** Every stated 0004 invariant passes under direct SQL and app-level fixtures;
  all downgrade refusal cases happen before destructive DDL; no raw credential field exists;
  revoked identity and credential transitions cannot be reversed; ownership and lifecycle
  timestamps cannot be rewritten; lifecycle evidence cannot be deleted or rewritten; duplicate
  credential digests are impossible even across revoked credentials.
- **Recovery:** Explicit upgrade remains backup/preflight guarded. Downgrade refuses once any
  attributable or operator-owned data exists; restore verified backup only through existing
  operational procedure.

### Stage 2 - Local operator lifecycle and authentication primitives

- **Objective:** Provision and authenticate identities/credentials without an acceptance API.
- **Files:** New operator administration/auth module(s), `db_admin.py`, model/migration tests,
  CLI/auth tests, documentation.
- **Dependencies:** Stage 1 schema.
- **Tasks:** Implement secret parser/digest, transactional identity resolution, single-use bootstrap,
  credential rotation only for an existing, still-authorized identity, explicit authorized
  disable/enable, irreversible terminal revocation, bounded safe output, and lifecycle events. Do not
  implement or authorize replacement identity creation after terminal revocation. Implement
  exact-one-row credential-digest lookup and generic 401 fail-closed behavior for missing,
  ambiguous, inconsistent, disabled, or revoked lookup results.
- **Tests:** Parser/digest vectors, terminal and confirmation behavior, lifecycle invariants,
  concurrent bootstrap, rotation preconditions, disabled-until-authorized-enable behavior,
  irreversible revocation, no replacement-identity command, revocation/auth states, log/DB
  redaction, duplicate digest and ambiguous lookup, missing identity/ownership, active identity,
  and credential replay rules.
- **Acceptance:** Raw secret is displayed only once after successful commit on an interactive
  terminal; only a domain-separated digest is persisted; concurrent lifecycle writers serialize.
  Rotation cannot create or authorize a new identity or reverse terminal revocation; it applies only
  to an existing, still-authorized identity. Rotation does not implicitly enable a disabled identity.
- **Recovery:** A lost one-time secret requires explicit local rotation for the same existing,
  still-authorized identity. No database or log-based identity reconstruction.

### Stage 3 - SQL-backed atomic acceptance

- **Objective:** Implement acceptance through the durable store only, while retaining default
  production disablement.
- **Files:** `service.py`, `sql_store.py`, `integrity.py`, focused SQL/service tests.
- **Dependencies:** Stages 1-2 and approved SQL sequence.
- **Tasks:** Add authenticated transaction entry, auth-before-replay, exact source-attempt checks,
  claim ownership, write order, pre-commit SELECT checks, failure translation, rollback and
  post-commit response discipline. Keep `supports_operator_acceptance` false until the full path
  exists and is covered.
- **Tests:** Positive acceptance/replay, all provenance cases, reuse/conflict, failure injection,
  typed errors, rollback and store-reuse after failures.
- **Acceptance:** One committed logical acceptance yields exactly one request, acceptance,
  attribution, claim as needed, state version increment and linked transition event; every failure
  leaves no partial writes.
- **Recovery:** Same authenticated key is the only public reconciliation mechanism after uncertain
  commit; no success claim before commit.

### Stage 4 - API contract and disabled-by-default route

- **Objective:** Expose the approved operator endpoint without wiring production verification.
- **Files:** New operator verification router or existing verification router, `main.py` router
  inclusion if approved, API tests, error mapping.
- **Dependencies:** Stage 3 and Stage 0 compatibility approval of route and payload; HTTP
  status/error classification is already approved.
- **Tasks:** Parse credential/idempotency header and exact output tuple; no client identity; call the
  durable service; use distinct typed categories and explicit endpoint-specific mapping:
  malformed request format 400, authentication failure 401, missing intent 404, expected
  client-resolvable eligibility/version/state conflict 409, unexpected persistence/integrity/
  invariant or unknown internal failure 500, temporary SQLite unavailability/busy 503, and
  success/permitted authenticated replay 200. Preserve donor-recheck behavior and no-service 503.
  Do not add reader, wallet, automatic verification, or startup acceptance wiring.
- **Tests:** HTTP auth-before-replay, status/body redaction, disabled startup, request validation,
  every status class and unexpected-versus-expected conflict, endpoint-specific mapping,
  legacy route regression.
- **Acceptance:** Route cannot accept when service is unset; valid injected SQL service works only
  against synthetic test DB; approved status mapping passes and no legacy endpoint or frontend
  behavior changes.
- **Recovery:** Disable route/service by leaving it unconfigured. No compensating mutation of
  committed acceptance history.

### Stage 5 - Process, retention and operational verification

- **Objective:** Verify races, crash semantics, pruning protection, docs and full regression.
- **Files:** Process test/worker, retention implementation/tests, operational docs, implementation
  report.
- **Dependencies:** Stages 1-4 and protected-data-free test runner.
- **Tasks:** Add process races and termination tests; modify retention selection; complete backup,
  restore, migration/downgrade and privacy documentation; perform independent skeptical audit.
- **Tests:** Complete backend suite and process marker on synthetic DBs; frontend tests/build only
  if a frontend file is actually in scope (none is currently expected).
- **Acceptance:** No Critical/High audit findings; all tests pass; limitations documented; no
  production activation.
- **Recovery:** Do not delete permanent acceptance or claims; recovery follows encrypted,
  access-controlled, restoration-tested backup procedures.

### Stage 6 - Separate activation decision (not part of this implementation plan)

No E2.3.3 stage enables a real verifier, reader, wallet, trusted tip source, or production
acceptance. Production activation requires a separate approved plan and explicit approval after all
remaining prerequisites are independently reviewed.

## 11. Risks and mitigations

| Risk | Mitigation / constraint |
|---|---|
| Trigger-order mismatch or reliance on a later row | Preserve acceptance -> attribution -> request -> claim (if needed) -> record -> event; base behavior on actual 0003 DDL; add direct-SQL sequence tests. |
| Foreign-key existence mistaken for semantic attribution | Use separate FKs for row existence plus statement-time triggers and same-transaction application checks for exact identity, intent, request, acceptance, claim, event and source-attempt equalities. |
| Stale or forged verifier provenance | Derive from persisted current `last_result_attempt_id`; require finished same-intent attempt and exact tuple equality; reject any missing/mismatched link. No arbitrary age threshold. |
| Mutable or pruned audit evidence | 0004 refuses update/delete of audited attempts; retention excludes source attempts in selection and deletion recheck. |
| Lost response or credential revoked before retry | Authenticate before replay as approved; revoked credential gets generic 401 and no prior result. A rotated credential for the same existing, still-authorized identity may replay; identity revocation is irreversible. |
| Concurrent identity or acceptance writes | Use one SQLite file and `BEGIN IMMEDIATE`, partial unique indexes, CAS and permanent claim uniqueness; make no multi-host/network-FS guarantee. |
| Deferred FK failure at commit | Explicitly rollback if transaction remains open; tests exercise deferred-FK failure. No deferred-trigger assumption. |
| Incorrect error classification or exception leak | Extend exact fixed trigger/check labels; unknown errors remain internal; retain explicit driver-reference detachment and sanitized API/log tests. |
| Migration or rollback destroys historical evidence | Refuse unsafe upgrade history and all nonempty downgrade cases before DDL; no backfill/deletion/detachment. |
| Backup contains sensitive application history | Treat full backup as sensitive; encrypt, access-control and restoration-test it; raw bearer/idempotency values must never be in the database or any backup. |
| Current test guard violates no-access boundary | Do not run backend tests in this worktree. All future backend tests run in a disposable source-only checkout without `backend\.data` or `backend\.data\issuer_key.jwk.json`; use only temporary synthetic fixtures. Never weaken the guard or access/copy protected files to establish readiness. |
| Premature production activation | Keep `create_app` service unset; no reader/wallet wiring or activation setting; separate activation approval is mandatory. |
| Single-operator compromise / no dual control | Explicitly accept the approved MVP limitation; reconsider before high-value/regulated use or multiple operators; dual control remains outside E2.3.3. |
| Existing web engine differs from verification engine | Keep acceptance on the SQL verification store's `BEGIN IMMEDIATE` engine; do not claim E2.4 cross-path exclusivity or change unrelated legacy paths. |

### SQLite-specific limitations

`BEGIN IMMEDIATE` serializes writers to one supported local SQLite database. Deferred foreign keys
are checked at commit; ordinary triggers run at their DML statement and are not deferred. Migration
transactions run with FK enforcement disabled and depend on explicit post-revision `foreign_key_check`.
These mechanisms do not provide multi-host/network-filesystem safety, protection from a privileged
host/database administrator, external tamper evidence, or guaranteed power-loss durability. A busy
timeout is a wait bound, not a durability guarantee.

### Unresolved implementation details

- Final route, request/response shape, field names, and public error-code names remain provisional
  under architecture Sections 5 and 11 and require compatibility review. The HTTP status/error
  classification is approved: 400 malformed format, 401 authentication, 404 missing intent, 409
  expected client-resolvable conflict, 500 unexpected persistence/integrity/invariant or unknown
  internal error, 503 temporary database unavailability, and 200 success/permitted authenticated
  replay. The new endpoint must use endpoint-specific mapping and preserve donor-recheck behavior.
- Exact SQLAlchemy class/column/index names and migration helper factoring require implementation
  review without changing the approved invariants.
- Creating a replacement identity after terminal revocation is out of scope and requires separate
  explicit approval; no `replace-revoked-operator` command is implemented or authorized by this plan.
- Test execution must be arranged in a protected-data-free source checkout because the current
  autouse guard reads the protected database for fingerprinting. This is a confirmed test-harness
  constraint, not permission to read the file.
- Current applied migration revision and a current test count remain unverified; this audit used
  source metadata only and intentionally did not execute database-backed tests.

## 12. Definition of Done

- [ ] Revision 0004 is the single source migration head; revisions 0001-0003 are unchanged.
- [ ] Model/migration DDL parity, explicit preflight, FK checks, and every fail-closed downgrade case
      pass on synthetic temporary SQLite databases.
- [ ] Operator bootstrap and lifecycle follow the approved CLI policy; credentials use the exact
      specified format/digest; raw secrets never persist or leak. Rotation applies only to an
      existing, still-authorized identity; disabling blocks acceptance until explicitly authorized
      enable; terminal revocation is irreversible. Replacement identity creation after terminal
      revocation remains out of scope and separately approval-gated.
- [ ] 0004 lifecycle protections cover the approved identity and credential transition matrix;
      direct SQL cannot reactivate or reverse terminal revocation, clear terminal timestamps, change
      ownership, identifiers, credential digest or creation timestamp, elevate acceptance capability
      outside an approved transition, or rewrite/delete immutable lifecycle evidence. Identity and
      credential rows cannot be deleted in active, disabled, or revoked states and cannot be restored
      by reinsertion or digest recreation. Same-state updates are no-op-only for protected fields.
- [ ] Credential digests have a global unique constraint/index across all identities and states.
      Revocation does not free a digest, and authentication requires exactly one matching row before
      authorization/replay; missing or ambiguous matches receive generic 401.
- [ ] Authentication and authorization occur inside the acceptance transaction and before replay.
- [ ] SQL store remains the sole production output-ownership authority; no volatile claim registry or
      memory fallback exists. Reuse an existing claim only when its intent and tuple match the
      record's already-set exact pointer; fail closed for an existing claim with an unset or
      inconsistent pointer, or a pointer without its matching claim. Do not modify or bypass 0003.
- [ ] Source attempt is the current persisted pointer at acceptance, finished, same-intent and exact
      tuple-matched; audited attempts are immutable and excluded from pruning.
- [ ] Transition event is exactly operator / `verification.review_resolved` / review-to-confirmed,
      with request intent and request-result-version matched to the record; acceptance, claim and
      operator/credential attribution agree. No `event.version` is assumed.
- [ ] Acceptance uses the approved write order, pre-commit SELECTs, complete rollback on failure,
      and success only after commit. Replay creates no duplicate event.
- [ ] All process, crash, concurrency, error-classification, privacy, retention and regression tests
      pass in an approved isolated runner using synthetic temporary SQLite only.
- [ ] Operator API uses approved status classification with endpoint-specific typed-error mapping;
      unexpected persistence/integrity/invariant errors and unknown internal failures are 500, not
      409. Existing donor-recheck behavior is unchanged. Route and payload details remain
      provisional pending compatibility review.
- [ ] Documentation accurately describes backup sensitivity, downgrade limitations, SQLite
      boundaries, provisional route/payload details and the absence of independent tamper evidence.
- [ ] Independent audit has no Critical or High findings; remaining findings/limitations are
      documented and explicitly accepted.
- [ ] Production verification/acceptance remains disabled. No E2.4 work is included.

## 13. Explicit non-goals and safety boundaries

- This is a plan only; it does not implement E2.3.3, E2.3.3 migration code, or any activation.
- Do not inspect, open through SQLite, modify, migrate, back up, or start
  `backend\.data\veilcare.db`; do not open or use `backend\.data\issuer_key.jwk.json`.
- Use only synthetic temporary SQLite test databases. Do not run tests in an environment where the
  test fixture would access a protected file. All future backend tests must run in a disposable
  source-only checkout without `backend\.data` or the protected
  `backend\.data\issuer_key.jwk.json`. Never weaken the existing guard, access protected files to
  establish readiness, or copy protected files into the isolated checkout.
- No real wallet, seed phrase, private key, viewing key, real transaction, real Zcash network
  operation, PostgreSQL, or payment operation.
- Do not implement E2.4, legacy-write concurrency, cross-path exclusivity, operator UI,
  dual-control workflow, automatic migration, public bootstrap, claims pruning, or unrelated
  identity/payment behavior.
- Do not create a replacement identity after terminal revocation; that remains out of scope and
  requires separate explicit approval. Do not implement or authorize `replace-revoked-operator`.
- Do not change the approved architecture without documenting the issue and obtaining approval.
- Do not stage, commit, push, reset, clean, amend, or rewrite Git history as part of planning.
- Do not activate production operator acceptance. Any later activation requires separate
  prerequisites and approval.
