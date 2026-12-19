# E2.3.3 Architecture Proposal: Persistent Operator Acceptance

**Status:** Proposal only. No implementation is authorized by this document. The previously
approved decisions below are treated as fixed constraints. Provisional implementation details
remain subject to compatibility review and explicit implementation approval.

**Date:** 2026-12-14

## 1. Scope and non-goals

E2.3.3 will define a persistent, attributable, idempotent operator decision that can move one
eligible verification intent from `review` to `confirmed`, and only while claiming the exact
verified output in the same SQLite transaction. The operator's authenticated identity and the
accepted output must be recoverable from permanent database records after restart.

This proposal covers the verification service, its SQL store, an operator-facing API contract, and
the schema needed to bind an acceptance to an operator. It does not activate automatic wallet
verification or wire a `VerificationService` into production startup. The current service remains
unset in `create_app`; any production activation needs a separate approved plan for the reader,
trusted tip source, and remaining E2/E3 prerequisites.

Non-goals:

* E2.4 legacy-write concurrency or cross-path exclusivity.
* Changes to the legacy `testnet_manual` confirmation endpoint or its shared
  `VEILCARE_OPERATOR_TOKEN`.
* Real wallet access, transaction construction, broadcasting, or Zcash network verification.
* PostgreSQL, network filesystems, multi-host SQLite, or claims of power-loss durability.
* Automatic migration, startup provisioning, automatic operator creation, or claim pruning.
* External identity providers, SSO, a new operator UI, or a public audit-chain redesign.
* Dual-control/two-person approval in the hackathon MVP. The MVP has one authorized operator;
  future dual control is a separate capability, not a second implicit check.
* Identity-less acceptance, txid-only acceptance, or automatic release of claims.

## 2. Existing architecture baseline

### Previously approved constraints

E2.2's decisions U4 and U5 and the E1 verification architecture establish that operator
idempotency is durable, the key is high-entropy, and acceptance without one acceptable output
identity is refused. E2.3.1 added SQLite output claims; E2.3.2 removed the volatile production
claim registry and added typed integrity errors. Preserve these guarantees:

* SQLite is the sole supported persistence target for this phase. Verification writes use
  `BEGIN IMMEDIATE`, foreign keys are enabled, and a bounded busy timeout is configured.
* `verification_output_claims` is the sole production authority for output ownership. A claim is
  permanent; its key is `(txid, output_pool, output_index)`, and `UNIQUE(intent_id)` limits an
  intent to one claim. A new claim is allowed only with an unset record pointer and no existing
  claim for the output or intent. Reuse is allowed only when the record already has a non-null
  pointer and the permanent same-intent claim matches that complete tuple exactly. An existing
  claim with an unset pointer, or any inconsistent/unsupported pointer or claim state, fails closed;
  claims are never repaired, transferred, deleted, or replaced.
* A confirmation and any new claim are written in one transaction. Competing writers must not both
  confirm the same output for different intents.
* `0003_output_claims` is frozen. Future schema changes belong in a new revision, not an edit to
  migration 0003.
* Raw idempotency keys are never persisted; the existing format is 32 cryptographically random
  bytes encoded as unpadded base64url, with SHA-256 stored in
  `verification_operator_requests.key_hash`.
* Verification events and output claims are permanent and are not pruned. The existing explicit
  retention command can prune some old, unreferenced verification attempts; an attempt referenced
  by a new acceptance audit must be protected from that pruning. Existing history is not deleted or
  retroactively attributed to an operator.
* Migrations and database administration remain explicit operator actions, never automatic startup
  behavior.
* The hackathon MVP has one authorized operator. The design must not make a future second approval
  structurally impossible, but dual control is not part of E2.3.3.
* The first operator is provisioned only by an explicit local administrative CLI operation. No
  unauthenticated API call or client-supplied identity can create, name, or assign an operator.
* A valid current credential is required before returning an idempotent result. Revoked or invalid
  credentials receive no prior acceptance result.
* Decline workflows and unrelated state transitions are outside E2.3.3.

### Current implementation findings

* Migration 0002 provides the permanent `verification_operator_requests` structure. Migration
  0003 adds `verification_output_claims`, `verification_operator_acceptances`, the parent-pointer
  index, and triggers enforcing verifier-claim provenance, operator request/acceptance/output
  consistency, immutability of claims/requests/acceptances, and record state consistency. It does
  **not** bind an operator acceptance to a verifier source attempt or attribute a
  `verification_events` row to an operator request; those are proposed 0004 responsibilities.
  Operator acceptance output is recorded separately because 0002 is frozen.
* `VerificationOperatorRequest` stores the global key hash, intent, accept/decline decision,
  expected/result versions, result state, outcome, reason, and timestamp. It does **not** store an
  operator identity.
* `VerificationOperatorAcceptance` records `key_hash`, `intent_id`, and the accepted
  `(txid, output_pool, output_index)`. It does **not** record who accepted it.
* `VerificationService.resolve_review(accept=True)` validates the key and exact identity, then
  refuses SQL-backed acceptance unless `supports_operator_acceptance is True`. The SQL store sets
  it to `False`; its flush path also rejects a review-to-confirmed operator transition. The service
  currently receives the intent, decision, expected version, and key; it derives the candidate from
  persisted verification state rather than taking an output tuple from the caller.
* The in-memory reference store permits acceptance for shared tests only. It is not a production
  fallback. Thirteen SQL acceptance test cases remain skipped pending this phase.
* SQL-backed decline remains a distinct internal `review -> expired` operation; it is not exposed
  through an operator-acceptance API.
* There is no operator-acceptance route. The only verification route is the donor recheck route.
  `create_app` leaves `verification_service` unset, so production verification is unavailable.
* The existing `VEILCARE_OPERATOR_TOKEN` is a single shared bearer token for the separate legacy
  `testnet_manual` confirmation route. It provides no per-person identity and is not suitable as
  evidence of which operator accepted a wallet-verified output.
* `verification_events` records an `operator` actor and state transition but has no operator ID,
  credential ID, idempotency reference, or output tuple. It is internal verification history, not
  independently tamper-evident evidence. It is intended to be append-only, but 0002/0003 do not
  install an event immutability or operator-attribution trigger. The public hash-chained
  `audit_events` has a known fork race and is not an E2.3.3 dependency.
* The E2.3.2 final audit's Low finding about `VerificationService.store` being replaceable between
  the two `recheck` transactions remains a separate limitation. This acceptance design uses one
  validated store and one transaction; it does not claim to resolve that `recheck` finding.

**Source-report gap:** a standalone E2.3.1 implementation report was not present in the repository
inventory. The E2.3.1 baseline here was reconstructed from E1/E2.2 architecture, migration 0003,
and the E2.3.2 baseline and final audit reports. This proposal does not claim to have read a missing
report.

## 3. Data model proposal

Keep migration 0003 unchanged. Add a new explicit SQLite migration (provisionally revision 0004)
that creates operator identity, credential, and acceptance-audit records. Do not add PII unless a
separate requirement justifies it.

| Proposed table | Durable contents | Purpose |
|---|---|---|
| `verification_operator_identities` | System-generated opaque `operator_id`, current status (`active`, `disabled`, or terminal `revoked`), and narrow acceptance capability | Resolve a credential to a stable, non-self-asserted principal and check current authorization. Do not store a name, email, or other personal identity. Creation time is available from the lifecycle event. |
| `verification_operator_credentials` | Opaque `credential_id`, `operator_id` foreign key, domain-separated SHA-256 digest of a random bearer credential, creation/revocation timestamps | Authenticate and revoke credentials without storing bearer secrets. The credential digest is globally unique across every credential row and state. The MVP permits at most one active credential per identity. |
| `verification_operator_identity_events` | Immutable action, subject and optional related operator/credential foreign keys, actor (`operator_id` or fixed `local_admin`), timestamp | Preserve bootstrap, disable/enable, rotation, and revocation history. A bootstrap event has no client-supplied actor; no free-text identity or reason is required. |
| `verification_operator_acceptance_audit` | `key_hash` primary key with separate foreign keys to the request and acceptance tables; `operator_id`, `credential_id`, and source attempt foreign keys | Attribute a committed acceptance to the authenticated identity and credential and link it to verifier provenance. Intent, versions, output tuple, and event time are obtained through the referenced request, acceptance, claim, attempt, and transition-event rows rather than copied here. |

Use a SQLite partial unique index to allow at most one active identity with acceptance capability,
and a second partial unique index to allow at most one unrevoked credential per identity in the MVP.
The first bootstrap creates the sole active identity. Disabling it leaves no authorized operator and
must fail closed. These indexes are MVP constraints, not a dual-control mechanism; future
multi-person approval needs a separately approved schema and policy.

Add SQLite-supported primary/unique/check/not-null constraints, foreign keys, and statement-time
triggers for immutable rows and locally checkable relationships. Triggers are not deferrable and do
not run at commit. The deferred foreign keys in the proposed write path are sequencing
dependencies, not a circular foreign-key cycle:

* Migration 0003 declares `verification_operator_acceptances.key_hash ->
  verification_operator_requests.key_hash` deferred because the acceptance row must be inserted
  before the request. `tg_voa_insert` rejects an already-existing request, while `tg_vor_insert`
  requires the acceptance row to exist when the request is inserted.
* Revision 0004 must declare the audit row's FK `key_hash ->
  verification_operator_requests.key_hash` deferred because the audit row must also precede the
  request so the new request-insert trigger can require attribution. Its separate FK
  `key_hash -> verification_operator_acceptances.key_hash` can be immediate because the acceptance
  row was inserted first.
* Migration 0003 declares the output claim's composite FK to the verification record's
  `(intent_id, claimed_txid, claimed_output_pool, claimed_output_index)` pointer deferred. The
  claim is inserted before the record update sets that pointer; the FK is satisfied by the end of
  the transaction. This is a temporary parent-key dependency, not a reverse FK from the record to
  the claim.

SQLite checks deferred foreign keys at commit; immediate foreign keys are checked at their
statements. These are separate FK constraints: the audit-to-acceptance relationship is checked
when the audit row is inserted; the audit-to-request relationship is checked by SQLite at
`COMMIT`. A successful commit therefore follows a successful immediate check and a successful
deferred check; one FK does not imply the other. The existing acceptance-to-request FK and the
claim-to-record-pointer FK are also checked at `COMMIT`. Enforce other cross-row invariants with
the ordered write sequence and application validation inside the same transaction, not with
commit-time triggers.

Revision 0004 should add a nullable `operator_request_hash` FK on `verification_events`, with a
unique non-null index, and populate it only for acceptance transitions. Existing events and
non-acceptance transitions keep NULL. The FK proves only that the referenced request key exists;
it does not prove that the event is the right transition, matches the accepted output, or identifies
the attributed operator.

A revision-0004 `BEFORE INSERT` event trigger must enforce these predicates when the event row is
inserted, after the record update and all referenced rows exist:

* A `review -> confirmed` event cannot be inserted without a non-NULL `operator_request_hash`.
  Conversely, any non-NULL request hash is valid only on the exact operator acceptance event below.
  Existing events and non-acceptance transitions, including declines, keep a NULL link.
* `NEW.actor = 'operator'`, `NEW.action = 'verification.review_resolved'`,
  `NEW.from_state = 'review'`, and `NEW.to_state = 'confirmed'`.
* `NEW.operator_request_hash` identifies a request whose `intent_id` equals `NEW.intent_id`; the
  request is an acceptance (`accept = 1`, `result_state = 'confirmed'`,
  `outcome = 'operator_resolved'`), and its `result_version` equals the current confirmed record's
  version. The record's `confirmation_method` is `operator_reviewed`, and its version is exactly
  the request's `expected_version + 1`.
* The request's acceptance row has the same request key and intent. Its exact accepted
  `(txid, output_pool, output_index)` equals both the record's claimed pointer and the output
  claim for that intent. A pre-existing claim is reusable only when the record already has a
  non-null pointer equal to the exact tuple and that permanent claim belongs to the same intent.
  If the pointer is unset or inconsistent, fail closed; do not insert a duplicate claim, attach or
  repair a pointer, or change the original claim provenance.
* The request key resolves to exactly one immutable acceptance-attribution row. That row's
  `operator_id` and `credential_id` resolve to the identity and credential used for this request;
  the credential belongs to that identity, and both the identity's acceptance capability and the
  credential were active when authorization occurred. The attribution row is the
  operator/credential link for the event; the event FK alone is not.

The application must repeat these semantic checks with `SELECT`s in the same transaction before
`COMMIT`. The trigger runs at the event insert statement, not at commit. A revision-0004 trigger
must also prevent later update or deletion of linked acceptance events. Migration 0003 defines no
trigger on `verification_events`; its existing actor/action checks do not enforce this exact
transition or operator attribution.

### Proposed verifier source-attempt rule

For a new acceptance, `source_attempt_id` is derived from persisted state inside the transaction;
it is never accepted from the client. At the instant the acceptance-attribution row is inserted,
it must equal `donation_verifications.last_result_attempt_id`. A new revision-0004
`BEFORE INSERT` trigger on `verification_operator_acceptance_audit` must require all of the
following:

* The referenced record is still in `review`, has the exact accepted `seen_*` tuple, and has no
  ambiguous review reason (`payment_identity_changed`, `confirmed_payment_moved`, or
  `multiple_outputs_carry_reference`).
* `NEW.source_attempt_id = donation_verifications.last_result_attempt_id`. The referenced
  `verification_attempts` row exists, is finished, has outcome `applied` or `no_change`, is for
  the same intent, and has a candidate result status (`pending`, `confirmed`, or `rejected`).
* The attempt's complete `(txid, output_pool, output_index)` equals the record's complete
  `seen_*` tuple and the already-inserted acceptance row's complete accepted tuple. A missing,
  stale, ambiguous, dangling, cross-intent, or mismatched pointer/result refuses the insert.

The audit row's FK to `verification_attempts.attempt_id` provides existence only. The trigger
must enforce pointer equality and semantic tuple/intent/result equality; the application must
perform the same checks before writing and again in its pre-commit validation. The existing
`last_result_attempt_id` column is not itself a foreign key, and 0003 has no trigger tying it or
`seen_*` to an attempt. Do not describe this proposed check as an existing database guarantee.
The source row must remain immutable after attribution: revision 0004 must add `BEFORE UPDATE`
and `BEFORE DELETE` triggers on `verification_attempts` that refuse changes when the attempt is
referenced by an acceptance-audit row.

E2.3.3 imposes no arbitrary maximum age on verifier results. Here, stale provenance means the
source attempt is no longer the record's current `last_result_attempt_id`, or the required current
state, version, or provenance checks no longer match; an elapsed-time threshold alone does not
make a result stale. If re-verification is required, obtain a new verifier result and make it the
current persisted result before accepting.

The explicit retention command also needs a future implementation change. Current
`backend\app\services\verification\retention.py:13–14,91–112` selects attempts based on the
record's `last_attempt_id`, `last_result_attempt_id`, and `in_flight_attempt_id`; it does not
consider acceptance-audit references. Revision 0004 implementation must exclude every attempt
referenced by `verification_operator_acceptance_audit.source_attempt_id` from pruning and add a
retention regression test. The FK would otherwise make deletion fail, but relying on an FK error is
not a correct retention policy.

### Existing-source evidence

These are source facts, not proposed 0004 constraints:

* `backend\migrations\versions\0002_verification_state.py:57,67,98–130,139–151` defines the
  persisted `seen_*` fields, a plain nullable `last_result_attempt_id` (no FK), verifier attempt
  identity/result fields, and event actor/action/state fields. It has no operator request link on
  events.
* `backend\migrations\versions\0003_output_claims.py:73–83` defines verifier/operator claim
  provenance; `:90–96` acceptance checks; `:103–112` request checks; `:119–124` claim-attempt
  freezing; and `:128–159` record state/identity checks. The remaining triggers at `:85–88`,
  `:98–101`, and `:114–117` enforce claim, acceptance, and request immutability. Its deferred FKs
  are the acceptance-to-request FK at `:237` and claim-to-record-pointer FK at `:259–263`.
* `backend\app\services\verification\service.py:213–228,373–413` validates the in-memory
  candidate, stores verifier output, updates `seen_identity` when the state decision observes an
  output, and advances the applied-result fields. `backend\app\services\verification\state.py:121–123`
  shows that review-state checks record results without changing `seen_identity`.
* `backend\app\services\verification\sql_store.py:404–419,637,656–663` reloads the result through
  `last_result_attempt_id` and persists that pointer; this is application-level lineage, not an
  FK tying the pointer or `seen_*` to the attempt.
* `backend\app\services\verification\retention.py:13–14,91–112,161–165` documents/selects
  prunable attempts and checks the existing record pointers, but does not check future acceptance
  attribution references.

The existing request table remains the idempotency source of truth. Its globally unique
`key_hash` is retained; no rebuild of 0003 is proposed. The new acceptance audit row binds that
request hash to the authenticated operator, credential, and source attempt by foreign-key
references. The linked request and acceptance rows provide intent, version, and exact output
evidence. Revision 0004 also adds the nullable request-hash link to `verification_events` described
above; it does not edit migration 0003. These FKs establish row existence; the statement-time
triggers and in-transaction application checks above establish the proposed semantic links.
Existing identity-less decline history is preserved as historical data and is not backfilled.
E2.3.3's acceptance endpoint must not create identity-less acceptances.

Identity and credential rows are never deleted. Disabling an identity blocks new acceptances and is
reversible only by an explicit privileged action. Credential revocation and identity revocation are
terminal. Historical acceptance records remain valid evidence of who was authorized at acceptance
time; later revocation does not rewrite them. Lifecycle changes append an identity event rather
than replacing earlier events. The first-provisioning event records a fixed `local_admin` actor,
not a purported human identity.

## 4. State machine

The only new verification transition is:

```text
review(version = v, exact eligible candidate)
  -- authorized, idempotent operator acceptance -->
confirmed(version = v + 1, confirmation_method = operator_reviewed)
```

The transition commits only with its request record, acceptance record, permanent output claim (or
verification that the same intent already has a non-null pointer to that exact permanent claim),
operator audit record, and `verification_events` transition entry. A new claim is allowed only
when the record pointer is unset and no permanent claim exists for the output or intent. Existing
claim reuse requires both the already-set pointer and permanent same-intent claim to match the
complete tuple `(txid, output_pool, output_index)` before the acceptance transaction attempts to
update the record. The current `review` reason and exact candidate must satisfy the existing
`acceptable_identity` rules; ambiguous review reasons remain ineligible.

No transition is allowed from a stale version, a non-review state, a missing/ambiguous candidate,
or an output owned by another intent. A rejected request leaves the verification state and claim
ownership unchanged. Existing claims are never transferred or released. A same-intent claim may be
reused only when the record already has a non-null pointer and the permanent claim row belongs to
that intent and matches the exact complete output tuple. An existing claim with an unset pointer,
or any inconsistent or unsupported pointer/claim state, fails closed. The database must not create
a second claim for that intent.

If existing state-machine behavior later returns a previously confirmed intent to `review`, a new
acceptance episode, if allowed by the approved transition rules, requires a new idempotency key and
its own audit event. It may reuse the same intent-owned claim only if the record already has a
non-null pointer matching that permanent claim's exact tuple; otherwise it fails closed. It never
creates a duplicate or transfers/replaces a claim. Replaying either episode's key returns only that
episode's stored result.

Decline (`review -> expired`) is already a distinct internal service operation and is outside
E2.3.3. Do not expose it through the new endpoint or change its behavior in this phase. Identity-
bound declines, if needed, are separate future scope.

## 5. API contract and approved error classification

Provisional endpoint:

```http
POST /api/operator/verification/intents/{intent_id}/accept
Authorization: Bearer <per-operator-credential>
Idempotency-Key: <32-byte token_urlsafe value>
Content-Type: application/json

{
  "expected_version": 7,
  "txid": "<64 lowercase hexadecimal characters>",
  "output_pool": 4,
  "output_index": 12
}
```

The route path, request/response schemas, and field names shown above remain provisional pending
compatibility review. The HTTP status/error classification in Section 11 is approved and is not
provisional. The body does not contain an `operator_id`; the server derives identity only from the
authenticated credential. The idempotency key is sent once per logical request and reused verbatim
for retries. Do not log request headers, the body, or raw credentials/keys in application, proxy,
tracing, or error logs.

The final success response fields remain subject to compatibility review. Return HTTP 200 for both
successful acceptance and permitted authenticated replay. Include the accepted output tuple only
if the approved success response explicitly requires it. Never return the bearer credential, raw
idempotency key, credential digest, SQL details, or filesystem paths. A retry of the same request
returns the original logical outcome and same result version; it must not create a second
transition or audit event.

The endpoint remains unavailable when the verification service is not configured. This proposal
does not authorize wiring a verifier, reader, or wallet integration into production startup.

## 6. Authorization model

### Proposed model

Use locally provisioned, per-operator bearer credentials; do not introduce an external identity
provider for this phase. Generate exactly 32 random secret bytes using an OS-backed cryptographic
generator. Represent the bearer value as `vcop1_` followed by the canonical unpadded base64url
encoding of those bytes (43 characters; 49 characters total). On receipt, require the exact
`vcop1_` prefix and 43-character base64url alphabet, decode strictly to exactly 32 bytes, then
re-encode and require byte-for-byte equality with the supplied payload to reject non-canonical
forms. Hash the decoded secret bytes—not the textual token—using SHA-256 over the exact byte
concatenation `ASCII("VEILCARE:operator-bearer:v1") || 0x00 || secret_bytes`, where `0x00` is one
NUL byte and `secret_bytes` is exactly the decoded 32 bytes. Store the resulting digest as 64
lowercase hexadecimal characters.
Its public identity is not a client-supplied header or body field:
the server hashes the credential, looks it up in SQLite, and derives the associated opaque
`operator_id`. The MVP has exactly one active identity with the acceptance capability; authorization
does not depend on a client-supplied role.

Authentication must perform the following sequence inside the acceptance transaction:

1. Parse the exact credential format and derive the domain-separated SHA-256 digest.
2. Query the credential table by exact digest.
3. Require exactly one matching credential row. No match or more than one match is ambiguous or
   unauthorized and fails closed.
4. Verify that the credential row's `operator_id` refers to exactly one existing identity.
5. Verify the credential's ownership is internally consistent and that the credential is active:
   `revoked_at IS NULL` and no lifecycle state contradicts active status.
6. Verify that the referenced identity exists, is `active`, and has acceptance capability.
7. Only after all checks succeed may the transaction continue to the idempotency replay lookup.

Unknown, disabled, revoked, missing-owner, inconsistent-owner, invalid-state, ambiguous, or
duplicate-digest lookup results receive the same generic HTTP 401. The public response must not
disclose whether an identity or credential exists. The global credential-digest uniqueness
constraint prevents duplicate rows, while exact-one-row lookup remains a fail-closed application
and trigger backstop against malformed or legacy data.

High entropy is essential; a digest does not make a weak credential safe. Generate and show a
credential only through the explicit local administrative CLI described below; show it once and
never place the raw value in source, environment examples, database records, backups, logs, or
crash reports. Generate it in-process, never accept it as a command-line argument or environment
value, and refuse provisioning when standard input/output are not interactive terminals. The
operator must transfer it directly to an approved password manager; the CLI must not write it to a
file, clipboard, database, log, or support bundle. Credential rotation mints a fresh credential
and revokes the old one in one explicit transaction. Do not print an old credential or allow
credential overlap in the MVP.

**First-operator bootstrap:** a local administrative CLI is the only provisioning path. It must:

1. Require an interactive terminal and explicit confirmation (for example, typing
   `PROVISION FIRST OPERATOR`), and explain that this creates the sole MVP operator.
2. Begin a SQLite `BEGIN IMMEDIATE` transaction, verify inside it that no operator identity exists,
   generate the opaque operator and credential IDs, and create the credential secret in memory.
   The command accepts no caller-supplied `operator_id` and assigns no client-supplied identity.
3. Persist only the operator row, credential digest, and a lifecycle event with action
   `first_operator_bootstrapped` and actor `local_admin`. If any database step fails, roll back and
   emit no secret.
4. Display the newly generated credential once to the terminal after commit, with instructions to
   save it directly in an approved password manager. Never echo it in subsequent CLI output.

Bootstrap is single-use: any rerun refuses if an identity row or lifecycle history exists. It must
not become a no-op success, silently rotate a credential, or create a second identity. Public APIs
cannot bootstrap, re-bootstrap, assign an identity, or accept a client-supplied `operator_id`.
Creating a replacement identity after terminal revocation is outside E2.3.3. No replacement
identity command, workflow, public recovery endpoint, database backdoor, or automatic replacement
is authorized. A future replacement mechanism requires a separate architecture proposal and
explicit approval.

If the process terminates after commit but before the credential is captured, the raw value cannot
be recovered. An authorized local administrator must explicitly rotate the credential for the same
identity; do not add a public recovery endpoint, identity reassignment, or database backdoor. The
CLI must not echo command input, enable shell tracing, include the secret in exception text, or
forward it to logs, tracing, crash reporting, clipboard, or support bundles. Operators must use a
non-recording local terminal, disable terminal/session recording and shell history capture, and
transfer the value directly to an approved password manager. The CLI must refuse non-interactive
output, but cannot detect every form of console capture, remote-session recording, or host
administrator access. The host and local database remain trusted parts of this model. Recovery from
database loss requires restoring an encrypted, access-controlled, verified backup and testing the
restoration procedure; identity must not be inferred or reconstructed from logs or donor records.

The same explicit local CLI is proposed for disable/enable, revoke, and rotation operations. E2.3.3
provisions the first operator only. Creating a replacement identity after terminal revocation is
out of scope and requires separate explicit approval; no replacement-identity operation is
authorized here. Normal provisioning of additional simultaneous operators is future scope even
though the schema can represent more than one.
`BEGIN IMMEDIATE` and uniqueness/trigger checks prevent concurrent bootstrap or rotation races.
Every lifecycle operation requires explicit confirmation, writes a permanent lifecycle event, and
never deletes identity or credential history. Revoking the only credential without a replacement
leaves the service unavailable to operators until an explicit local rotation provisions a
replacement credential for the same identity. A disabled identity is denied with the same generic
401 used for other unavailable operator credentials until an explicit local administrator action
re-enables it; a revoked identity or credential is terminal and denied with generic 401. Any
replacement identity after terminal revocation is outside this scope, requires separate explicit
approval, and must not be implemented or authorized by this proposal. Historical identities and
their audit history remain intact.

Resolve the credential and check identity/credential state **inside the acceptance transaction**.
This ensures a concurrent disable/revocation operation, if implemented against the same SQLite
file and `BEGIN IMMEDIATE` discipline, is serialized with acceptance. A credential revoked before
the acceptance transaction's authorization check cannot accept. A revocation after a committed
acceptance does not retroactively invalidate it.

Do not reuse the global `VEILCARE_OPERATOR_TOKEN`: it is shared by the legacy testnet-manual
endpoint and cannot distinguish people. Do not trust `X-Operator-ID`, client-supplied names, or
operator IDs in request bodies. Keep the logged/audited identity opaque and avoid names, email
addresses, or other unnecessary personal data.

The single-operator MVP has no independent second-person check: compromise of the operator
credential or trusted host can permit any otherwise eligible review to be accepted. A second
operator, high-value or regulated use, a separation-of-duties requirement, an operator dispute, or
a credential/host compromise must trigger a security review and make dual control mandatory before
broader deployment. Dual control would require distinct active identities, independent approvals,
and atomic quorum evidence; it is future architecture, not an E2.3.3 MVP feature.

### Authorization failures

Missing, malformed, unknown, disabled, or revoked credentials, credentials for disabled or revoked
identities, and identities without acceptance capability receive one generic 401 response,
avoiding an operator-enumeration oracle.
Internal structured logs may classify the failure without recording the credential, request key,
or output tuple.

### Identity and credential lifecycle constraints

The 0004 schema must make the lifecycle state machine enforceable by SQLite as well as by the
administrative application. Identity and credential state are mutable only through the approved
transitions below; lifecycle history is append-only and distinct from current state.

Operator identities use `active`, `disabled`, and terminal `revoked` states.

| Entity | Current state | Requested state | Allowed? | Reason |
|---|---|---|---:|---|
| Identity | active | disabled | Yes | Explicit local disable. |
| Identity | disabled | active | Yes | Explicit authorized enable. |
| Identity | active | revoked | Yes | Terminal identity revocation. |
| Identity | disabled | revoked | Yes | Terminal identity revocation. |
| Identity | revoked | active | No | Terminal revocation is irreversible. |
| Identity | revoked | disabled | No | Terminal revocation is irreversible. |
| Identity | any | any owner/ID change | No | Identity ownership and opaque identity IDs are immutable. |
| Credential | active | revoked | Yes | Credential revocation is terminal. |
| Credential | revoked | active | No | Revocation timestamp cannot be cleared or reversed. |
| Credential | active/revoked | owner change | No | Credential ownership is immutable after creation. |

Revision 0004 must include:

* `CHECK` constraints enumerating valid identity states and credential states. For the MVP,
  credential state is represented by `revoked_at IS NULL` for active and `revoked_at IS NOT NULL`
  for revoked; no additional active-like state is allowed.
* Identity and credential status updates are state-transition updates, not free-form mutable
  fields. A same-state update is permitted only as a true no-op: every protected lifecycle field,
  opaque identifier, ownership reference, creation/revocation timestamp, digest, and acceptance
  capability must remain unchanged. It must not set or clear a timestamp, change ownership or
  identifiers, or change acceptance capability. Any same-state attempt to change a protected field
  is rejected by the update trigger. Unrelated future mutable fields may be added only with a
  separate architecture decision.
* Identity and credential timestamp/state combinations must be internally consistent. An identity
  is revoked only when its terminal revocation timestamp/state is present. A credential may not
  be active after a revocation timestamp is set.
* Identity acceptance capability is narrow authorization metadata, not an independent role or
  replacement mechanism. The invariant is: `active` identities have acceptance capability; `disabled`
  and `revoked` identities do not. `disabled` cannot be elevated while disabled, and `revoked`
  cannot gain or retain acceptance capability. Re-enabling a disabled identity requires the
  approved `disabled -> active` lifecycle operation, atomically restoring active status and
  acceptance capability; it does not create or replace a credential.
* An independent SQL update cannot set acceptance capability on a disabled or revoked identity,
  and cannot use a capability flag to bypass terminal revocation. Authentication must require both
  the active identity state and active acceptance capability. The application authorization check
  repeats this invariant inside the acceptance transaction before idempotency replay.
* `BEFORE UPDATE` triggers preventing every identity transition except active→disabled,
  disabled→active, active→revoked, and disabled→revoked. A trigger must also reject changes to
  opaque identity ID, identity ownership fields, and terminal revocation evidence.
* `BEFORE UPDATE` triggers preventing a credential revocation timestamp from being cleared or
  changed to a value that reactivates it, and preventing credential state or ownership changes
  except setting the approved terminal revocation timestamp by an authorized lifecycle operation.
* Credential identifiers and creation evidence are immutable. Revision 0004 must reject any
  change to `credential_id`, `operator_id`, `credential_digest`, or the credential creation
  timestamp after insertion. The revocation timestamp may be set once to a terminal value and
  must never be cleared or changed. The proposed credential table contains creation/revocation
  timestamps; if the final implementation names the creation timestamp differently, it remains
  immutable while retaining the approved field semantics. No identity creation timestamp is added
  here: identity creation time remains available only from the existing immutable lifecycle event,
  and no new identity timestamp is part of this architecture without separate approval.
* `BEFORE DELETE` protection is required for every identity and credential row, not only terminal
  rows. Operator identity rows and credential rows, including revoked credentials, are retained
  permanently. Direct deletion of an active, disabled, or revoked identity/credential is forbidden.
  Deletion followed by reinsertion must not bypass lifecycle rules, restore a deleted identity,
  reactivate a credential, or recreate a retained opaque ID or credential digest. The global
  credential-digest unique constraint also remains in force across all lifetime states.
* Immutable lifecycle history is never deleted or rewritten. The MVP has no DELETE or reinsertion
  recovery mechanism for identity or credential lifecycle records.
* Immutable lifecycle event rows. Each lifecycle event is append-only; update and delete triggers
  must reject rewrites, including timestamps, subject identity, credential ownership, actor, and
  action. Current status may change only while appending the matching lifecycle event under the
  same `BEGIN IMMEDIATE` transaction.
* No automatic replacement identity creation. Revocation leaves the operator unavailable until
  approved lifecycle recovery policy or future separate authorization applies.

Application checks are required for business confirmation and audit attribution, but they do not
replace these SQLite constraints and triggers. Direct SQL must not bypass a lifecycle rule.

The credential-digest form remains immutable: `credential_digest` has one global `UNIQUE`
constraint or unique index, covering active and revoked credentials and every operator identity.
Revoking or disabling an identity never frees a digest for reuse. Raw credentials are never stored
in an identity, credential, lifecycle, acceptance, or log row.

## 7. Idempotency model

Reuse `idempotency_key_problem` and the established key format: 32 cryptographically random bytes,
encoded as 43-character unpadded base64url. The existing heuristic checks reject obviously
predictable values but do not prove randomness. Generate a fresh key for each logical decision.

Compute the existing SHA-256 `key_hash`; persist only that digest. Uniqueness remains **global**
because `verification_operator_requests.key_hash` is already the primary key in frozen migration
0003. The audit row binds it to the operator. Reuse by another operator or for any different
operator, intent, decision, expected version, or output is a conflict, not a replay. A global key
collision between independent operators is extraordinarily unlikely with the required entropy and
fails closed.

After authenticating and authorizing the operator, look up the key hash **before checking current
intent state/version**. This ordering is required because a successful first request has already
changed the state; a lost-response retry must still find its original outcome.

* Same key hash + same authenticated operator + same canonical acceptance request: return the
  persisted outcome and version without new writes.
* Same key hash + any different operator or request parameter: return a generic idempotency conflict
  (409); do not reveal the original request's details.
* A key hash already used by a pre-E2.3.3 identity-less decline or another historical request
  cannot be adopted for acceptance. Return the same generic conflict; do not infer or backfill an
  operator identity for the historical row.
* Authentication and authorization happen before the lookup. An invalid or revoked credential
  never receives a prior result, even if its key matches a committed acceptance. A replacement
  active credential for the same still-authorized `operator_id` may replay the same request; the
  audit row continues to identify the credential used for the original acceptance.
* Two concurrent identical requests: `BEGIN IMMEDIATE` serializes writers; the second observes and
  replays the committed first request.
* Retry after process restart: the persisted request/audit rows produce the same replay.
* Retry after uncertain commit: retry only with the same key. If the commit succeeded, replay; if it
  did not, revalidate and attempt once. Do not claim exactly-once network delivery; the guarantee is
  one committed logical result per globally unique request key within the supported SQLite
  transaction and filesystem model.

Rejected preconditions do not consume the key or create an acceptance record, matching existing
service behavior that performs output/state refusals before writes. They receive safe structured
logs, not a success-shaped idempotency record.

**Lost response followed by credential revocation:** the acceptance remains committed, but retrying
with the now-revoked credential returns the generic authentication failure and reveals no prior
result. This deliberately favors revocation security over retry convenience. Recovery requires a
valid replacement credential for the same still-authorized active operator identity (then retry
with the original key). Identity revocation or replacement of a terminally revoked identity is
outside this recovery path and would require separate future approval. No public unauthenticated
result lookup is permitted.

## 8. Transaction and concurrency design

The complete acceptance and authorization check must use one `SqlVerificationStore` unit of work.
Do not open a second connection or commit an intermediate request/audit row.

Parse request shape and validate key syntax without logging input values; calculate the idempotency
and credential digests in memory. Then follow this sequence on one connection and one transaction:

1. Start SQLite `BEGIN IMMEDIATE`, with foreign keys enabled and the configured busy timeout. No
   acceptance read or write occurs before acquiring this write transaction.
2. Authenticate the credential and authorize the associated identity inside the transaction.
   Invalid, revoked, or disabled credentials cannot obtain a replay result.
3. Check idempotency using the authenticated operator and canonical request. Return the original
   committed result for an identical request; reject a reused key with different parameters. Do
   not re-check mutable intent state before this replay lookup.
4. For a new key, validate that the intent is in `review` at the expected version and that the
   submitted full output tuple exactly matches the current eligible verifier-observed candidate.
   Read the candidate's source only from persisted state: `source_attempt_id` must equal the
   record's current `last_result_attempt_id`, and that finished attempt must belong to this intent
   and contain the exact same full output tuple as both `seen_*` and the submitted output. Reject
   absent, stale, ambiguous, dangling, cross-intent, or mismatched provenance. These are
   application checks inside the transaction; the proposed 0004 audit-insert trigger must enforce
   the same conditions.
5. Validate ownership separately using the pointer-qualified rules in Sections 4 and 9: a new
   claim requires an unset pointer and no existing output/intent claim; reuse requires an already
   non-null exact pointer and a permanent claim for the same intent with the exact complete tuple.
   Any other existing claim/pointer combination, or a claim held by another intent, is a refusal.
6. If a precondition fails, write nothing and leave the key unused. Otherwise perform this ordered
   SQL write sequence:
   1. Insert `verification_operator_acceptances` first. The existing immediate
      `intent_id -> donation_verifications.intent_id` FK and checks require an existing intent and
      well-formed output. `tg_voa_insert` requires the intent to be in `review` with the exact
      `seen_*` tuple and no different claimed pointer; it also rejects an already-existing request.
      The `key_hash -> verification_operator_requests.key_hash` FK is deferred because the request
      is inserted later.
   2. Insert the operator acceptance audit row. Revision 0004 gives `key_hash` two separate FKs:
      the FK to the already-inserted acceptance is immediate; the FK to the not-yet-inserted
      request is deferred. Its operator, credential, and source-attempt FKs are immediate and those
      rows must already exist. A new statement-time trigger validates active authorization and
      requires `source_attempt_id = donation_verifications.last_result_attempt_id`; it also
      requires the finished attempt's intent and exact output tuple to match the record's `seen_*`
      and the inserted acceptance. The application performs the same checks.
   3. Insert `verification_operator_requests`. Its intent FK and key/check constraints are
      immediate. `tg_vor_insert` requires the record still be in `review` at `expected_version`,
      `result_version = version + 1`, and, for acceptance, a matching acceptance row and exact
      `seen_*` tuple. **It does not require an output claim.** A new revision-0004 statement-time
      trigger must additionally require and match the preceding audit row for `accept=1`; it must
      not change the existing decline path. The two deferred key-hash FKs are now referentially
      satisfiable.
   4. If and only if the record pointer is unset and no permanent claim exists for the accepted
      output or intent, insert `verification_output_claims` with `claimed_by='operator'` and this
      request key. Its intent and operator-request FKs are immediate; the nullable attempt FK is
      immediate when present. `tg_voc_provenance` requires the already-inserted accepted request
      and acceptance and matching output. The composite `fk_voc_pointer` to the record's claimed
      pointer is deferred because the record pointer is set in the next step. If a claim already
      exists, do not insert a duplicate; proceed only under the existing-claim reuse rule: before
      the record update, its non-null pointer and permanent same-intent claim must both match the
      exact complete tuple. An existing claim with an unset pointer fails closed.
   5. Update the verification record to `confirmed`, increment the version once, and set
      `operator_reviewed`. For a new claim, set the pointer to the newly inserted exact claim. For
      permitted reuse, retain the already-set exact pointer and original claim provenance. Never
      attach or repair a pointer, replace a claim, or transfer ownership. `tg_dv_claim_update`
      requires the claim row; on first pointer assignment its operator branch requires
      `claimed_by='operator'` and `operator_request` equal to this request key. It also requires
      the accepted request/acceptance and exact tuple. `tg_dv_identity_update` checks identity
      storage classes. The new-claim update satisfies the deferred claim-pointer FK.
   6. Insert the `verification_events` transition row with `operator_request_hash` set to the
      accepted request key. Migration 0003 defines no trigger on this table. Its existing intent
      FK and actor/action checks are immediate; revision 0004's request FK is also immediate
      because the request already exists. A proposed 0004 statement-time trigger requires the
      exact `operator` / `verification.review_resolved` / `review -> confirmed` event,
      `event.intent_id = request.intent_id`, and `request.result_version = donation_verifications.version`
      at this acceptance transaction (with `request.result_version = request.expected_version + 1`).
      The `verification_events` schema has no event-version column; the version check is through
      the request and current record. The trigger also matches the acceptance tuple, record
      pointer, output claim, and request's operator/credential attribution row. The event FK alone
      establishes only request key existence. The new link is unique for non-NULL values.
7. Before commit, run explicit application-level SELECT validations in this same transaction:
   verify the request, actor/audit, acceptance, record, claim ownership, source attempt and its
   current pointer, and transition event all match the intended operator, credential, intent,
   output, and versions. Compare `request.result_version` to the current record version and require
   the event's intent to equal the request's intent; do not query or imply an event version field.
   Require the exact event actor/action/from/to values. These checks are application queries
   before commit, not commit-time triggers. Any mismatch rolls back the transaction.
8. Commit. SQLite checks any declared deferred foreign keys at this point. If a deferred foreign
   key fails, `COMMIT` fails while the transaction remains open; explicitly roll back all staged
   writes and return no success.
9. Return success only after `COMMIT` reports success. For another commit error, attempt rollback
   if the connection reports an active transaction. If the commit outcome is uncertain, do not
   claim either success or definite rollback: discard the connection and reconcile only with an
   authenticated retry using the same idempotency key.

The dependency matrix below is based on the actual DDL and trigger bodies in migrations 0002 and
0003. “No 0003 trigger” is intentional; revision 0004 additions are identified separately.

| Write | Existing constraints/triggers that execute | Rows required before statement | FK timing and ordering result |
|---|---|---|---|
| 1. Acceptance insert | 0003 PK/checks; immediate intent FK; `tg_voa_insert` | Intent in review with exact `seen_*` tuple; no request with this key | Acceptance-to-request FK is deferred. Valid first. |
| 2. Attribution audit insert | Proposed 0004 FKs and statement-time authorization/source-attempt trigger; no audit trigger exists in 0003 | Acceptance, active identity/credential, and the attempt named by the record's `last_result_attempt_id`; the attempt must be finished and match the exact intent/output | FK to acceptance immediate; FK to request deferred; remaining references immediate. The trigger checks source-pointer and tuple equality before the request exists. Valid before request. |
| 3. Request insert | 0002 PK/checks and immediate intent FK; 0003 `tg_vor_insert`; proposed 0004 audit-required trigger | Review record at expected version; matching acceptance and attribution row | Existing request trigger does not require a claim. Acceptance/audit deferred request FKs are satisfied by this insert. |
| 4. Claim insert (if needed) | 0003 PK/unique/checks; immediate intent/request/attempt FKs; deferred `fk_voc_pointer`; `tg_voc_provenance` | Matching accepted request and acceptance; pointer unset; no existing claim for the output or intent | Insert only a new claim. If a claim exists, skip insertion only when the already-set record pointer and permanent same-intent claim both match the exact tuple; otherwise fail closed. Pointer FK becomes valid after step 5. |
| 5. Record update | 0003 `tg_dv_claim_update` and `tg_dv_identity_update`; unique parent key used by `fk_voc_pointer` | Matching request and acceptance; for a first pointer assignment, the newly inserted exact claim with `claimed_by='operator'` and this `operator_request`; for reuse, an already-set exact pointer and matching permanent claim | New claim path sets the pointer needed by deferred `fk_voc_pointer`; reuse leaves the pointer/provenance unchanged. Unset-pointer reuse is invalid. |
| 6. Transition-event insert | 0002 intent FK and actor/action value checks; no 0003 event trigger; proposed 0004 request FK/index and exact event-link trigger | Confirmed record, accepted request, acceptance, matching claim, and attribution row for the same intent | Request FK is immediate and already satisfied. Proposed 0004 trigger enforces exact event fields, `event.intent_id = request.intent_id`, and `request.result_version = record.version`; there is no event-version column. Application repeats the checks before commit. |

The order is valid against migration 0003 only for a new claim or permitted pointer-qualified
reuse: `tg_vor_insert` needs acceptance but not claim; `tg_voc_provenance` needs both request and
acceptance; and `tg_dv_claim_update` needs a new request-bound operator claim when first setting a
pointer. A pre-existing claim with an unset pointer is not reusable and cannot be repaired by this
sequence. A request inserted before its acceptance, a claim inserted before its request, or a
record update before its needed claim would fail those triggers. The new revision-0004
audit-required request trigger and event link must preserve this order.

### What SQLite enforces and what the application enforces

* **SQLite constraints:** primary/unique keys, check/not-null constraints, and foreign keys are
  enforced by SQLite. Primary/unique/check/not-null constraints and default immediate foreign keys
  are checked by the relevant SQL statement. A declared `DEFERRABLE INITIALLY DEFERRED` foreign
  key is checked by SQLite at `COMMIT`; SQLite does not provide deferred constraint triggers.
* **SQLite triggers:** execute when their associated DML statement executes. They can enforce
  immutable rows and validate relationships visible at that statement. Ordinary triggers do not
  automatically run at commit and provide no commit-time trigger semantics. Triggers must be
  designed for the ordered writes above; they must not assume rows written later in the transaction
  already exist.
* **Application validation:** authentication, authorization, idempotency semantics, intent/version
  checks, exact output/provenance checks, claim-holder reads, and the explicit cross-row validation
  are application logic. They run after `BEGIN IMMEDIATE` and before `COMMIT` on the same
  connection; they are not deferred constraints or commit-time validation.
* **Failure handling:** SQLite `RAISE(ABORT)` aborts the failing statement, not necessarily every
  earlier statement in the transaction. A validation, statement, trigger, constraint, or flush
  failure before successful commit requires rollback of the **whole** transaction so no staged
  writes remain. A deferred foreign-key failure at `COMMIT` also requires rollback of the still-open
  transaction. On other commit errors, roll back if it remains active; when the outcome is
  uncertain, do not assert that all writes rolled back or committed. Request, claim, state
  transition, and acceptance attribution become visible together only if the transaction committed
  successfully.

No correctness argument may depend on a trigger running at commit. The implementation must
preserve the existing SQL store's fixed error classification and add no raw SQL/driver exception
path.

### Concurrency cases

* **Two operators, same output, different intents:** one transaction obtains the write lock and
  claims/uses the output. The other observes the committed owner and returns
  `output_already_claimed`; no second confirmation is written.
* **One operator, two different outputs for one intent:** version compare-and-set, the existing
  `UNIQUE(intent_id)` claim, and the intent's current exact candidate permit at most one transition.
  A stale second request is rejected; no claim is transferred.
* **Same key concurrently:** serialization plus the persisted global key hash gives one acceptance
  and a replay, not two events.
* **Process termination before commit:** after SQLite connection/process recovery, expect the
  uncommitted transaction to be rolled back with no partial acceptance, claim, state change, or
  audit row, subject to the supported local SQLite/filesystem guarantees.
* **Termination after commit but before response:** the client's same-key retry returns the
  persisted result.
* **Constraint refusal:** roll back the entire transaction; do not retry automatically. Classify a
  known claim conflict separately from unexpected state/constraint defects.
* **Busy/locked database:** return a retryable 503 with no partial state. The client retries using
  the same key.

`BEGIN IMMEDIATE` serializes writers to one supported local SQLite file; it does not establish
multi-host, network-filesystem, power-loss, or malicious-host guarantees. A busy timeout is a wait
bound, not a durability guarantee. Do not promise stronger semantics than SQLite, its configured
journal/sync mode, the filesystem, and the host provide. This is not exactly-once network delivery.

## 9. Exact output validation

The accepted identity is the full tuple `(txid, output_pool, output_index)` plus its intent
association and verifier provenance. Apply the current stored rules: lowercase 64-character
hexadecimal txid, the supported pool value (`4` in the current schema), and an integer output index
within the current migration's allowed range.

Acceptance requires all of the following:

* The intent is in `review` at the caller's exact expected version.
* There is one non-ambiguous candidate accepted by `acceptable_identity`.
* The submitted tuple exactly equals the record's persisted `seen_*` tuple.
* `source_attempt_id` is derived from and exactly equals the record's persisted
  `last_result_attempt_id` at acceptance time. The pointed-to attempt must exist, be finished, have
  outcome `applied` or `no_change` and candidate status `pending`, `confirmed`, or `rejected`, and
  belong to the same intent. Its exact full output tuple must equal both `seen_*` and the accepted
  tuple. Missing, stale, dangling, cross-intent, ambiguous, or mismatched provenance fails closed.
* E2.3.3 imposes no arbitrary maximum age on verifier results. “Stale” means the source attempt is
  no longer the current persisted `last_result_attempt_id`, or the required current state, version,
  or provenance checks no longer match; elapsed time alone does not make a result stale. When
  re-verification is required, obtain a new verifier result and make it the current persisted
  result before acceptance.
* The application validates that rule inside the transaction, and a proposed 0004
  audit-insert trigger enforces it at statement time. Do not rely on the current
  `last_result_attempt_id` column as a foreign key or claim that 0003 enforces this relationship.
* **New claim:** the record pointer is unset and no permanent claim exists for the output or
  intent; the transaction inserts the exact request-bound operator claim before updating the
  pointer.
* **Existing-claim reuse:** before the record update, the record already has a non-null pointer and
  the permanent claim belongs to the same intent and matches the exact complete tuple. Do not
  insert a duplicate or change the claim's original provenance.
* An existing claim with an unset pointer, a pointer without its exact claim, a tuple mismatch,
  another intent's claim, or multiple/unsupported claim state fails closed. No pointer repair,
  claim transfer, deletion, or replacement is permitted.

A txid identifies a transaction, not a payment output, intent, recipient, amount, or payment
validity. Never accept txid-only input, pick an output by array order, infer an output index, accept
an arbitrary output absent from the verifier-seen record, or treat operator input as proof of
payment. The operator decision is an attestation about one verifier-observed candidate; it is not
independent cryptographic verification.

Legacy txid-only records and ambiguous/multiple-output review reasons fail closed. No migration
should invent output indexes or backfill claims from txids.

## 10. Audit model

The permanent successful-decision evidence is the linked set of:

1. `verification_operator_requests`: key hash, intent, expected/result version, decision and
   persisted result.
2. `verification_operator_acceptances`: exact accepted output.
3. `verification_operator_acceptance_audit`: opaque operator ID, credential ID, and source attempt
   ID, each as a foreign-key reference; `key_hash` has separate foreign keys to the request and
   acceptance. The proposed 0004 audit-insert trigger requires its source attempt to equal the
   record's current `last_result_attempt_id`, to belong to the same intent, and to match the
   exact `seen_*` and accepted output tuple.
4. `verification_output_claims`: permanent ownership of the exact output, created only when the
   record pointer is unset and no claim exists, or verified for reuse only when the record already
   points to the exact permanent claim held by this same intent.
5. `verification_events`: exactly the `operator`, `verification.review_resolved`,
   `review -> confirmed` transition, linked to the accepted request.

All new writes and the ownership check are in the acceptance transaction. The audit row is unique
to the idempotency request and immutable; an idempotent replay does not add another row. Persist
only the following attribution data:

* `key_hash` has separate foreign-key references to the existing request and acceptance and
  uniquely identifies this decision without storing the raw idempotency key. The digest is still
  linkable metadata and must not appear in logs or responses.
* `operator_id` and `credential_id` are foreign keys to opaque local records. They identify the
  authorized principal and the specific credential used, which is needed to interpret later
  credential rotation/revocation. Do not store names, email addresses, or free-text operator
  descriptions.
* `source_attempt_id` is a foreign key to the persisted verifier attempt that is the record's
  `last_result_attempt_id` at acceptance time. The proposed statement-time trigger and application
  check require same-intent, finished candidate provenance and exact equality among the attempt
  output, record `seen_*`, and accepted tuple. The FK alone proves only that the attempt row exists.

Do not duplicate `intent_id`, expected/result versions, output tuple, or timestamp in the new
acceptance-audit row: join to the existing request, acceptance, claim, attempt, and transition-event
rows for those fields. Existing records already retain output identity for distinct purposes:
the verification record holds observed/current state, the acceptance row records what was
accepted, and the claim row is the sole ownership authority. Migration 0003 enforces its stated
record/acceptance/claim relationships, but does not bind an operator source attempt or an event to
the attributed operator. Proposed 0004 statement-time triggers and application checks must enforce
the additional source-attempt and event-attribution equalities above. The raw idempotency key and
raw bearer credential must never appear in a row, log, event, or response.

The persisted fields have distinct purposes; prefer references over copying data:

| Record and fields | Why retained | Minimization rule |
|---|---|---|
| Operator identity: opaque `operator_id`, current status, acceptance capability | Resolve authentication to a stable principal and make the current authorization decision | No name, email, donor identity, or free-text profile. Creation time comes from the lifecycle event. |
| Credential: opaque `credential_id`, `operator_id` foreign key, credential digest, creation/revocation times | Locate the credential during authentication and determine its lifecycle | Store only the domain-separated hash of the random credential; identity is a foreign-key reference; never store the bearer value. |
| Identity event: subject/related identity or credential foreign keys, actor, fixed action, timestamp | Preserve which lifecycle action occurred and in what order | Use opaque references and enumerated actions; no free-text reason or personal identity. |
| Operator request: `key_hash`, `intent_id` foreign key, decision, expected/result version, result state/outcome, fixed reason code, timestamp | Enforce key uniqueness and reproduce the committed idempotent result | The hash replaces the raw key. `reason` is a bounded code, never caller text. Do not copy these values into the new audit row. |
| Operator acceptance: request `key_hash` and `intent_id` foreign keys, exact output tuple | Record exactly what was accepted and bind it to the request | Do not copy this tuple into the attribution row. Its presence alongside the claim tuple is intentional: acceptance evidence and exclusive ownership are separate invariants. |
| Output claim: exact tuple primary key, `intent_id` FK, `claimed_by` code, source `attempt_id` or `operator_request` FK, `claimed_at` | Enforce permanent global ownership and verifier/operator provenance and record claim time | FKs carry source attribution; no free-text source. This is the sole ownership authority. Reuse requires an already-set exact record pointer and the same-intent exact claim; an unset pointer with a pre-existing claim fails closed. Duplicate tuple storage in verification state and acceptance is limited to distinct state/evidence roles and checked for equality. |
| Acceptance attribution: request `key_hash`, `operator_id`, `credential_id`, source `attempt_id` foreign keys | Attribute the committed decision to its principal, credential, and verifier-observed candidate | The proposed 0004 trigger requires the source attempt to equal `last_result_attempt_id` and match the intent and exact candidate tuple; the FK alone proves only row existence. Do not duplicate intent, versions, tuple, or timestamp. |
| Verification transition event: generated `id`, `intent_id` FK, action, from/to state, actor/fixed reason, timestamp; revision 0004 adds nullable `operator_request_hash` FK | Preserve ordered state-machine history and link an acceptance transition to its exact request and attribution | Proposed 0004 trigger enforces exact actor/action/from/to, `event.intent_id = request.intent_id`, and `request.result_version = donation_verifications.version` at acceptance time; the event has no version column. It also enforces acceptance/claim output and request-to-operator/credential attribution. The FK alone proves only request-key existence. Existing events and declines keep NULL; do not copy donor/transaction details or request fields into the event. |

Revision 0004 must add update/delete refusal triggers for acceptance-attribution rows, accepted
transition events, and any source attempt referenced by an acceptance audit. Migration 0002/0003
does not currently define an operator event-link trigger or event immutability trigger. Even with
the proposed triggers, this is SQLite-trigger-enforced append-only history, not independently
tamper-evident evidence. A person able to alter the SQLite file, schema, triggers, or host can
alter or remove it. Do not describe it as an external notarization or cryptographic audit chain.
Do not rely on the current public `audit_events` hash chain; it has a known concurrency issue
assigned to E2.4.

Only committed acceptances are permanent acceptance events. Failed authentication and business
denials produce bounded, redacted security/operational log entries with fixed classifications and
no credentials, raw keys or hashes, SQL, paths, donor identity, or sensitive transaction details.
E2.3.3 creates no permanent per-attempt denial records.

## 11. Approved error semantics

The HTTP status classification below is approved for the E2.3.3 operator-acceptance endpoint.
Route path, request/response shape, field names, and final public code names remain provisional
pending compatibility review. The new endpoint must use an explicit endpoint-specific mapping:
do not silently change donor-recheck behavior, including its existing mapping of the generic
`verification_state_conflict` code. Return stable sanitized codes and generic messages. Never
include SQL, SQLite/driver text, parameters, credential/key values or hashes, filesystem paths, or
traceback details.

| Condition | Approved HTTP | Classification and public behavior |
|---|---:|---|
| Malformed request or invalid request format, including malformed idempotency-key format | 400 | Request-format failure; fixed code/message, never echo supplied values. A malformed bearer credential is instead an authentication failure. |
| Missing, invalid, unknown, disabled, or revoked credential; disabled or revoked identity; identity without acceptance capability | 401 | Authentication failure; generic response that does not reveal operator existence or prior idempotent results. |
| Intent not found | 404 | Fixed not-found code and generic message. |
| Expected, client-resolvable eligibility/version/state conflict (including not in review, stale expected version, changed/missing eligible candidate, reused key with different request, or output owned by another intent) | 409 | Client can refresh state or correct the request; do not reveal prior request details or other private record data. |
| Unexpected persistence conflict, integrity violation, trigger failure, or violated internal state invariant | 500 | Internal failure; fail closed with generic response. Never map to 409 merely because the existing donor-recheck router maps `verification_state_conflict` to 409. |
| Temporary SQLite unavailability, busy/locked timeout | 503 | Retryable availability failure; use the same idempotency key for retries. |
| Acceptance service not configured / feature unavailable | 503 | Fixed unavailable response; no fallback to memory or another persistence authority. |
| Successful acceptance or permitted authenticated idempotent replay | 200 | Stable success response; exact response fields remain subject to route/payload compatibility review. |

Implementation must preserve distinct typed categories for expected eligibility/version conflicts,
unexpected persistence/integrity/state-invariant failures, temporary database availability/busy
conditions, and authentication failures. Map only known, explicitly classified conditions to
public statuses. Unknown database or internal errors fail closed as 500. Authentication and
authorization occur before replay lookup; invalid, disabled, or revoked credentials receive the
same generic 401 even if a prior request may have committed. Public responses and bounded,
redacted logs must not expose operator existence, raw credentials or keys, SQL, driver/trigger
details, or internal exception details. Do not expose the accepted output tuple unless the final
approved success response explicitly requires it.

## 12. Migration strategy

* Add a new revision after 0003; do not alter 0003 or start a migration on application startup.
* Use the existing explicit database-admin upgrade workflow and backup/preflight discipline.
* Create the new operator tables, add the nullable `operator_request_hash` link to
  `verification_events`, and create supporting indexes/triggers. Keep foreign-key enforcement,
  type/range constraints, immutable-history rules, and model/migration DDL parity tests.
* Migration preflight must refuse if it finds an existing acceptance row, an
  `operator_reviewed` confirmation, or a `verification_output_claims` row with
  `claimed_by='operator'` without the identity/audit provenance this revision requires. Existing
  verifier claims are expected and must not be rejected by this preflight. Never infer an operator
  or reconstruct an acceptance from existing rows.
* Preflight must also refuse any pre-existing `verification_events` row with
  `actor='operator'`, `action='verification.review_resolved'`, `from_state='review'`, and
  `to_state='confirmed'`. 0004 cannot safely manufacture a request/operator/credential link for
  that history. Other existing events and decline transitions remain unlinked with NULL.
* Preserve existing request/decline history without backfilling unknown actors. New acceptance
  requests must have an active authorized identity and a linked audit row, enforced by the write
  path, SQLite constraints, and statement-time triggers. Cross-row invariants not expressible in
  those mechanisms are checked by application queries inside the same transaction.
* Add a statement-time audit-insert trigger enforcing the exact source-attempt rule in Section 3,
  plus attempt update/delete refusal when an acceptance-audit row references the attempt. Add a
  statement-time event-insert trigger enforcing the exact event predicates and attribution chain in
  Section 3, plus update/delete refusal for acceptance-linked events. These are new 0004 proposals;
  migration 0003 does not already enforce them.
* Add lifecycle constraints and triggers in 0004: valid identity states, valid active/revoked
  credential representation, a global unique credential-digest index, allowed identity-transition
  update triggers, credential revocation reversal prevention, immutable credential identity
  ownership, immutable lifecycle event rows, and update/delete protection for protected terminal
  lifecycle records. Identity and credential revocation timestamps/evidence must not be cleared or
  rewritten. A credential digest remains permanently unique even after credential revocation.
* No automatic identities, credentials, or acceptance rows are seeded. A separately approved,
  explicit provisioning procedure is required before any operator can authenticate.
* The preflight must be read-only and rerun inside the migration transaction where applicable.
  Upgrade failure leaves the prior schema/data untouched.
* Update the explicit verification-attempt retention selection so it excludes every attempt
  referenced by `verification_operator_acceptance_audit.source_attempt_id`; do not rely on a
  foreign-key error to stop pruning. The current retention implementation's behavior and source
  references are recorded in Section 3.

## 13. Rollback considerations

Do not delete acceptances, claims, identities, or audit history to make downgrade succeed. A
downgrade must run fail-closed preflight checks in the same SQLite `BEGIN IMMEDIATE` migration
transaction and before **any** destructive DDL. It must refuse if any of the following queries
returns a row:

```sql
SELECT 1 FROM verification_events
WHERE operator_request_hash IS NOT NULL LIMIT 1;

SELECT 1 FROM verification_operator_acceptances LIMIT 1;

SELECT 1 FROM verification_operator_requests
WHERE accept = 1 LIMIT 1;

SELECT 1 FROM verification_output_claims
WHERE claimed_by = 'operator' LIMIT 1;
```

It must also refuse if any of the revision-0004-owned
`verification_operator_identities`, `verification_operator_credentials`,
`verification_operator_identity_events`, or `verification_operator_acceptance_audit` tables
contains a row. Check all conditions before dropping/rebuilding a table or column. A missing
expected table/column, failed query, or inability to guarantee that the checks and DDL share the
same transaction is a refusal, not permission to proceed. Do not delete, detach, or rewrite records
to make downgrade succeed. Once any operator identity, credential, acceptance, linked event,
operator claim, or lifecycle/audit row exists, refuse downgrade and direct the operator to restore a
verified pre-upgrade backup if rollback is truly required.

Even a successful schema downgrade cannot reverse a confirmed intent or remove its permanent
output claim. Therefore a post-acceptance rollback is an operational recovery, not an ordinary
migration downgrade. No force flag or automatic compensating transition is proposed.

## 14. Test strategy

Use only synthetic SQLite databases created by existing temporary-database fixtures and the
database-protection guard. Tests must never target `backend/.data`.

* **Identity/authentication:** a credential maps to its stored opaque operator; client-supplied
  identity is ignored; unknown credentials and invalid prefix, encoding, padding, canonical form,
  or decoded length fail closed; digest construction uses the exact specified bytes. Missing,
  invalid, disabled, and revoked credentials/identities, and identities without acceptance
  capability, receive the generic 401. Verify rotation/revocation semantics.
* **Bootstrap/lifecycle:** only an explicitly confirmed local CLI can provision the first operator;
  concurrent bootstrap attempts produce one identity; re-execution refuses without changing
  identity or credentials; client-supplied IDs and unauthenticated API provisioning are rejected.
  The raw generated credential is absent from database rows, backups, logs, and captured errors.
  Rotation/revocation preserves identity history and appends lifecycle events. Revoked identities
  cannot authenticate or replay; creating a replacement identity after terminal revocation is
  outside E2.3.3 and requires separate explicit approval.
* **Lifecycle SQL and digest constraints:** direct-SQL updates cannot reactivate or rename a
  revoked identity, reverse revocation timestamps, reactivate a revoked credential, clear or
  rewrite revocation evidence, change identity/credential ownership, or delete identity/credential
  rows or immutable lifecycle events. Duplicate credential digests, including duplicates involving
  revoked credentials or multiple identities, must be rejected; ambiguous digest lookup must fail
  closed. Test exact-one-row authentication for missing, disabled, revoked, and valid rows.
* **Lifecycle deletion and field immutability:** future direct-SQL tests must reject deletion of
  active, disabled, and revoked identity rows; deletion of active and revoked credential rows;
  reinsertion after an attempted deletion; recreation of an existing credential digest; same-state
  changes to protected lifecycle fields; changes to `credential_id`, credential ownership,
  credential digest, creation timestamp, or revocation timestamp; clearing or rewriting creation
  or revocation timestamps; and independent elevation or reset of acceptance capability.
* **Input/provenance:** exact txid/pool/index and intent match the latest persisted eligible
  candidate; `source_attempt_id` equals the record's `last_result_attempt_id`, and that finished
  same-intent attempt's exact tuple equals the record `seen_*` and accepted tuple. Refuse missing,
  stale/dangling, cross-intent, ambiguous, or mismatched pointer/result provenance, as well as
  txid-only, wrong index/pool, stale candidate, missing candidate, ambiguous review, wrong intent,
  and forged provenance.
* **Idempotency:** same key/same operator/same request replays after restart; changed intent,
  version, output, or operator conflicts; malformed/low-entropy keys fail; database and logs
  contain only the digest, never the raw key. Invalid/revoked credentials cannot replay; a valid
  replacement credential for the same active operator can.
* **Atomicity:** inject failures before and after each insert/update, during flush, and at commit.
  Assert either all acceptance/request/claim/state/audit rows commit or none do.
* **Concurrency:** separate store instances and OS processes race on the same output, same key,
  and different outputs for one intent. Assert one transition/claim, deterministic replay or typed
  refusal, and no partial rows.
* **Crash/retry:** terminate a writer before commit and after commit-before-response; retry with the
  same key and verify rollback or stored replay as appropriate.
* **Claim integrity:** direct synthetic SQL and service tests cover output uniqueness,
  intent-claim uniqueness, verifier/operator claim provenance, pointer/FK timing, claim and pointer
  immutability, exact same-intent reuse on reconfirmation only when the record already has a
  non-null pointer matching the permanent claim's intent and complete tuple, and refusal of output
  owned by another intent. A new claim requires an unset pointer and no existing output/intent
  claim. An existing claim with an unset pointer, or any inconsistent/unsupported state, fails
  closed and is never repaired.
* **Database backstops:** direct synthetic SQL attempts at identity-less acceptance, mismatched
  operator/credential/request links, source-attempt pointer/intent/output/result mismatches, wrong
  or missing event actor/action/from/to/request-hash/intent/version, acceptance/claim output
  mismatch, unsupported claim reuse, state skips, and acceptance-attribution/linked-event/
  referenced-source-attempt update/delete must be rejected by proposed statement-time triggers or
  constraints where expressible. Separately verify application pre-commit checks and whole-
  transaction rollback; do not test for a deferred-trigger feature.
* **Retention:** an attempt referenced by acceptance attribution is never selected for pruning,
  including after it ceases to be the record's `last_result_attempt_id`; verify the selection and
  deletion path on synthetic databases.
* **Migration:** upgrade/preflight, no automatic startup migration, malformed/unsupported data
  refusal, refusal of pre-existing unlinked acceptance-shaped events, schema parity, downgrade
  refusal for each explicit event/request/acceptance/claim/revision-0004-table condition, and
  empty-schema downgrade.
* **Privacy/errors:** assert malformed request format is 400; authentication failures are generic
  401; missing intent is 404; only expected client-resolvable eligibility/version/state conflicts
  are 409; unexpected persistence/integrity/state failures are 500; temporary SQLite failures are
  503; and success/permitted authenticated replay is 200. Use an endpoint-specific mapping and
  preserve donor-recheck behavior. Capture logs, responses, exception chains, and CLI failure
  output; assert no raw credential, idempotency key, digest, SQL, parameter, malformed-input
  output tuple, trigger/driver detail, or filesystem path leaks. Verify raw credentials and raw
  idempotency keys are absent from backups, and treat the complete backup as sensitive application
  data rather than only credential/key metadata.
* **Regression:** unskip and pass the existing SQL acceptance cases only after their behavior is
  updated to require identity and persistent atomic claims. Preserve decline behavior unchanged;
  do not implement dual-control tests in the MVP. Preserve in-memory tests as explicitly test-only.

No test should use a real wallet, issuer key, transaction, network, or protected database file.

## 15. Failure-mode analysis

| Failure point | Required result |
|---|---|
| Invalid/missing/disabled/revoked credential or identity | 401; refuse before domain writes, with generic response and redacted log. |
| Malformed request format, including malformed idempotency-key format | 400; refuse before domain writes and do not echo supplied values. |
| Identity revoked/disabled before transaction authorization | 401; no request, claim, event, or state mutation. |
| Intent missing | 404; refuse without consuming the key or changing state. |
| Stale version, not in review, or candidate no longer exact | 409 when it is an expected client-resolvable eligibility/state conflict; refuse without consuming the key or changing state. |
| Expected client-resolvable eligibility/version/state conflict, different-request key reuse, or another intent owns the output | 409; do not consume the key for rejected preconditions or expose prior request details. |
| Same output already belongs to this intent | Reuse only if the record already has a non-null pointer and the permanent same-intent claim matches the exact complete tuple; otherwise fail closed. |
| Unexpected persistence conflict, integrity/trigger failure, or violated internal invariant | 500; roll back the whole transaction and expose only a generic sanitized error. |
| SQLite lock timeout or temporary unavailability | No partial state; 503; retry with the same key. |
| Acceptance service is not configured | 503; no fallback to memory or another authority. |
| Successful acceptance or permitted authenticated replay | 200; no duplicate writes or event on replay. |
| Process termination before successful commit | After SQLite recovery, expect the uncommitted transaction to be rolled back with no partial decision, subject to the supported local SQLite/filesystem guarantees; retry revalidates. |
| Process termination after successful commit but before response | Same-key retry returns the stored result without another event. |
| Response lost, then the original credential is revoked | The revoked credential receives generic 401 and no replay result. A new valid credential for the same active identity can retry the same key; an identity that itself is disabled/revoked cannot. |
| Commit returns an ambiguous I/O error | Do not claim commit status; report unavailable, retain same key for retry/reconciliation. |
| Migration/preflight fails | No automatic repair/backfill; preserve prior schema/data and report a safe diagnostic. |
| Database file/host is maliciously modified | Outside the protection of SQLite triggers; fail closed where detectable, do not claim independent tamper evidence. |

## 16. Security and privacy considerations

* Treat bearer credentials and idempotency keys as secrets in transit and at the HTTP boundary.
  HTTPS is required wherever traffic leaves a trusted local process. Before exposing the API beyond
  such a process, deployment must also provide rate limiting; the implementation-specific limits
  and deployment controls require compatibility review. Reverse proxies, access logs, tracing,
  crash reporting, and support bundles must redact authorization and idempotency headers.
* Use high-entropy credentials, one-time display, explicit local rotation/revocation, and generic
  authentication failures. Never accept operator identity from client-controlled fields.
* Do not log raw output identity or unnecessary operator metadata. A complete database backup
  contains the full set of sensitive application records, including intent/output identifiers,
  verification history, claims, request and audit records, credential digests, idempotency digests,
  and operator/credential IDs; it is not merely a copy of credential metadata. Raw bearer
  credentials and raw idempotency keys must never be present in the database or any backup.
  Complete backups must be encrypted, access-controlled, and restoration-tested. Retention periods
  require a separate operational policy; no automatic deletion is proposed.
* Never log credentials, secrets, private keys, viewing keys, seed phrases, receipt tokens, donor
  identity, or sensitive donation details. These controls minimize collection and exposure; they
  do not provide absolute privacy or make stored intent/output history unlinkable.
* Do not collect donor names, email addresses, receipt tokens, or wallet addresses for operator
  acceptance. The intent ID and verified output tuple are retained only because they are required
  to bind the decision and permanent claim; they may still be linkable to donation history.
* An operator acceptance is an attributed human decision, not proof that the transaction is valid
  or that a wallet/network was independently verified.
* The local SQLite database and application host remain trusted. SQLite constraints and triggers
  do not protect against a privileged database or host administrator who can alter the file,
  schema, or triggers. A local hash chain would not independently prevent a privileged rewrite.
  `local_admin` lifecycle events record that an authorized local CLI acted, not a verified OS-human
  identity; do not present them as person-level attribution.
* No real wallet data, secrets, or real transaction data are needed for implementation tests.

## 17. Operational decisions and remaining implementation details

The approved policy decisions are fixed and summarized authoritatively in Section 19. They are not
open questions for E2.3.3:

* First-operator bootstrap is an explicit, confirmed local CLI action, is single-use, cannot be
  repeated to create or rotate an identity, and is never available through a public API.
* The MVP has one authorized operator. Dual control is not implemented here; reconsider it before
  adding concurrent operators or deploying for high-value/regulated use, separation-of-duties
  requirements, disputes, or suspected credential/host compromise.
* Authenticate and authorize before replay lookup. A revoked/invalid credential receives generic
  401 even if its original acceptance committed; do not reveal its result. This deliberately favors
  revocation security over retry convenience.
* Declines remain outside E2.3.3. Preserve existing internal decline behavior without adding
  identity-bound declines or changing that transition.
* Failed authentication/business denials use bounded, redacted security logs and create no
  permanent per-attempt database rows in this phase.
* Require HTTPS wherever traffic leaves a trusted local process. Require rate limiting before
  exposing the acceptance API beyond a trusted local process.
* Backups must be encrypted, access-controlled, and restoration-tested. Retention periods belong
  to a separate operational policy.
* Production verification/acceptance wiring remains disabled until its prerequisites and activation
  are separately approved.

The HTTP status/error classification in Section 11 is approved. The route path and request/response
schemas, field names, and final public error-code names remain provisional and require
implementation-level compatibility review against the existing API and error hierarchy. CLI
command names, terminal procedures, deployment-specific rate limits, and backup retention periods
are operational/implementation details to finalize before deployment, not reasons to revisit the
approved policy above. Replacement identity creation after terminal revocation is out of scope and
requires separate explicit approval.

**Known source-report gap:** a standalone E2.3.1 implementation report was not present in the
reviewed repository inventory. The proposal records this evidence gap and reconstructs the baseline
from available architecture, migration, and E2.3.2 materials. It does not fabricate a missing
report.

## 18. Implementation phases and acceptance criteria

Implementation must not start until this proposal is approved and the provisional route and
request/response details pass implementation-level compatibility review. The status/error
classification in Section 11 is already approved. Production verification wiring must remain
disabled even after E2.3.3 implementation unless a separate activation approval and its
reader/trusted-tip/intent-creation prerequisites are met.

1. **Identity and schema:** design revision 0004 and explicit credential-provisioning/revocation
   workflow. Acceptance: frozen 0003 unchanged; no raw credential stored/logged; proposed event and
   source-attempt semantic triggers and immutability rules behave as designed; retention preserves
   audited source attempts; deferred foreign keys are tested at commit; all downgrade preflight
   refusal cases pass before DDL; migration rollback/preflight tests pass.
2. **Atomic service/store path:** bind operator identity, key hash, request, exact acceptance, claim,
   state transition, and audit record in one `BEGIN IMMEDIATE` transaction. Acceptance: all-or-none
   failure tests and the existing SQL acceptance tests pass; no memory fallback.
3. **API and error contract:** implement the API after route, request/response schema, field names,
   and public code names pass compatibility review. The HTTP status classification is approved:
   malformed format 400, authentication 401, missing intent 404, expected client-resolvable
   conflict 409, unexpected persistence/integrity/invariant failure 500, temporary database
   unavailability 503, and success/permitted authenticated replay 200. Use endpoint-specific
   mapping and preserve donor-recheck behavior. Acceptance: no client-supplied operator identity;
   replay behavior, status classification and privacy tests pass.
4. **Concurrency/recovery:** process-level races, kill-before-commit, lost-response-after-commit,
   busy timeout and same-key retries. Acceptance: one committed decision/claim per accepted output
   per idempotency key and at most one permanent claim per output/intent within the supported
   single-file SQLite model; same-key retries replay without a duplicate event. Explicit pre-commit
   validation and full rollback on statement/deferred-FK failure; no deferred-trigger assumption or
   claim of multi-host or power-loss guarantees.
5. **Independent review and operational approval:** audit migration, trigger invariants, auth,
   logs, backups, rollback, and documentation. Acceptance: no Critical/High findings; remaining
   limitations explicitly approved; rate limiting is in place before non-local exposure; backup
   encryption/access controls/restoration testing are established; production remains disabled
   unless separately authorized.

## 19. Decision register (authoritative)

This register is the authoritative summary. Section 17 explains operational application; if other
prose appears inconsistent, resolve it in favor of this register and the approved constraints.

### Approved decisions

* SQLite is the sole persistence target for this phase; no PostgreSQL, multi-host, or
  network-filesystem claims.
* The SQL output-claims table is the sole production authority; no volatile production registry.
  Claims and verification-event history are permanent; the explicit retention command may prune
  eligible unreferenced attempts, but never acceptance-audited source attempts. No automatic
  pruning or history deletion.
* Claim acquisition and confirmation are atomic. Acceptance requires one exact, eligible,
  verifier-observed output; ambiguous txid-only input fails closed.
* Claim reuse requires both an already-set non-null record pointer and a permanent claim for the
  same intent matching the exact complete `(txid, output_pool, output_index)` tuple. A new claim
  requires an unset pointer and no existing claim for the output or intent. An existing claim with
  an unset pointer, mismatched pointer/claim, claim owned by another intent, or unsupported state
  fails closed. Never insert a duplicate, repair/attach a pointer, transfer, delete, or replace a
  claim; preserve original claim provenance. Migration 0003 remains frozen.
* Migration 0003 does not enforce operator event attribution or tie an operator acceptance to a
  verifier source attempt. Proposed 0004 must enforce the exact event predicates and request/
  acceptance/claim/operator/credential link with statement-time triggers and same-transaction
  application validation. The event intent must equal the request intent, and the request result
  version must equal the current verification-record version at acceptance; `verification_events`
  has no event-version column. The audit source attempt must equal the record's
  `last_result_attempt_id` at acceptance time and match its intent and exact candidate tuple;
  missing or inconsistent provenance fails closed. E2.3.3 imposes no arbitrary maximum age on
  verifier results: stale means the source is no longer the current pointer or required state,
  version, or provenance checks fail, not merely that time elapsed. Obtain a new verifier result
  whenever re-verification is required. Referenced attempts are immutable and excluded from
  retention pruning. Foreign-key existence alone does not establish these semantic relationships.
* Raw idempotency keys and bearer credentials are never persisted or logged. Idempotency keys are
  high-entropy; only the key hash is stored. Authentication and authorization precede replay lookup.
  A revoked/invalid credential receives generic 401 and no prior result, even after a committed
  acceptance. This favors revocation security over retry convenience.
* Migration 0003 is frozen; future schema belongs in an explicit new migration. No automatic
  migration/database administration, E2.4 cross-path exclusivity, or production verification
  wiring without separate prerequisites and activation approval.
* First-operator provisioning uses a single-use, explicitly confirmed local administrative CLI.
  Public APIs cannot bootstrap, repeat bootstrap, self-assign identity, or trust client-supplied
  `operator_id`. Generate a high-entropy credential locally, store only its domain-separated hash,
  display it once after commit through a protected interactive terminal, and never persist/log the
  raw credential. Lost credentials require explicit local rotation; bootstrap re-execution refuses.
* The MVP has one authorized operator and at most one active credential for that identity.
  Disablement blocks acceptance; revocation is terminal. Future dual-control extensibility is
  preserved, but dual control is not implemented in E2.3.3. Reconsider it before concurrent
  operators, high-value/regulated use, separation-of-duties requirements, disputes, or suspected
  credential/host compromise.
* Declines are outside E2.3.3. Preserve existing internal decline behavior; do not add
  identity-bound declines or unrelated transitions.
* Failed authentication and business denials use bounded, redacted security logs; no permanent
  per-attempt denial database records are added in E2.3.3.
* The approved operator-acceptance HTTP mapping is: malformed request format 400; missing, invalid,
  disabled, or revoked credentials/identities, or identity without acceptance capability, 401;
  missing intent 404; expected client-resolvable eligibility/version/state conflicts 409;
  unexpected persistence conflicts, integrity/trigger failures, or internal invariant violations
  500; temporary SQLite unavailability/busy 503; and successful acceptance or permitted
  authenticated replay 200. Map only known typed categories with endpoint-specific logic; unknown
  internal/database failures are 500. Preserve the existing donor-recheck mapping. The route and
  request/response schema and field names remain provisional.
* HTTPS is required wherever traffic leaves a trusted local process. Rate limiting is required
  before acceptance API exposure beyond a trusted local process.
* Backups must be encrypted, access-controlled, and restoration-tested. Detailed retention periods
  require a separate operational policy.
* Production acceptance remains disabled until separately approved prerequisites are met.

### Provisional implementation details (not approved requirements)

* The route, request/response schemas and fields, and final public error-code names remain
  provisional until implementation-level compatibility review against existing API conventions.
  The HTTP status/error classification in Section 11 is approved and is not provisional.
* CLI command names, terminal UX/secret-delivery procedure, concrete rate limits, and deployment
  configuration remain implementation/operations details. Replacement identity creation after
  terminal revocation is out of scope and requires separate explicit approval; no replacement
  operation is authorized here. Other details must satisfy the approved security constraints above.
* The proposed new schema/table names and audit layout require implementation review; the privacy
  requirements and no-raw-secret rules are approved constraints.

### Deferred or outside E2.3.3

* Dual-control implementation and quorum evidence.
* Identity-bound decline workflows and E2.4 cross-path exclusivity.
* Independently tamper-evident/external audit evidence.
* Backup retention duration, to be set by separate operational policy.

### Known evidence limitation

* A standalone E2.3.1 implementation report was absent from the reviewed inventory. The proposal
  records the gap without fabricating a report.

