# Phase E1: verification service and state machine

Status: implemented with a **fake reader and in-memory state only**, **disabled by default**.
This is not payment verification. Nothing in E1 reads a wallet, contacts lightwalletd, persists
verification state or changes a real donation's status. No real Ironwood payment has been verified.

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
* Verification state, claims, attempts, audit entries and idempotency keys are in memory and lost on
  restart. With several worker processes each would have its own store.
* `created_height` is not stored by VEILCARE; `SqlIntentSource` always returns `None`, which the
  service reports as `intent_created_height_unknown` without calling a reader.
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

## 11. Required for E2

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
