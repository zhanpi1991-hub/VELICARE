---
sessionId: session-261218-180744-yofc
---

# VEILCARE Gate 9.0 — Unified Donation Lifecycle Design

# Requirements

### Overview & Goals
Design a backward-compatible end-to-end donation lifecycle for Gate 9.0 that connects intent creation, payment evidence, trusted verification, persistent operator decisions, permanent output claims, accounting eligibility, and privacy-safe projections. The selected architecture uses a versioned lifecycle aggregate as the single authoritative state owner; existing intent and verification rows remain facts/evidence and legacy projections, not competing authorities.

### Scope & Safety
- Step 1 implementation only is authorized in `D:\Projects\VEILCARE-Gate1-1`, limited to `backend\app\models.py`, `backend\app\services\donation_lifecycle.py`, `backend\app\services\verification\sql_store.py`, and `backend\migrations\versions\0005_donation_lifecycle.py`. No test files or test execution, migration execution, database operations, application startup, Git operations, or production activation are authorized; Steps 2–5 require separate exact-scope approvals.
- Source review is confined to `D:\Projects\VEILCARE-Gate1-1`; never access or probe any `.data` path or protected DB/key file. No real Zcash network, wallet, key, or transaction is used.
- The designated planning artifact `D:\Projects\VEILCARE\.junie\plans\gate7-downgrade-authorization.md` was accessed and updated as required by the planning workflow; no source code outside the isolated checkout was inspected or modified.
- Preserve the historical Gate 1–6 guarantees: durable unique output claims, persistent operator identity, strict idempotency/replay handling, audited verification history, protected retention, and safe downgrade refusal. Treat Gate 7 as **PASS WITH FINDINGS** and Gate 8 as source-audit completed, not formally closed.
- Keep legacy response fields and routes compatible; do not silently equate `DonationIntent.status == confirmed`, shared-token attestation, simulation, or a reader observation with verified payment or accounting acceptance.

### Success Criteria
- Every donation intent has one versioned lifecycle aggregate, with auditable transitions and explicit payment-assurance and accounting-decision meaning.
- Client evidence is only a hint; only a configured trusted verifier can establish verified payment, and only an explicit approved decision can establish accounting eligibility.
- Late evidence, reorgs, duplicate outputs, operator replay, and failures fail closed without losing permanent claims or audit history.
- Campaign/read APIs and frontend render distinct simulated, operator-attested, reader-verified, review, expired/late, and accounting-accepted states.
- All future implementation phases receive separate exact-scope authorization; real-reader integration and production activation are separately authorized and remain off by default.

# Technical Design

### Current Architecture & Evidence
- `backend\app\models.py:95–114` stores `DonationIntent` payment facts and legacy `status` (`awaiting_payment|confirmed|expired`); `:181–200` stores verification-only state, version, creation height, observed and claimed output identities. The verification row is documented as one per wallet-verified intent.
- `backend\app\routers\donations.py:96–129` creates only schema-allowed `simulated` and `testnet_manual` intents, creates a ZIP-321 request, stores a hashed receipt token, and writes a public audit event. `:141–157` simulation directly sets legacy status; `:160–185` uses the legacy shared token to mark a testnet intent confirmed and records txid/actor `operator`; `:51–70` expires non-wallet intents through a conditional update. `:188–199` receipt verification currently returns legacy status and txid.
- `backend\app\services\verification\intents.py:18–21,67–101` limits automatic verification to `testnet_wallet_verified`; the API schema cannot create that mode. Reader input requires persisted `created_height`; `:122–141` creation-height registration is explicitly test-only. `backend\app\main.py:68–70` leaves the production verification service unwired.
- `backend\app\services\verification\state.py:25–55,114–162` already handles pending, review, confirmed, expiration, late evidence, output movement, and reorg cases. `backend\app\services\verification\service.py:269–326` creates attempts, calls the reader outside the store transaction, then applies the result. `backend\app\services\verification\reader.py:1–8,65–97` states no real reader ships and `FakeReader` is synthetic/test-only. `backend\app\services\zcash\adapters.py:5–14,59–87` builds a testnet request to the operator address; it does not scan or verify the chain.
- `backend\app\services\verification\sql_store.py:785–858,886–1069` owns a `BEGIN IMMEDIATE` transaction and persistent acceptance writes; acceptance validates operator identity, expected version, attempt/output eligibility, idempotency/replay, and claims. Existing output claim constraints and immutability are in `backend\app\models.py:379–439` (the `(txid, output_pool, output_index)` identity and claim protections).
- `backend\app\routers\verification.py:63–88,125–177` exposes receipt-token recheck and persistent-credential acceptance; `backend\app\schemas.py:68–93,185–207` defines legacy intent and acceptance contracts. `backend\app\services\verification\operator_identity.py:131–164` authenticates persistent `vcop1_` credentials against identity and revocation state. There is no operator queue or operator UI in the existing frontend API.
- `backend\app\routers\campaigns.py:28–43` counts `DonationIntent.status == confirmed`; `backend\app\routers\transparency.py:16–43` exposes status counts and campaign progress. `frontend\src\lib\api.ts:38–61`, `frontend\src\lib\types.ts:58–99`, and `frontend\src\pages\Donate.tsx:42–47,63–79` use legacy states and polling only. These are legacy projections, not a unified verified-accounting view.
- Gate 7 downgrade handling is in `backend\app\migrations.py:906–994`; migration `backend\migrations\versions\0004_operator_acceptance.py:3–8,30–43` is the current approved additive-schema pattern and refuses unsafe loss of operator history. Preserve Gate 7’s pre-engine authorization and backup-first downgrade behavior.

### Architecture Decision & Data Flow
Use a dedicated `DonationLifecycle` aggregate (one row per intent) as the sole authoritative current lifecycle state; add an append-only lifecycle event ledger. `DonationIntent` remains the immutable-ish request/payment-facts record and legacy compatibility projection. `DonationVerification` and attempts remain verification evidence/engine records; any duplicated verification state is explicitly a subsystem projection updated in the same transaction, never an independent accounting decision. `VerificationService` and the persistent SQL unit of work are extended to commit aggregate, event, verification, acceptance, idempotency, and claim changes atomically. Route every state-changing operation, including intent creation, through one connection-bound unit of work; do not assume the donation router's ORM `Session` and `SqlVerificationStore`'s independent connection share a transaction.

```mermaid
graph LR
C[Campaign eligibility] --> I[Donation intent and request]
I --> L[Canonical lifecycle]
E[Receipt-auth evidence hint] --> L
L --> V[Trusted verifier and attempts]
V --> L
L --> O[Persistent operator decision]
O --> L
L --> Q[Privacy-safe projections]
L --> K[Permanent output claim]
Q --> D[Donor receipt]
Q --> P[Public campaign aggregates]
Q --> U[Operator review queue]
```

### Canonical State Contract
Proposed lifecycle states: `intent_open`, `evidence_submitted`, `verification_pending`, `verified_unaccepted`, `review_required`, `accounting_accepted`, `accounting_suspended`, `expired`, `simulated_complete`, `legacy_attested`, and `closed_ineligible`. Store a monotonic `version` for compare-and-set; store a fixed `evidence_assurance` such as `none`, `client_claim`, `operator_attested`, or `trusted_reader_verified`. At creation, require `accepts_veilcare_donations`, a permitted mode/listing, and an authorized recipient for any real transfer; record the applicable eligibility policy version, and do not infer donation authority from campaign source-verification status alone. Accounting eligibility is a derived projection of the canonical state plus approved policy, never inferred from `DonationIntent.status` or `evidence_assurance` alone. An `accounting_accepted` record must retain whether it was reader-verified or operator-attested; do not label the latter “verified.”

The append-only event records lifecycle version, event code, actor category and persistent operator/credential references when applicable, prior/next state, source attempt or evidence reference, idempotency-key digest, and timestamp. Never store raw bearer credentials, receipt tokens, memo text, wallet paths, keys, or donor-identifying documents in events. Enforce one lifecycle row per intent, monotonic version, immutable event history, unique idempotency request binding, and permanent output claim invariants at the database layer.

### State Transition Matrix
Every transition below uses one `BEGIN IMMEDIATE` write transaction for the canonical row, lifecycle event, applicable verification/acceptance records, idempotency record, and output claim. Reader/network I/O occurs outside that transaction; its result is applied later only if the expected version/attempt still matches. Audit events contain fixed codes and internal references, not raw credentials or public txid linkage.

| Current state | Event and preconditions | Authorized actor | Next state | Transaction, audit, idempotency, and failure behavior |
|---|---|---|---|---|
| None | Create intent only for an eligible campaign/mode; create request and receipt capability; obtain trusted creation-height evidence before enabling automatic verification. | Donor/API; server validates campaign and mode. | `intent_open` | Insert intent, aggregate, and creation event atomically. Add request idempotency: the first successful response returns the receipt token once; a repeated key/payload returns the same intent without reissuing that token, while key/payload mismatch conflicts. A client that loses the one-time token must create a new intent with a new key. Roll back all records if any insert/eligibility check fails. Do not create a wallet-verified intent if trusted creation height/service is unavailable. |
| `intent_open` | Receipt-authenticated evidence submission; optional txid is an untrusted lookup hint, never a status/output/confirmation assertion. | Donor holding receipt capability. | `evidence_submitted` | Persist evidence reference/digest and event; same actor/key/payload replays the prior result, changed payload under same key conflicts. Invalid receipt fails generically with no write. |
| `intent_open` or `evidence_submitted` | Verification starts; intent is eligible, reader enabled, height valid, lease/cooldown permits attempt. | Verification service. | `verification_pending` | Persist attempt/lease/version before reader call. Reader error or stale lease does not confirm; attempt outcome is recorded and retry policy retained. No usable height means no reader call and no verified state. |
| `verification_pending` | Trusted reader reports pending, not-found, error, rejected, ambiguous/multiple output, insufficient confirmations, or changed output. | Trusted verification service only. | `verification_pending` or `review_required` (expired candidate becomes late review). | Apply typed result with attempt and state event under expected-version CAS. `not_found` is not permanent failure; transient error preserves eligible prior state; rejected/ambiguous/moved/claimed output goes to review. Stale results are discarded/audited without overwriting newer state. |
| `verification_pending` | Trusted reader proves the expected reference/amount/output and required confirmation depth; output identity is valid and unclaimed. | Trusted verification service only. | `verified_unaccepted` | Persist trusted result, height/confirmation evidence, event, and permanent output claim atomically; duplicate same-intent observation is idempotent. Unique-claim conflict becomes `review_required`; no competing claim is overwritten. This state is not yet accounting eligible. |
| `intent_open`, `evidence_submitted`, or `verification_pending` | TTL expires with no eligible confirmed payment. | Clock/expiry worker or conditional request path. | `expired` | Conditional versioned update plus expiry event in one transaction; repeated expiry is no-op. No deletion and no inferred payment failure. |
| `expired` | Any late payment evidence/reader candidate appears. | Trusted verifier; donor may submit only a hint. | `review_required` with `late_payment_after_expiry`. | Persist the observation and reason, never auto-confirm or become eligible. Normal operator review/idempotency applies. Invalid or unverifiable evidence remains excluded. |
| `verified_unaccepted` or `review_required` | Explicit accept after reviewing an existing eligible source attempt and its exact output; expected version, active persistent operator credential, and acceptance feature enabled. Raw client hints and legacy shared-token attestations alone are insufficient. | Authenticated persistent operator. | `accounting_accepted` | Reuse SQL-store identity authentication and strict actor/request idempotency; atomically write lifecycle event, acceptance attribution, claim if not already claimed, verification event, and request. Exact replay returns original result; stale version, revoked credential, ambiguous output, or cross-intent claim fails without partial writes. The assurance label remains explicit; acceptance alone never asserts the chain facts were verified. |
| `review_required` | Operator declines/closes with a fixed reason and expected version. | Authenticated persistent operator. | `closed_ineligible` | Persist attributable decision and idempotency event; preserve attempts/audit and any permanent claim. Duplicate request replays; invalid reason/version rolls back. No public raw evidence is emitted. |
| `accounting_accepted` | Later trusted recheck detects disappearance, reorg, output movement, or policy invalidation. | Trusted verifier/service; operator for resolution. | `accounting_suspended` then `review_required` or re-accepted by a new explicit decision. | Append corrective event and remove from eligible aggregate projection; never delete/release the permanent output claim or prior acceptance audit. Reader outage alone does not suspend. Every resolution is versioned and attributable. |
| `intent_open` | Simulation endpoint confirms a demonstration-only simulated intent. | Demo endpoint; no payment actor. | `simulated_complete` | Preserve legacy response/audit behavior but mark simulation explicitly and never create output claim or accounting eligibility. Repeat returns stable no-change/conflict response. |
| Legacy `intent_open` or `expired` | Existing shared-token manual-confirm endpoint is used for a legacy `testnet_manual` intent. | Legacy shared-token route only. | `legacy_attested` or `review_required` for late evidence. | Preserve its existing response contract during compatibility period, but record assurance as `operator_attested`, never mark verified or persistently accepted, and exclude it from the new accepted-accounting projection. New lifecycle decisions require persistent `vcop1_` identity. |
| `evidence_submitted`, `verification_pending`, or `verified_unaccepted` | Same `(txid, output_pool, output_index)` repeats for the same intent, or a different intent presents an already-claimed output. An already accepted intent is never downgraded by a duplicate request. | Store constraint plus service/operator request. | Same state for same-intent replay; competing intent becomes/remains `review_required`. | Same-intent replay is idempotent; database unique claim is authoritative across concurrent writers. Cross-intent duplicate fails closed, is attributable internally, and never produces a second accepted aggregate; rollback leaves the existing claim and accepted state untouched. |

### API Contract & Compatibility
Keep existing paths and wire formats during the compatibility phase: `POST /api/donations/intents`, `GET /api/donations/intents/{id}`, `POST .../simulate-confirmation`, `POST /api/operator/donations/{id}/confirm`, `POST .../verification/recheck`, and `POST .../verification/accept`. Preserve current fields; add lifecycle data through a versioned/new resource rather than silently redefining legacy `status`.

Propose these additions:
- `GET /api/donations/intents/{id}/lifecycle` — receipt-token protected donor projection with lifecycle state, expiry, evidence assurance label, and next action; no txid/output identity or internal operator details.
- `POST /api/donations/intents/{id}/evidence` — receipt-token protected, strict, idempotent submission of an optional candidate txid/evidence reference; values remain untrusted until the configured reader independently verifies them.
- `GET /api/operator/donations/review-queue` — persistent operator credential required; returns only review facts necessary to decide, with pagination and no donor receipt token.
- `POST /api/operator/donations/{id}/decision` — persistent credential, `expected_version`, high-entropy idempotency key, `accept|decline`, fixed reason code and accepted output identity; no shared-token fallback. Existing `/verification/accept` remains compatible for its current review-resolution contract and must update the aggregate in the same store transaction.
- Existing `/verification/recheck` remains the no-body receipt-token trigger; optionally add a versioned lifecycle response while preserving its existing response shape for old clients.

Keep `operator_acceptance_enabled=False` default and the production verification service unwired. `operator_acceptance_enabled`/reader availability must be checked before credentials or database work, as the existing verification router does. Keep the shared-token confirmation strictly legacy and non-equivalent; its removal or response change requires a separately approved API deprecation.

### Database Evolution & Migration Strategy
Append a new additive migration after the existing `0004_operator_acceptance` revision; proposed path `backend\migrations\versions\0005_donation_lifecycle.py` must be confirmed against the migration graph before implementation. Add lifecycle aggregate/event tables, indexes, constraints and immutability rules; do not edit committed migrations `0001`–`0004` or remove/rename `DonationIntent` fields, verification attempts, operator identities, idempotency records, audit history, or permanent claims.

Backfill every existing intent without claiming provenance that is not present: awaiting/expired intents map to corresponding non-eligible lifecycle states; simulated confirmations map to `simulated_complete`; shared-token testnet confirmations map to `legacy_attested` with unknown/non-persistent actor attribution. Do not synthesize trusted reader results, creation heights, persistent operator identities, or output claims during backfill. Record a migration-origin event and preserve original legacy fields byte-for-byte where feasible.

The new migration must prove model/migration parity and refuse downgrade when lifecycle events, accepted decisions, or other protected history exists. Declare every dropped table in `DOWNGRADE_TABLES`; retain explicit confirmation, dry-run, verified-backup-first, preflight, transaction, foreign-key, and post-verification controls through the Gate 7 adapter. If safe losslessness cannot be proven, downgrade refuses and recovery is restore-from-verified-backup; no automatic deletion/repair.

### Failure and Recovery
- Database lock, integrity refusal, stale version, or output-claim uniqueness conflict rolls back the full write unit; return a typed retry/conflict outcome and retain the same idempotency key for safe retries.
- Reader timeout, invalid result, or unknown creation height never becomes verified; preserve any existing accepted state on transient read errors and require a trusted contradictory result before suspension.
- If a process stops after the external read but before result persistence, expire the attempt lease and retry under a new attempt; compare-and-set and unique claims prevent stale or duplicate results from overwriting newer state.
- A verified reorg suspends current accounting eligibility through an append-only corrective event but never deletes a permanent claim or prior acceptance. Reinstatement requires a new trusted result and explicit decision.
- If migration post-verification fails after commit, stop further lifecycle writes, preserve the verified backup, and use an operator-controlled restore/reconciliation procedure; do not auto-restore or discard later writes.

### Read Projections, Privacy & Authorization
- **Internal verification:** intent reference/amount/expiry, created height, attempt IDs, reason codes, mined height/confirmations, txid/output identity only where required for verification and claim integrity. No memo plaintext, raw receipt/operator tokens, keys/viewing keys, wallet paths, IP/user-agent, child or medical information.
- **Operator view:** campaign and intent facts needed for review, evidence assurance, attempt/reason summary, exact candidate output and confirmation data where policy permits. Require persistent `vcop1_` credential; generic auth failure, revocation/disable checks, optimistic version and idempotency. Never include receipt token or unnecessary private data.
- **Donor receipt:** own lifecycle state, amount/campaign, expiry, assurance label and safe next action under receipt capability; do not expose transaction/output identity, other intents, operator identity, or internal exception detail in the new projection.
- **Public transparency:** aggregate-only accepted totals and counts, no intent IDs, txids, output coordinates, references, receipt tokens, or operator credentials. Suppress small cohorts and consider delayed/coarsened aggregates to reduce campaign/amount/time linkage. Preserve existing legacy response fields but label legacy/manual/simulated totals accurately; do not call them verified.
- **Campaign accounting:** derive the new verified/accepted totals only from the canonical lifecycle projection and accepted evidence policy. Keep current legacy `confirmed_testnet_*` and `simulated_*` contract during migration; add separately named verified/accepted metrics rather than silently changing the meaning of current fields.

### Failure Modes, Dependencies & Authorization Gates
- **Blocking dependencies:** no production wallet reader exists; no trusted chain-tip/creation-height source or public wallet-verified intent creation exists; the current manual adapter pays to the operator's testnet address, not a campaign-controlled charitable recipient. Therefore the design is not a real-funds or production-ready donation system.
- **Reader boundary:** client txid/output/confirmation claims are hints only. A trusted reader must independently establish memo/reference, amount, network, output identity, mined height and confirmation depth. `FakeReader` remains test-only; no code may report `verified` from a fake or operator assertion.
- **Service activation:** production app remains unwired and disabled by default. Wiring a trusted reader, accepting real payment evidence, and any production/testnet network connection each need separate explicit authorization after independent security review.
- **Testing safety blocker:** the previously inspected `backend\tests\conftest.py:53–60,80–97` has an autouse fixture that probes the protected `.data` DB path. No ordinary pytest command may be run under the absolute no-probe rule until a separately authorized test-harness plan proves the protected fixture is not loaded; future tests must use synthetic temporary DBs only.
- **Per-phase approvals:** (1) lifecycle schema/backfill/migration and exact migration/test files; (2) intent/evidence/expiry API and compatibility behavior; (3) trusted reader, creation-height source, verifier and atomic store integration; (4) persistent operator queue/decision endpoints and feature flags; (5) privacy projections and frontend UX. Each requires a distinct authorization naming exact files, test permission, and whether any service/network access is allowed. Production activation is never implied.

# Testing

### Validation Approach
This is a design plan only; no tests are run. Future AI-agent validation requires separate phase-specific authorization, synthetic temporary SQLite databases, and a reviewed invocation that cannot load the `.data`-probing autouse fixture. Compare migration/model parity, transaction outcomes, legacy API compatibility, and aggregate projections without real chain/database access.

### Key Scenarios
- Transition-table coverage for create, evidence hint, reader pending/confirmed/rejected/error, expiry, late evidence, operator accept/decline, reorg/suspension, simulation, and legacy shared-token attestation.
- Atomicity tests prove lifecycle row/event, verification attempt/event, acceptance audit, idempotency, and claim either all commit or all roll back; stale versions and concurrent duplicate outputs fail closed.
- Property tests prove a candidate txid never sets `verified`; `accounting_accepted` requires an allowed decision; simulation and legacy attestation never enter verified totals; late evidence never auto-confirms.
- Migration tests prove additive backfill does not fabricate identity/evidence/claims, model/schema parity, protected-data refusal, safe refusal of populated downgrade, and unchanged Gate 7 backup/confirmation boundary.
- API tests cover generic receipt/operator authentication failures, disabled/unwired-before-auth behavior, old route/schema compatibility, strict evidence payloads, idempotent replay, and no sensitive-field leakage in donor/public projections.
- Frontend contract checks cover all lifecycle labels, error cases, receipt refresh/retry, accessible state messaging, and separation of simulation, operator attestation, reader verification, and accepted accounting state.

### Test Execution Boundary
No tests, migrations, app startup, database operations, or Git operations are authorized in this task. Do not use the reported historical test results as evidence for Gate 9. Any future execution requires explicit test and fixture-safety authorization.

# Delivery Steps

### ✓ Step 1: Define the canonical lifecycle aggregate and additive schema
The database has one versioned lifecycle record per donation intent and an append-only event ledger, with existing Gate 1–7 records preserved.
- Add lifecycle state/evidence/decision contracts and database constraints in `backend\app\models.py`; place pure transition rules in the proposed `backend\app\services\donation_lifecycle.py` and extend the existing persistent unit of work in `backend\app\services\verification\sql_store.py`.
- Add a new additive migration after `0004_operator_acceptance` (proposed `backend\migrations\versions\0005_donation_lifecycle.py`) with conservative legacy backfill and data-protected downgrade declarations.
- Preserve permanent claims, verification/operator history, and Gate 7 migration authorization; include parity and synthetic migration regression definitions only after separate authorization.

### * Step 2: Connect eligible intent creation, evidence hints, and expiry
Newly created intents initialize their lifecycle atomically, while submitted evidence remains explicitly untrusted until verification.
- Extend `backend\app\schemas.py` and `backend\app\routers\donations.py` with gated wallet-verified creation and receipt-capability lifecycle/evidence projections; preserve current endpoint fields.
- Record trusted creation height only through a separately approved trusted tip source; fail closed when unavailable, and do not expose a caller-supplied height as authority.
- Keep simulated and old shared-token confirmation on explicit `simulated`/`legacy_attested` lanes; make expiry and late evidence versioned, idempotent lifecycle events.

###   Step 3: Integrate trusted verification, claims, and persistent operator decisions
Verification and accounting decisions update the canonical lifecycle, existing verification evidence, acceptance audit, idempotency, and permanent claim atomically.
- Extend `backend\app\services\verification\service.py`, `backend\app\services\verification\state.py`, `backend\app\services\verification\intents.py`, `backend\app\services\verification\reader.py`, and `backend\app\services\verification\sql_store.py` to consume persisted lifecycle facts, trusted attempts, confirmations, reorgs, and compare-and-set versions.
- Reuse the persistent identity/credential checks in `backend\app\services\verification\operator_identity.py` and Gate 3 transaction/replay protections in `backend\app\services\verification\sql_store.py`; add a review queue/decision API in `backend\app\routers\verification.py` only under default-off controls.
- Keep `FakeReader` test-only; real reader, network access, production wiring, and automatic accounting policy require separate explicit authorization beyond this design.

###   Step 4: Add compatible privacy-safe API and accounting projections
Donor, operator, campaign, and public views read from the canonical aggregate without redefining legacy response contracts or exposing transaction-level linkage publicly.
- Add explicit lifecycle and operator review schemas/routes while retaining existing donation, recheck, acceptance, receipt, and shared-token route contracts during a documented deprecation period.
- Update `backend\app\routers\campaigns.py`, `backend\app\routers\transparency.py`, and `backend\app\routers\donations.py` so verified/accepted aggregates derive only from canonical eligible states; retain separate legacy/manual/simulation metrics.
- Apply field allowlists, generic auth failures, privacy-safe audit details, suppression/delay policy for small public cohorts, and tests for no txid/output/credential leakage.

###   Step 5: Deliver donor/operator frontend states and synthetic contract regressions
The frontend presents accurate lifecycle states and the relevant synthetic regression definitions cover the complete integration without representing demo behavior as verified payment.
- Extend `frontend\src\lib\types.ts` and `frontend\src\lib\api.ts`; update `frontend\src\pages\Donate.tsx` and add a proposed `frontend\src\pages\OperatorReview.tsx` workflow routed from `frontend\src\App.tsx` only when separately authorized.
- Keep operator credentials out of persistent browser storage; show separate labels for simulated, legacy operator-attested, reader-verified, review-required, expired/late, and accounting-accepted/suspended states.
- Add/adjust focused backend API, state, store, migration and frontend contract tests using synthetic data; execute only after separate test authorization and proof the `.data`-probing fixture is excluded.