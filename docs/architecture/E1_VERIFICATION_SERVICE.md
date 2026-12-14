# Phase E1: verification service and state machine

Status: implemented with a **fake reader**, **disabled by default**. E1 kept state in memory; E2.2
added a persistent SQL store for the same service (§12), used only by tests so far.
This is not payment verification. Nothing reads a wallet, contacts lightwalletd or changes a real
donation's status. No real Ironwood payment has been verified.

Interface specification: harness `VERIFIER_RESULT_CONTRACT.md`, version 1 (harness commit `ef970c4`).
Design background: `IRONWOOD_INTEGRATION_DESIGN.md` (Phase 2B-1D). Deviations are listed in §10.

## 1. Components

```mermaid
flowchart LR
    B["Browser"] -->|"POST …/verification/recheck<br/>X-Receipt-Token, no body"| R["routers/verification.py"]
    R -->|"flag off → 503"| X(( ))
    R --> S["VerificationService<br/>service.py"]
    S -->|"intent facts"| I["IntentSource<br/>intents.py"]
    S -->|"ReaderRequest"| RD["VerificationReader<br/>reader.py (E1: FakeReader only)"]
    RD -->|"v1 JSON"| S
    S -->|"parse_result"| C["contract.py"]
    S -->|"decide / check_transition"| M["state.py"]
    S --> ST[("InMemoryVerificationStore<br/>NOT persistent")]
```

| Module (`backend/app/services/verification/`) | Responsibility | Does not |
|---|---|---|
| `contract.py` | Strict v1 parser: exactly 11 fields, version 1, 5 statuses, 65 reason codes with retry classes, per-status shape rules, strict types, no NaN/duplicate keys, 4096-char limit | contain verification logic |
| `reader.py` | `VerificationReader` protocol, `ReaderRequest`, `PriorObservation`, reader errors, `FakeReader`, `synthetic_result()` | read any wallet; E1 has no real reader |
| `intents.py` | `IntentSource` protocol, `IntentRecord`, `InMemoryIntentSource` (tests), `SqlIntentSource` (read-only), memo text | write the database |
| `state.py` | `VState`, `Actor`, `ALLOWED` table, `check_transition`, pure `decide()` | do I/O |
| `store.py` | `InMemoryVerificationStore`: records, attempts, output claims, audit entries, idempotency keys, one lock | persist anything (`persistent = False`) |
| `service.py` | `VerificationService`: recheck, gating/dedup, reader call, parse, stale checks, apply, pacing, clock expiry, operator review | write `donation_intents.status` |
| `routers/verification.py` | one endpoint, feature flag, receipt-token check, refuses any body or query | accept a status, result or parameter |

## 2. Reader interface

```python
class VerificationReader(Protocol):
    def verify(self, request: ReaderRequest, *, timeout_s: float) -> str: ...  # v1 JSON or ReaderError

@dataclass(frozen=True)
class ReaderRequest:
    reference_memo: str        # "VEILCARE testnet ref " + reference (exact ZIP-321 memo text)
    amount_zat: int
    expires_at: datetime
    created_height: int
    prior: PriorObservation | None   # txid, output_pool, output_index, mined_height
```

No account id, wallet path, tip, policy or intent id is sent: those belong to the reader's own
trusted configuration (design §2). Errors: `ReaderUnavailable` (`reader_unavailable`),
`ReaderTimeout` (`reader_timeout`), anything else → `reader_failed`. Enforcing the timeout is the
reader's job; the service passes `timeout_s` (default 10 s).

## 3. Version-1 contract integration

* Every reply goes through `contract.parse_result`. Anything that is not a valid v1 result is an
  attempt failure `result_invalid` and changes no state.
* `schema_version` must equal the pinned value
  `sha256:c128f145…d97a` (`ServiceConfig.expected_schema_version`), else `schema_version_unexpected`.
  Error results may omit it.
* The reason table is a frozen copy of the contract; `tests/test_verification_contract.py` holds a
  literal copy, and a one-off cross-check during E1 parsed all 65 harness-serialized results with
  this parser and found the registries identical (not a committed test: it would couple the repos).

## 4. State machine

States (internal, in memory): `awaiting_payment`, `pending`, `review`, `confirmed`, `expired`.
`created` is not a state (intent creation is atomic); `error` is an attempt outcome, not a state.

### 4.1 Permitted transitions (`state.ALLOWED`; everything else raises `InvalidTransition`)

| From | To | Actor | When |
|---|---|---|---|
| awaiting_payment | pending | verifier | `pending` result, intent not expired |
| awaiting_payment | confirmed | verifier | `confirmed` result, not expired, identity not claimed elsewhere |
| awaiting_payment | review | verifier | `rejected`; or a candidate after expiry (`late_payment_after_expiry`); or identity already claimed |
| awaiting_payment | expired | verifier | `not_found/intent_expired_unpaid`, or any non-candidate result after wall-clock expiry |
| awaiting_payment | expired | clock | `expire_if_due` after `expires_at` |
| pending | confirmed | verifier | `confirmed` with the same identity (also after expiry: seen before it) |
| pending | review | verifier | `rejected`; `not_found` (`pending_payment_missing`); reorg error codes (`pending_payment_reorg`); different identity (`payment_identity_changed`); identity claimed elsewhere |
| expired | review | verifier | any candidate (`pending`, `confirmed`, `rejected`) → `late_payment_after_expiry` |
| confirmed | review | verifier | `not_found` (`confirmed_payment_missing`), other identity (`confirmed_payment_moved`), `pending` (`confirmed_payment_not_final`), `rejected` (`confirmed_payment_rejected`), reorg error codes (`confirmed_payment_reorg`) |
| review | confirmed | operator | accept (`operator_reviewed`); claims the seen identity |
| review | expired | operator | decline |

Unchanged state (recorded, no transition): `not_found` while awaiting; non-reorg errors anywhere;
the same confirmation again; any result while in `review` (the operator owns it).

Guarantees (each covered by tests and fault injection, §8):
* only a `confirmed` result, or an operator accepting a review, reaches `confirmed`;
* `rejected` never confirms; `expired` never confirms without an operator;
* a confirmed payment that disappears, moves, regresses or is rejected goes to `review`;
* transient errors (`wallet_db_busy`, `server_tip_stale`, …) never unconfirm.

### 4.2 Pacing (attempt level)

| Outcome | Next automatic check |
|---|---|
| `pending` / `not_found` (`later`) | base interval (30 s) |
| `error` or reader failure with `later` | exponential 30 s → 10 min |
| `fix_input` / `operator` | none; `sweep` skips the intent (`paused`); operator rechecks still run |
| `confirmed` (`none`) | none scheduled (periodic reorg rechecks are a scheduler concern, E3) |

## 5. Idempotency, stale results and output identity

* **Duplicate requests:** an attempt in flight (lease 30 s) makes every further recheck return
  `in_progress` with the same attempt id; the reader is called once (10-thread test). Donor rechecks
  within 15 s of the last attempt return `cooldown`.
* **Stale results:** a result is discarded (`stale_discarded`) if its attempt is no longer the one in
  flight (lease expired and a newer attempt started), if the record's version changed meanwhile
  (operator action, other result), or if its `verified_at` is older than the newest applied result.
  Contract v1 has no attempt id, so association is by the service's own attempt, not by the reply.
* **Repeated transitions:** same-state results write no audit entry.
* **Operator actions:** `expected_version` compare-and-set; `Idempotency-Key` replays return the
  stored outcome, a reused key with different parameters raises `idempotency_key_reused`.
* **Output identity** `(txid, output_pool, output_index)`: claimed exclusively when an intent is
  confirmed (automatically or by an operator). A second intent with the same identity goes to review
  (`output_already_claimed`) and an operator cannot accept it. Claims are never released
  automatically. Same txid with a different index or pool is a different identity.

## 6. Security boundaries

* Feature flag `VEILCARE_WALLET_VERIFICATION` (`Settings.wallet_verification_enabled`), default
  **false**. `ServiceConfig.enabled` also defaults to false; both must be on.
* `app.state.verification_service` is `None` in production: no real reader exists, so with the flag on
  the endpoint returns `503 verification_unavailable`.
* `POST /api/donations/intents/{id}/verification/recheck` checks, in order: flag (503), service (503),
  empty body and no query parameters (422 `request_parameters_not_allowed`), receipt token (401/404),
  eligibility (409 `not_wallet_verified_mode`).
* Only mode `testnet_wallet_verified` is eligible, and `DonationIntentIn.mode` still accepts only
  `simulated | testnet_manual`: **no intent that exists or can be created is eligible in E1**.
* The service never writes `donation_intents`; legacy `status`, progress totals and receipts are
  unaffected even when a fake `confirmed` result is applied (tested).
* Existing operator confirmation, its token check and all response shapes are unchanged.
* Audit entries hold codes and ids only (no memo, reference, txid, account or path) and live in
  memory; the database audit chain is not written.

## 7. Feature-flag behaviour

| Flag | Service injected | Result |
|---|---|---|
| off (default) | any | 503 `verification_disabled`, reader never called |
| on | none (production E1) | 503 `verification_unavailable` |
| on | test service | legacy intents: 409; synthetic in-memory intents: state machine runs, database untouched |

## 8. Tests

| File | Tests | Covers |
|---|---|---|
| `tests/test_verification_contract.py` | 165 | every reason code, five statuses, versions, unknown status/reason, missing/extra fields, identity and type rules, malformed JSON |
| `tests/test_verification_service.py` | 126 | each status and code through the service, reader failures, schema pinning, expiry and late payment, disappearance after confirmation, claims (incl. 8-thread race), duplicate/concurrent rechecks, stale results, operator review, full transition table |
| `tests/test_verification_api.py` | 19 | flag default, 503/422/401/404/409 paths, browser cannot force confirmation, legacy shapes and operator flow unchanged |

Backend: 326 passed (16 existing unchanged). Fault injection on scratch copies: 13/13 faults caught
(rejected auto-confirms, late payment confirms, disappearance ignored, claims not exclusive, stale
applied, duplicates not joined, unknown status accepted, error changes state, flag ignored, body
accepted, service enabled by default, schema not checked, operator version check removed).

## 9. Limitations (why this is synthetic, not verification)

* No reader process, no wallet, no lightwalletd, no tip source: `FakeReader` returns scripted text.
* In E1, verification state, claims, attempts, audit entries and idempotency keys were in memory
  and lost on restart. Since E2.2 all of them can be persisted (§12), and since E2.3.1 output claims
  are too (in E2.2 they were still volatile). The SQL store is not wired into the application.
* `created_height` (E2.2): stored in `donation_verifications.created_height`, read by
  `SqlIntentSource`. No production path records it yet (no trusted tip source); a missing value is
  `intent_created_height_unknown`, an unusable one `intent_created_height_unusable`, and neither calls
  a reader.
* Contract v1 has no wallet scanned height, so the verifier's own `PriorObservation` cannot be
  rebuilt; the service detects disappearance itself. Consequence: a payment seen `pending` before
  expiry and confirmed after it may come back from a real verifier as
  `rejected/intent_expired_payment_needs_review` and will go to review (fail-closed).
* No rate limiting beyond the per-intent donor cooldown; no operator HTTP endpoints for review.

## 10. Differences from the 2B-1D design (found before implementing)

| Design | E1 reality | Reason |
|---|---|---|
| New columns + `verification_attempts` table (§4) | in-memory store | E1 forbids schema changes |
| Additive `verification` field on `DonationIntentOut` (§6.3) | not added; response shapes unchanged | volatile in-memory state must not appear in persisted-looking API data |
| Reply echoes `attempt_id` (§2.3) | contract v1 has no attempt id | stale detection uses in-flight attempt, version and `verified_at` |
| Prior includes scanned height | not in contract v1 | see §9 |
| Recheck waits 10 s / returns 202 | synchronous call; timeout delegated to reader | no background workers in E1 |
| Per-IP rate limit, operator review endpoints | not implemented | E4 scope |
| Audit to the database chain under `BEGIN IMMEDIATE` | in-memory audit entries | no DB writes in E1 |

## 11. Required for E2 (as written for E1; status after E2.2 in §12.6)

1. Schema (needs a migration decision; Alembic is a new dependency requiring approval):
   `verification_state`, `verification_version`, `created_height`, seen identity and mined height,
   `review_reason`, `confirmation_method` values; `verification_attempts` table;
   **UNIQUE (txid, output_pool, output_index)** over claims; unique partial index on running attempts.
2. A persistent store implementing the same operations with SQL compare-and-set
   (`UPDATE … WHERE version = ?`) instead of a process lock.
3. Recording `created_height` at intent creation from a trusted tip source (design Q1).
4. A creation path for `testnet_wallet_verified` intents and the public `status` mapping (design §6.3).
5. Decide whether contract v2 adds wallet scanned height for `PriorObservation`.
6. Audit-chain writes serialized (`BEGIN IMMEDIATE`) and the legacy `operator_confirm` check-then-write
   race fixed with a real unique constraint.

## 12. E2.2: persistent verification state (as built)

Labels: **implemented and tested** (synthetic SQLite databases, fake reader), **test-only**,
**unavailable** (not built). Nothing in this section was verified against a real wallet, a real
verifier or real Zcash data.

### 12.1 Tables (revision `0002_verification_state`) — implemented and tested

| Table | Holds | Retention |
|---|---|---|
| `donation_verifications` | one row per wallet-verified intent: state, version, `row_revision` (compare-and-set), seen and claimed output identity, review reason, confirmation method, in-flight attempt, pacing, last result, `created_height` | permanent |
| `verification_attempts` | one row per attempt: trigger, base version, result fields, outcome, transition, superseded time | unchanged attempts prunable after 90 days (§12.4) |
| `verification_events` | the service's audit entries: transitions and review resolutions | permanent |
| `verification_operator_requests` | operator idempotency: SHA-256 of the key, the request, and the stored outcome | permanent |

`created_height` is immutable once set (trigger `tg_dv_created_height_fixed`). The legacy
`donation_intents.status` column is never written by the verification service (U9); legacy expiry
skips wallet-verified intents (U7). CHECK constraints mirror the service's validation.

### 12.2 Store — implemented and tested

`SqlVerificationStore` (`services/verification/sql_store.py`) implements the same unit-of-work
interface as `InMemoryVerificationStore`. Each unit is one `BEGIN IMMEDIATE` transaction; record
updates are compare-and-set on `row_revision`; values are validated before any write; a lost
compare-and-set or a locked database is `verification_busy` (503); a database that cannot be opened
or read is `verification_store_unavailable` (503). Both write nothing and never call the reader.
The E1 service tests in `tests/test_verification_service.py` run against both stores (parametrised
`memory` / `sql`). On the SQL store, **five test functions are skipped, 13 test cases in all**, each
through the helper `memory_only` with the reason "operator acceptance needs persistent atomic output
claims (E2.3)":

| Test function | Skipped cases | What it covers | Why it cannot run on the SQL store in E2.2 |
|---|---|---|---|
| `test_one_output_cannot_confirm_two_intents` | 1 | **automatic** claim exclusivity (a second intent paying with the same output goes to review, `output_already_claimed`), then an operator acceptance of that second intent being refused | its last step is an operator acceptance, which the SQL store refuses earlier (`output_claims_unavailable`) than the claim check this test expects. The automatic part is covered separately on the SQL store, within one store instance, by `test_verification_sql_store.py::test_concurrent_confirmations_of_one_output_claim_once` |
| `test_operator_accepts_review` | 1 | operator acceptance succeeding (review → confirmed, claim recorded) | acceptance is refused on the SQL store |
| `test_operator_idempotency_key` | 1 | replay and conflict of one key on an **acceptance** | acceptance is refused on the SQL store; key replay and conflict on a *decline* are tested on the SQL store in `test_verification_whole_flow.py` (`test_operator_retry_after_a_lost_reply_returns_the_stored_outcome`, `test_two_processes_racing_with_one_key_produce_one_outcome`) |
| `test_acceptance_with_a_malformed_identity_is_refused` | 9 (one per malformed identity) | acceptance refused (`output_identity_required`) when the stored seen identity is corrupt | the test corrupts the record in memory; the SQL store refuses to persist a malformed identity at all (`test_verification_sql_store.py::test_invalid_record_values_are_refused_before_writing`) |
| `test_acceptance_refused_when_identity_disagrees_with_latest_result` | 1 | acceptance refused when the seen identity differs from the latest result's | the test edits the in-memory record directly, which is not possible on the SQL store; on the SQL store acceptance is refused in any case |

Only two of the five (`test_operator_accepts_review`, `test_operator_idempotency_key`) are
acceptance-success tests. None of the skips hides a refusal: on the SQL store every acceptance is
refused before any write.

### 12.3 Idempotency keys — implemented and tested

`resolve_review` requires a key in exactly the format of `secrets.token_urlsafe(32)`: 43 characters
of base64url (`A-Z a-z 0-9 - _`), the last one of `AEIMQUYcgkosw048`. Keys that fit the format but
look non-random are refused: fewer than 20 distinct characters, a character more than 9 times, a run
of more than 5 equal characters, an ascending or descending alphabet sequence longer than 5, or any
8-character block occurring twice. These are heuristics (a random key fails them with probability
about 3 in 10 million; generate a new one). A refused key is `idempotency_key_invalid` (422) and is
not consumed. Only the key's SHA-256 is stored; hashing does not make a weak key strong. Records are
kept permanently, so a retried decision returns its stored outcome even after restart.

### 12.4 Administration — implemented and tested

`db_admin downgrade` and `db_admin prune-verification`: see `E2_OPERATIONS.md` §8 and §9. Both are
dry runs by default, need `--confirm`, back up first, and never run automatically.

### 12.5 Claims and operator acceptance

Revised 2026-12-13 (E2.3.2 post-audit remediation, finding L4). The four states below are kept
apart on purpose: only the first describes what the code does today.

**Current (since E2.3.1 / E2.3.2): persistent SQL output claims.**

* `verification_output_claims` (revision 0003) is the only authority for output ownership. Its
  primary key is the output, and `UNIQUE (intent_id)` gives one claim per intent.
* A verifier confirmation writes its claim in the same database transaction as the state change.
  The store reads the current holder under `BEGIN IMMEDIATE`. Triggers refuse any second,
  mismatched or altered claim.
* Claims survive restarts and are shared by every store instance and process on the file.
* There is no claim registry. `ClaimRegistry`, `InMemoryClaimRegistry` and `allow_volatile_claims`
  were deleted in E2.3.2. The only claim memory left is a per-transaction staging set, discarded
  with the transaction.
* A refused write raises a typed error with no reference to the driver error
  (`E2_OPERATIONS.md` §11).

**Test-only: the in-memory reference store.**

* `InMemoryVerificationStore` (E1, `persistent = False`) keeps its own volatile claims. It is the
  reference implementation the shared service tests run against.
* The service accepts it only when it is constructed with `test_only=True`
  (`require_durable_store`, finding L3). Any other non-durable store gives
  `verification_store_not_persistent` (503), at construction and again before every write path.
* Nothing under `app/` constructs it or opts in, and a test checks that.

**Deferred to E2.3.3: operator acceptance on the SQL store.**

* Review → confirmed is **unavailable** on the SQL store (`supports_operator_acceptance = False` →
  `output_claims_unavailable`, 409). It also needs an acceptable seen identity
  (`output_identity_required`, 409).
* These checks run before any write, so the idempotency key is not consumed. Declining
  (review → expired) works.
* The 13 `[sql]` acceptance tests stay skipped until then.

**Not wired.** `create_app` sets the service to `None`. With the flag on, the endpoints answer
`verification_unavailable`.

**Historical: E2.2 (superseded; none of this is true any more).**

* In E2.2, output claims went through a `ClaimRegistry` whose only implementation,
  `InMemoryClaimRegistry`, was test-only.
* Its claims lived in the memory of one store instance. They were lost at every restart, and each
  store instance had its own registry. Volatile claims therefore could not guarantee output
  exclusivity for automatic confirmation after a restart or in a second worker, for operator
  acceptance, or for independent workers.
* `test_one_output_cannot_confirm_a_second_intent_after_restart` was then a strict expected failure
  demonstrating the restart case. Since E2.3.1 it is an ordinary passing test.
* `SqlVerificationStore` then refused a non-persistent registry unless `allow_volatile_claims=True`
  was passed (tests only). Neither the parameter nor the registry exists any more.

### 12.6 Status of the E2 requirements (§11)

| §11 item | After E2.2 |
|---|---|
| 1. Schema | implemented, except the UNIQUE claim constraint: E2.3 |
| 2. Persistent store with compare-and-set | implemented (`row_revision`) |
| 3. `created_height` from a trusted tip source | column and read path implemented; recording at creation needs a trusted tip source (not built) |
| 4. Creation path for wallet-verified intents | test-only registration helper; no API path |
| 5. Contract v2 scanned height | not decided |
| 6. Serialized writes, legacy race | verification writes serialized; legacy engine unchanged until E2.4 |

### 12.7 Required in E2.3 before claims and operator acceptance can be enabled

Status at 2026-12-13: items 1–3 were done in E2.3.1 (revision 0003). The in-memory registry that
item 1 replaced was deleted in E2.3.2. Item 4 (operator acceptance) is E2.3.3. The list is kept as
written in E2.2.

1. A persistent claim table with `UNIQUE (txid, output_pool, output_index)`, written in the **same
   transaction** as the state change it guards, replacing the (E2.2) in-memory registry.
2. A migration for it (with a tested, data-safe downgrade), and a decision on what happens to
   existing confirmed records that have no claim row.
3. Claims never released automatically (a declined payment's output stays claimed), and a tested
   rule for review → confirmed: the claim insert must fail the whole transaction if another intent
   holds the output.
4. Then `supports_operator_acceptance = True` on the SQL store, the five skipped functions (§12.2)
   running on both stores, and fault injection on the claim path.

**E2.3 acceptance criteria for claims** (all must be met, on persistent atomic claims, before claims
or operator acceptance may be enabled):

* persistent atomic claims protect **automatic confirmation**: a second intent paid with an already
  claimed output never becomes confirmed;
* persistent atomic claims protect **operator acceptance**: accepting an output claimed by another
  intent fails the whole transaction;
* **concurrent workers** (separate store instances, and separate OS processes) never confirm the same
  output for different intents;
* **restart tests verify cross-intent exclusivity**: the strict expected-failure test
  `test_one_output_cannot_confirm_a_second_intent_after_restart` passes with its `xfail` removed,
  for both automatic confirmation and operator acceptance.
5. Only after that: wiring a persistent service into `create_app`, which also needs a real reader,
   a trusted tip source and the remaining E2.4/E3 work. None of this exists yet.
