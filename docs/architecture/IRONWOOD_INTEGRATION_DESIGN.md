# Ironwood payment verification: integration design (Phase 2B-1D)

Status: **design document (Phase 2B-1D)**, written against VEILCARE baseline
`667f20a9cc86ee34f4491264468559410db1f1b4`. Verifier: `D:\Dev\veilcare-ironwood-harness` (synthetic
data only; see its `INTEGRATION_READINESS_REVIEW.md`).

Implementation status (reviewed at VEILCARE commit `c2d40ee`, E1.1):

* **E0 done** (harness `ef970c4`): result contract v1 (`VERIFIER_RESULT_CONTRACT.md`), output identity
  `(txid, output_pool, output_index)`, `wallet_db_busy`; 428 synthetic tests. Packaging the harness as
  a versioned module (§11) was not done.
* **E1 done, synthetic only** (`c2d40ee`): service, state machine, `FakeReader`, **in-memory** store and
  one recheck endpoint behind `VEILCARE_WALLET_VERIFICATION` (default off); see
  `E1_VERIFICATION_SERVICE.md`. E1 has no reader process, reads no wallet, persists nothing and
  **does not verify payments**.
* **E2–E5 not started.** Everything marked [proposal] below that is not listed above is unimplemented.
* Where this document disagrees with the v1 contract or `E1_VERIFICATION_SERVICE.md`, those are
  authoritative; such places are marked **(superseded)**.

"Ironwood support" means only that the verifier reads the pinned upstream wallet schema, including
the Ironwood pool, in synthetic tests. **No real wallet, payment or Ironwood output has been verified
end to end.** Until one has, the UI must keep saying "operator-confirmed" for testnet payments.

Evidence tags used below: **[code]** read in the repository at the stated path; **[upstream]** read in
pinned upstream source; **[proposal]** design not yet built; **[unverified]** needs a real-wallet test.

---

## 1. Current VEILCARE architecture (as found in the code)

### 1.1 Donation intents [code]

* `backend/app/routers/donations.py::create_intent` (`POST /api/donations/intents`).
  * Body `schemas.DonationIntentIn`: `campaign_id`, `amount_zat` (1..1000 ZEC), `mode` ∈
    `simulated | testnet_manual`.
  * Refuses campaigns with `accepts_veilcare_donations = False` (409) and simulated intents on
    non-`demonstration` listings (409).
  * `services/zcash/adapters.py::get_adapter` → `SimulatedAdapter` or `TestnetManualAdapter`
    (the latter validates `VEILCARE_TESTNET_RECEIVE_ADDRESS` with `address.inspect_address`).
  * `reference = secrets.token_hex(6).upper()` (12 hex chars). The **memo text actually placed in the
    ZIP-321 URI is `"VEILCARE testnet ref " + reference`** (`TestnetManualAdapter.create_request`).
  * Stores `models.DonationIntent` with `status="awaiting_payment"`,
    `expires_at = now + payment_intent_ttl_minutes` (60), `receipt_token_hash` (SHA-256), and
    writes audit event `donation.intent_created`; one `db.commit()`.
* No chain height is recorded at creation, and no wallet account identifier exists anywhere.

### 1.2 Status representation [code]

* `models.DonationIntent.status`: free `String(20)`, values used: `awaiting_payment`, `confirmed`,
  `expired`. No DB CHECK constraint.
* `confirmation_method`: `simulation` | `operator_attested`. `txid` `String(64)`, **not unique in the
  schema**; uniqueness is an application check in `operator_confirm`.
* `reference` is `unique=True`.
* Expiry is lazy: `_expire_if_needed` flips `awaiting_payment → expired` during `GET` handlers
  (`get_intent`, `simulate_confirmation`, `verify_receipt`) and commits. There is no background expiry.
* Frontend `frontend/src/lib/types.ts:70` hard-codes
  `status: 'awaiting_payment' | 'confirmed' | 'expired'`; `pages/Donate.tsx:44-45` polls
  `GET /api/donations/intents/{id}` every 8 s while `testnet_manual` and `awaiting_payment`.
* `routers/campaigns.py::campaign_progress` sums intents with `status == "confirmed"` grouped by
  `mode`, reporting `confirmed_testnet_*` (mode `testnet_manual`) and `simulated_*` separately.
* `routers/transparency.py::impact_summary` exposes counts by status.

### 1.3 Manual operator confirmation [code]

`POST /api/operator/donations/{intent_id}/confirm` (`donations.py::operator_confirm`), body
`OperatorConfirmIn{txid: 64 hex}`:

* auth: `Authorization: Bearer <VEILCARE_OPERATOR_TOKEN>`, `hmac.compare_digest`; empty token
  configured ⇒ always 401;
* only `mode == "testnet_manual"`; refuses `status == "confirmed"`; **does not refuse `expired`**;
* rejects a txid already stored on another intent (SELECT then UPDATE: not atomic, see §7);
* sets `confirmed`, `txid`, `confirmed_at`, `confirmation_method="operator_attested"`; audit
  `donation.testnet_confirmed` with `detail="txid=…"`.

There is no operator UI page; the endpoint is used with an HTTP client. One shared token, no
per-operator identity, no rate limit.

### 1.4 Other facts relevant to the design [code]

| Question | Finding |
|---|---|
| Owner of payment logic | `routers/donations.py` (HTTP) + `services/zcash/adapters.py` (`PaymentAdapter` seam). `docs/ARCHITECTURE.md` already names the adapter seam as the extension point. |
| AuthN/AuthZ | Public endpoints have none (intent create/read, receipts, audit). Operator endpoint: single bearer token. CORS: `GET, POST` from configured origins (`main.py`). |
| Persistence | SQLAlchemy 2 sync sessions, `db.get_db()` per request, `autoflush=False`, explicit `db.commit()` in handlers; SQLite file `backend/.data/veilcare.db`, `check_same_thread=False`; `Base.metadata.create_all` at startup, **no migration tool** (Alembic absent). |
| Background tasks | None. No scheduler, threads, `BackgroundTasks` or queue (grep of `backend/` and `frontend/src`). |
| Errors to frontend | `HTTPException(status, "message string")`; `frontend/src/lib/api.ts::request` shows `body.detail` (string or joined validation messages) or `Request failed (N)`; status 0 = backend unreachable. No machine-readable error codes. |
| Demo vs informational | `Campaign.listing_type` ∈ `informational | demonstration | partner_authorized`; only the 3 `demo-*` campaigns in `seed_data.py` have `accepts_veilcare_donations=True`. Real organisations are informational and refuse intents (409). |
| Audit log | `services/audit.py::record` hash-chains events (SHA-256 over prev hash + fields); `verify_chain` recomputes. `GET /api/audit/events` and `/api/audit/verify` are public. |

### 1.5 Interfaces that must stay backward-compatible

1. `POST /api/donations/intents` request and `DonationIntentCreated` response (the receipt token is
   returned once).
2. `GET /api/donations/intents/{id}` → `DonationIntentOut`; existing `status` values keep their meaning.
3. `POST /api/donations/intents/{id}/simulate-confirmation` (simulated, demo only).
4. `POST /api/operator/donations/{id}/confirm` (manual path stays available as fallback).
5. `POST /api/receipts/verify` → `ReceiptVerifyOut` (the Wallet page stores receipts locally).
6. `GET /api/payments/config` (`confirmation_method` currently `"operator_attested"`).
7. Progress/impact aggregates keep simulated and testnet totals separate.
8. Audit chain format (existing hashes must still verify).

---

## 2. Proposed architecture [proposal]

```mermaid
flowchart LR
    subgraph U_web["OS account: veilcare-web"]
        FE["Browser (React)"] -->|"HTTPS /api"| API["A. FastAPI backend<br/>routers/donations.py"]
        API --> SVC["B. Verification service<br/>(in-process adapter, job table)"]
        API --> VDB[("F. VEILCARE DB<br/>veilcare.db")]
        SVC --> VDB
    end
    subgraph U_reader["OS account: veilcare-wallet-reader"]
        RD["C. Wallet-reader process<br/>harness verify_wallet()"]
    end
    subgraph U_sync["OS account: veilcare-wallet-sync"]
        SY["D. zcash-devtool 8e760fe<br/>wallet sync (supervised)"]
        WDB[("E. wallet.db<br/>holds UFVK")]
        TIP[["tip.json<br/>(height, observed_at)"]]
        SY -->|"read/write"| WDB
        SY -->|"writes after each sync"| TIP
    end
    LWD["lightwalletd testnet<br/>(single server, M4)"] -->|"compact blocks, tip"| SY
    SVC -->|"named pipe, JSON, authenticated<br/>intent facts only"| RD
    RD -->|"typed verdict"| SVC
    RD -.->|"read-only ACL + mode=ro<br/>one BEGIN…ROLLBACK"| WDB
    RD -.->|"read-only ACL"| TIP
    OP["G. Operator (HTTP client / future UI)"] -->|"bearer token"| API
```

### 2.1 Responsibilities

| Component | Owns | May read wallet DB | May write VEILCARE donations | Never |
|---|---|---|---|---|
| **A. FastAPI backend** | HTTP, input validation, authz, rate limits, public status mapping | **No** (OS ACL denies) | Yes, via B only for verification outcomes | accept `confirmed`, paths, account ids, tip or policy from a browser |
| **B. Verification service** (module `services/zcash/verification.py`, in A's process) | job creation/dedup, building the request from persisted intent data, calling C with a timeout, applying the state machine, audit | No | **Yes, the only automatic writer of verification state** | trust anything C returns without re-validating type and status |
| **C. Wallet-reader** (separate process, own account) | load trusted config (wallet path, account UUID, known migrations, policy), read `tip.json`, call `verify_wallet()`, return a verdict | **Yes, read-only, only it** | No (no access to `veilcare.db`) | write anything; accept a path, account, policy or tip from the request |
| **D. Sync supervisor + zcash-devtool** | `wallet sync` on a schedule, write `tip.json`, restart on crash, backups | Owner (read/write) | No | run as the web account; share the wallet directory with A |
| **E. Wallet DB** | notes, scan state, UFVK | — | — | be copied to logs, backups readable by A or C beyond need |
| **F. VEILCARE DB** | intents, verification attempts, audit chain | — | A/B only | store UFVK, raw memos, wallet rows |
| **G. Operator workflow** | resolve `review`, manual confirm fallback, reorg follow-up | No | Yes, through authenticated operator endpoints | bypass the state machine |

### 2.2 Why C is a separate process, and what that does *not* give us

The wallet DB contains the account's **full viewing key in plaintext** (H1). A process that can read
the file can read every incoming payment's amount and memo. Keeping that capability out of the
internet-facing FastAPI process limits a web-app compromise to "can ask C for verdicts about intents",
not "can read the wallet". This only holds if the OS enforces it:

* C, D and A run under **three different Windows local accounts** (no admin rights, "Deny log on
  locally" for C and D, started by Task Scheduler/Service Control Manager with stored credentials that
  only the machine administrator manages).
* NTFS ACLs (§8.2): `veilcare-wallet-sync` Full control on the wallet directory; `veilcare-wallet-reader`
  **Read & List folder** on the directory and Read on files; `veilcare-web` **no access**. Inheritance
  disabled on that directory. Administrators retain access (they can do anything; that is the H1 boundary).
* The reader's request channel is a local named pipe whose DACL grants connect only to `veilcare-web`,
  plus an HMAC challenge (`multiprocessing.connection` `authkey`, stdlib). Messages are JSON via
  `send_bytes/recv_bytes` — **never `send/recv`, which unpickle**.
* If all three run as the same user (the likely first demo setup), the separation is organisational,
  not a security boundary, and the documentation must say so.

A separate process does **not** fix H1: anyone who can write `wallet.db` or `tip.json` (D's account,
an administrator, malware running as either) decides the verdict. `mode=ro`, `query_only` and the
authorizer only stop the *reader* from changing the file.

### 2.3 Request and result flow

1. Trigger (§9): donor page `POST /api/donations/intents/{id}/verification/recheck` (path as built in
   E1), operator recheck, or the
   periodic sweep in B. None of these carry verification parameters.
2. B loads the intent from F. If it is not eligible (mode, state, cooldown, job already running) it
   returns the current state without contacting C.
3. B inserts a `verification_attempts` row (`state=running`, lease 30 s) inside a short write
   transaction; a unique partial index on `(intent_id) WHERE state='running'` deduplicates.
4. B sends C: `{attempt_id, intent: {reference_memo, amount_zat, expires_at, created_height},
   prior: {txid, mined_height, scanned_height} | null, now}`. The account UUID, wallet path, known
   migration IDs and `Policy` are **C's own config**; the request cannot override them.
5. C reads `tip.json`, calls `verify_wallet(...)` (validation before DB access, one read transaction),
   and returns `{attempt_id, status, reason, txid, mined_height, confirmations, scanned_height,
   tip_height, tip_observed_at, verifier_version, schema_fingerprint}`.
6. B re-validates the reply (types, enum values, `attempt_id` echo), then applies it with a
   compare-and-set on `intents.verification_version` (§7). Late or mismatched replies are recorded as
   `stale_result_discarded` and change nothing.

> **(superseded by contract v1 and E1)** Steps 4–6: the reader's reply is the 11-field v1 result
> (`VERIFIER_RESULT_CONTRACT.md` §3), which has **no** `attempt_id`, `scanned_height`, tip fields or
> verifier version. E1's `ReaderRequest` is `{reference_memo, amount_zat, expires_at, created_height,
> prior: {txid, output_pool, output_index, mined_height} | null}` and carries no `now` (the reader
> uses its own clock). Stale replies are detected from the service's own in-flight attempt, the
> record version and the result's `verified_at` (`E1_VERIFICATION_SERVICE.md` §5). Step 3's attempts
> table is not built: E1 keeps attempts in memory.

### 2.4 Timeouts and failure behaviour

| Situation | Behaviour | Donation state change |
|---|---|---|
| C not running / pipe absent | attempt `error: reader_unavailable` | none; retry with backoff |
| C does not reply in 10 s | B abandons, attempt `error: reader_timeout`; late reply discarded | none |
| C crashes mid-read | pipe EOF → `reader_unavailable`; SQLite rolls back the read txn when the process dies (no lock left) | none |
| Wallet file missing | `wallet_db_unavailable` | none; operator alert after N consecutive |
| `SQLITE_BUSY` (sync committing) | C retries the snapshot (§5) then `wallet_db_busy` | none |
| Hot journal present (sync crashed) | expected: read-only connection cannot roll it back, read fails (`SQLITE_READONLY_ROLLBACK` family) → `wallet_db_unreadable` **[unverified]** | none until D recovers |
| Schema changed (devtool upgraded) | `schema_incompatible` | none; **all** auto-verification pauses, manual path remains |
| `tip.json` stale > 5 min | `server_tip_stale` | none |
| Wallet still syncing (scan lag, gaps) | `wallet_behind_server_tip`, `scan_queue_gap`, `scan_incomplete` | stays `awaiting_payment`/`pending` |

Every failure is fail-closed: no error path can produce `confirmed`.

---

## 3. Alternatives considered for A–E

| Option | Verdict |
|---|---|
| FastAPI imports the harness and reads `wallet.db` directly | Simplest; rejected for anything beyond a single-user local demo because the web process then holds the UFVK. Acceptable **only** as Phase E1 on a dev machine with the risk written on the page. |
| Reader as one-shot subprocess spawned by FastAPI | Runs as the same user (no isolation on Windows without credentials) and costs a Python start per check. Rejected. |
| Reader exposed on `127.0.0.1` HTTP | Any local process can connect; needs its own auth. Named pipe with DACL is stricter. |
| VEILCARE calls `zcash-devtool` CLI per check | Spawns a 100 MB binary that opens the wallet read/write. Rejected. |

---

## 4. Data model changes [proposal]

Additive only (no existing column changes meaning). There is no migration tool, so E2 must add one
(Alembic is a new dependency and needs approval) or ship an explicit `ALTER TABLE` script with a
backup step.

`donation_intents` new columns:

| Column | Purpose |
|---|---|
| `verification_state` | internal state machine (§6); NULL for simulated and legacy rows |
| `verification_version` INTEGER NOT NULL DEFAULT 0 | optimistic-lock counter for compare-and-set |
| `created_height` INTEGER | server tip when the intent was issued (from `tip.json`); intent creation refused for wallet-verified mode if unavailable or stale |
| `memo_text` | not stored: derived as `"VEILCARE testnet ref " + reference`; keeps raw memo out of the DB and logs |
| `seen_txid`, `seen_mined_height`, `seen_scanned_height` | `PriorObservation` for the next run |
| `last_verified_at`, `last_reason`, `review_reason`, `next_check_after` | UI and scheduling |

New table `verification_attempts`: `id`, `intent_id`, `trigger` (`donor|operator|sweep`),
`requested_at`, `finished_at`, `state` (`running|done|abandoned`), `verifier_status`, `reason`,
`txid`, `mined_height`, `confirmations`, `scanned_height`, `tip_height`, `tip_observed_at`,
`verifier_version`, `schema_fingerprint`, `applied` (bool), `applied_transition`.

Note **(superseded in part)**: contract v1 does not carry `scanned_height`, tip fields or a verifier
version, so an attempt can only record them if a later contract version adds them; the same applies
to `seen_scanned_height`.

Constraints: `UNIQUE(txid, output_pool, output_index)` over claimed outputs (the E0 output identity;
an earlier draft said `UNIQUE(txid)`, which would wrongly block two outputs of one transaction)
replaces the app-level check;
`CHECK` on `verification_state` values; unique partial index on running attempts.

New mode: `mode = "testnet_wallet_verified"` (adapter `TestnetWalletVerifiedAdapter`, same URI as
`TestnetManualAdapter`). Existing `testnet_manual` rows are untouched and remain operator-only.
`campaign_progress` must then report wallet-verified totals separately or under testnet with the
method shown — decided in E3 (unresolved Q6).

---

## 5. SQLite coordination with wallet sync

### 5.1 What the code establishes

* Wallet writes go through `WalletDb::transactionally` → `rusqlite::Connection::transaction()`,
  i.e. **DEFERRED** transactions (`zcash_client_sqlite/src/lib.rs:728-732`, pinned rev) [upstream].
* rusqlite 0.37.0 (pinned in `zcash-devtool-8e760fe/Cargo.lock`) sets `sqlite3_busy_timeout(db, 5000)`
  on every open (`inner_connection.rs:119`); neither zcash_client_sqlite nor zcash-devtool changes it or
  `journal_mode` [upstream]. So the wallet runs in rollback-journal (`DELETE`) mode and a sync commit
  blocked by a reader **waits up to 5 s** before failing with `SQLITE_BUSY`.
* The verifier connects with Python's default 5 s timeout and holds `BEGIN … ROLLBACK` across four
  SELECTs; in `DELETE` mode this holds a SHARED lock that prevents the writer's EXCLUSIVE lock
  (harness test `test_concurrent_reorg_cannot_be_mixed_into_snapshot`) [harness, synthetic].
* What a failed commit does to a running `zcash-devtool sync` (abort, retry, partial progress) is
  **[unverified]**.

### 5.2 Options

| Option | Correctness / consistency | Impact on sync | Failure behaviour | Complexity | Security |
|---|---|---|---|---|---|
| **1. Short-lived reads** (snapshot only, bounded duration) | One snapshot per check ✔ | Sync commit waits ≤ read time (ms) inside its 5 s busy window | Reader gets BUSY while sync holds EXCLUSIVE; retry | Low | none new |
| **2. Dedicated reader process, serialized** (one check at a time, global) | ✔ | Bounds reader concurrency to 1 → at most one SHARED holder | Queue backpressure; requests time out instead of piling up | Medium (needed anyway for H1) | Positive (isolation) |
| **3. Serialize sync and verification** (supervisor lock: pause sync, verify, resume) | ✔, plus no contention at all | Sync paused for the batch; tip goes stale if batches are long | Supervisor bug can stall sync; needs IPC between C and D | High | Couples C and D; C gains influence over sync |
| **4. Bounded exponential backoff + jitter** on BUSY | ✔ (each retry a new snapshot) | none | Gives up after budget → `wallet_db_busy` (retryable) | Low | none |
| **5. WAL mode** | ✔, readers never block writers | none | **Changes the wallet file permanently**; read-only OS account cannot open a WAL DB unless `-shm` exists and is writable/handled; upstream never tests WAL; backups must include `-wal` | Low code, high operational risk | Reader would need write access to `-shm` → weakens the read-only ACL |

WAL is **rejected**: it requires changing the wallet's journal mode (forbidden), and its read-only
semantics conflict with the OS-level read-only design.

### 5.3 Recommendation for the first demo: 1 + 2 + 4

* C runs **one verification at a time** (single worker; B never sends more than one request per intent
  and C's queue is bounded at 8, rejecting beyond with `reader_busy`).
* Snapshot budget: C sets `timeout=1.0` on its connection and aborts a snapshot that exceeds 1 s
  (`sqlite3` progress handler + `interrupt()`); measured target < 100 ms. This keeps any sync commit
  wait at ≤ ~1 s, well inside rusqlite's 5 s.
* On BUSY/locked: retry up to 3 times with full-jitter exponential backoff (base 250 ms, cap 2 s,
  total ≤ 5 s), each retry a fresh snapshot; then return `wallet_db_busy` (retryable).
* Periodic sweep at most every 30 s (≈ one block at 25 s target spacing) and only for intents in
  `awaiting_payment`/`pending`.
* **Must be measured on a real wallet before the demo** [unverified]: snapshot duration with a
  realistic wallet size, and sync behaviour when its commit hits BUSY. If sync aborts on BUSY, fall back
  to option 3 (supervisor-serialized) for the demo.

---

## 6. Donation verification state machine [proposal]

### 6.1 Mapping from the verifier

The harness has **five verdict statuses**: `confirmed`, `pending`, `not_found`, `rejected`, `error`.
There is no `review` status in the verifier; `rejected` reasons (`wrong_pool`, `underpaid`,
`overpaid_needs_review`, `multiple_outputs_carry_reference`, `intent_expired_payment_needs_review`,
`mined_before_intent_created`, `wrong_receiving_account`, `not_an_external_receipt`) mean "money
matching the reference arrived but cannot be auto-accepted" → donation `review`. Reorg-type `error`
reasons with a prior observation also go to `review`.

States (stored in `verification_state`): `awaiting_payment`, `pending`, `review`, `confirmed`,
`expired`. Two of the suggested states are deliberately **not** persisted:

* `created`: intent creation is one transaction that already ends in `awaiting_payment`; a separate
  `created` state would only describe a row that cannot exist. If `created_height` cannot be obtained,
  no row is created (503).
* `error`: an error is a property of an **attempt**, not of the donation. A failed check leaves the
  donation where it was and records `last_reason`. Showing "error" to a donor because the reader was
  restarting would be wrong.

### 6.2 Transitions

| From | Event | To | Who |
|---|---|---|---|
| — | intent created (tip fresh) | `awaiting_payment` | API |
| `awaiting_payment` | verdict `pending` | `pending` | B |
| `awaiting_payment`, `pending` | verdict `confirmed`, output identity `(txid, output_pool, output_index)` not claimed by another intent | `confirmed` (`confirmation_method="wallet_verified"`) | **B only** |
| `awaiting_payment`, `pending` | verdict `rejected`, or `confirmed` whose output identity is already claimed | `review` | B |
| `pending` | `previously_mined_tx_now_unmined`, `reorg_detected_payment_moved`, `previously_seen_payment_disappeared`, `chain_rolled_back_since_last_check` | `review` | B |
| `awaiting_payment` | `not_found/intent_expired_unpaid` or wall-clock expiry | `expired` | B / lazy expiry |
| `expired` | verdict finds a candidate (`rejected/intent_expired_payment_needs_review`, `pending`) | `review` | B (late payments must not be lost) |
| `review` | operator accepts (records reason) | `confirmed` (`confirmation_method="operator_reviewed"`) | operator |
| `review` | operator declines (refund handled off-platform) | `expired` (`review_reason` kept) | operator |
| `confirmed` (`wallet_verified`) | later check: payment disappeared / moved / unmined | `review` with `review_reason="post_confirmation_reorg"` | B |
| `awaiting_payment` | operator manual confirm (existing endpoint, `testnet_manual` only) | `confirmed` | operator |

**Forbidden:** any transition into `confirmed` initiated by a browser; `confirmed → awaiting_payment`
or `pending`; `expired → confirmed` without operator review; any transition out of `confirmed` except
the reorg path above; any change to simulated intents by B.

Retryable outcomes (state unchanged, `next_check_after` set): every `error` code except
`schema_incompatible` and the reorg codes; `not_found/no_output_with_reference`; `pending` reasons.
**(superseded)** Retryability now comes from the contract's per-code retry class (`none`, `later`,
`fix_input`, `operator`; `VERIFIER_RESULT_CONTRACT.md` §5): only `later` codes are retried
automatically; `fix_input` and `operator` codes (for example `wallet_db_unreadable` and malformed
wallet rows, not only `schema_incompatible`) pause automatic checks (E1 §4.2).
Terminal: `confirmed` (except reorg follow-up) and `expired` without a later candidate after the
grace window (unresolved Q3: how long to keep sweeping expired intents; proposal 24 h).

Operator-only: `review → confirmed`, `review → expired`, manual confirm, re-enable checks after
`schema_incompatible`.

### 6.3 Public status (backward compatibility)

`DonationIntentOut.status` keeps its three values; new information is **additive**:

| `verification_state` | `status` (existing field) | new field `verification` |
|---|---|---|
| `awaiting_payment` | `awaiting_payment` | `{state:"awaiting_payment", last_checked_at, reason_code}` |
| `pending` | `awaiting_payment` | `{state:"pending", confirmations, required}` |
| `review` | `awaiting_payment` (or `confirmed` if it was confirmed before a reorg) | `{state:"review"}` with no detailed reason for donors |
| `confirmed` | `confirmed` | `{state:"confirmed", method}` |
| `expired` | `expired` | `{state:"expired"}` |

A confirmed donation that enters post-confirmation review keeps `status="confirmed"` for old clients
but is excluded from progress totals until resolved. Whether to show donors this is unresolved Q4.

---

## 7. Idempotency and auditability [proposal]

| Threat | Protection |
|---|---|
| Duplicate jobs | unique partial index on `verification_attempts(intent_id) WHERE state='running'`; lease expiry 30 s marks abandoned attempts |
| Duplicate payment matches | `UNIQUE(txid, output_pool, output_index)` over claimed outputs, enforced by SQLite, not a prior SELECT; the verifier already sends multi-output and duplicate-row cases to `rejected`/`error`. (The earlier gap, no output index in the verdict, was closed in E0; E1 enforces exclusive claims in memory.) |
| Replayed API requests | recheck has no side effect other than scheduling; cooldown 15 s per intent; operator actions carry an `Idempotency-Key` header stored with the result for 24 h |
| Concurrent operator actions | compare-and-set: `UPDATE … SET verification_state=?, verification_version=verification_version+1 WHERE id=? AND verification_version=?`; 0 rows → 409 `state_changed` |
| Stale results | result applied only if its attempt is still the one in flight, the version matches and its `verified_at` is not older than the last applied result (as built in E1; contract v1 has no attempt id or scanned height, so the reply cannot echo either) |
| Repeated transitions | transition function is pure (`(state, verdict) → state | None`); same-state results update `last_verified_at` only and write no audit event |
| Lost update (TOCTOU) in today's `operator_confirm` | fixed by the same CAS + unique index; today it is SELECT-then-UPDATE |
| Audit chain forks | `audit.record` reads the last hash then inserts; two concurrent writers could link to the same `prev_hash`. Writes that add audit events must run under `BEGIN IMMEDIATE` (SQLAlchemy event hook) |

### 7.1 What each attempt records

`attempt_id`, `intent_id`, trigger, timestamps, verifier status + reason code, txid (display order),
output pool and index, mined height, confirmations, schema version (hash of the pinned migration
IDs), whether it was applied and which transition. Wallet scanned height, tip height and verifier
version are not in contract v1 **(superseded)**.

**Never recorded:** seed phrases, spending keys, UFVK/UIVK, addresses other than the configured
receive address already in config, raw memo bytes, wallet rows beyond what the v1 result carries,
wallet file path (it contains the Windows user name).

### 7.2 What the audit log is and is not

`services/audit.py` is a **hash chain inside the same database it describes**. It detects accidental
edits and naive tampering of individual rows. It is **not** independently verifiable: anyone who can
write `veilcare.db` can rewrite every event and recompute every hash, and `verify_chain` will report
valid. Independent tamper evidence would need the chain head published or countersigned outside the
machine (e.g. periodic head hash written to an external append-only store or a signed timestamp).
That is out of scope; documentation must not call the log immutable.

Today `GET /api/audit/events` is public and `donation.testnet_confirmed` stores `txid=…`, linking a
donation id to a txid for anyone. That legacy behaviour is unchanged.

**Default for the wallet-verified path: transaction IDs are private.** They are not returned to the
browser and not written to any public audit detail; at most a salted hash may appear publicly.
E1 follows this: the recheck response and the in-memory audit entries contain no txid. Changing the
legacy operator path is still open (Q5).

---

## 8. Threat model and deployment (demo machine) [proposal]

### 8.1 H1 and M4 stated plainly

* **H1, wallet database trust boundary.** The verdict is computed from `wallet.db` (and `tip.json`).
  Whoever can write those files can make any intent appear paid. The file also holds the UFVK in
  plaintext, so whoever can read it can see every incoming payment and memo of that account (no
  spending ability). Read-only SQLite access in the verifier does not change either fact. Mitigation is
  OS access control, a dedicated machine for the wallet, and limiting who has administrator rights.
  Residual: an administrator or malware with the sync account's rights can forge confirmations.
* **M4, single lightwalletd server.** D syncs from one server, and `tip.json` comes from that server.
  A malicious or broken server can withhold blocks (payments never confirm), or present a fake chain
  tip and fake compact blocks. Trial decryption gives **no** protection here: the receive address is
  public (it is in every QR code), so anyone, including the server, can construct an output that the
  wallet decrypts with the right memo and amount. The confirmation count is only as good as the
  server's chain. Mitigation for later:
  compare tips from two independent servers before confirming; for the demo, document it and keep
  `min_confirmations` at 10.

### 8.2 Deployment checklist

| Area | Requirement |
|---|---|
| OS accounts | `veilcare-web`, `veilcare-wallet-reader`, `veilcare-wallet-sync`; standard users; not in Administrators; separate profiles; no interactive logon for C and D |
| Wallet file permissions | directory `C:\VeilcareWallet\` (no spaces, not under a user profile): inheritance off; SYSTEM + Administrators Full; sync Modify; reader Read & Execute + List; web none. Verify with `icacls` and record output in the deployment log |
| Journal visibility | reader **must** be able to list the directory and read `wallet.db-journal`; otherwise it cannot detect a hot journal and could read a half-written database |
| Configuration ownership | C's config (`wallet path`, `account_uuid`, `known_migrations` file, policy) owned by Administrators, read-only for C, not readable by web. A's config holds the pipe name and HMAC key, readable only by web |
| Process permissions | C: no network access needed (Windows Firewall outbound block for its program path); D: outbound to the lightwalletd host only |
| Path validation | C resolves the configured path once at start: must be absolute, under the configured wallet directory, a regular file, not a reparse point (symlink/junction) at any component, same volume serial and file ID on every open (detects swap). Path never comes from a request. |
| Symlink substitution | directory ACL prevents the web/reader accounts creating links; C re-checks file ID per snapshot; `mode=ro` URI opened on the resolved path |
| Log redaction | no paths, memos, UFVK, addresses in logs; reason codes only; txid allowed in operator logs only |
| Backups | D's account copies `wallet.db` with SQLite backup API while sync is stopped; backups encrypted (they contain the UFVK) and readable by Administrators only. VEILCARE DB backed up separately; backups of `veilcare.db` contain the audit chain |
| Process crashes | C crash: no lock left, attempts become `reader_unavailable`; D crash: hot journal blocks reads until D restarts and rolls back (reader returns `wallet_db_unreadable`) |
| Sync interruption | verdicts become `server_tip_stale`/`wallet_behind_server_tip`; no state change |
| Corruption | `wallet_db_unreadable` or `schema_incompatible` → auto-checks pause, operator alerted; restore from backup then full rescan from the birthday |
| Single-server trust | M4 above |
| Operator access | the bearer token is one shared secret; for the demo keep it in the web account's config only, rotate after each demo, never type it into the browser UI on a shared machine. Per-operator accounts are a later phase |

---

## 9. API contract [proposal]

All new endpoints return errors as `{"detail": {"code": "<stable_code>", "message": "<text>"}}`;
existing endpoints keep string `detail` (the frontend already handles both if `api.ts` reads
`detail.message`; that small change is part of E4).

### 9.1 `POST /api/donations/intents/{intent_id}/verification/recheck`

> **E1 status:** built with this path, flag-gated (`503 verification_disabled` when off,
> `503 verification_unavailable` with no reader), refusing any body **or query string** (422
> `request_parameters_not_allowed`), receipt token required. It answers synchronously with
> `{intent_id, verification_state, outcome, reason_code, retry, legacy_status}`, adds no field to
> `DonationIntentOut`, and has only a per-intent 15 s donor cooldown: the per-IP rate limit, `202` and
> `429` below are not built (E4). Cross-origin use also needs `X-Receipt-Token` added to the CORS
> allow-list (E4).

* Auth: **knowledge of the receipt token** (`X-Receipt-Token` header, compared by hash) — the intent
  id alone is not secret enough to let anyone trigger work. Operators use 9.3.
* Body: none. Any body is rejected (422). The browser cannot send a path, account, tip, policy,
  status or txid.
* Rate limit: 1 request / 15 s per intent and 30 / min per client IP (in-process token bucket; no new
  dependency).
* Behaviour: schedules (or joins) one attempt, waits up to 10 s for it, returns the intent.
* Response `200 DonationIntentOut` + `verification` (§6.3). `202` if the attempt is still running.
* Errors: `404 intent_not_found`, `401 receipt_token_invalid`, `409 not_wallet_verified_mode`,
  `429 rate_limited` (`Retry-After`), `503 verification_unavailable` (reader down, schema paused).

### 9.2 `GET /api/donations/intents/{intent_id}` (existing)

Unchanged fields, plus additive `verification` object. Still lazily expires.

### 9.3 Operator endpoints (bearer token, as today)

* `POST /api/operator/donations/{id}/recheck` – same as 9.1, no cooldown, returns attempt details.
* `GET /api/operator/donations/review` – intents in `review` with reason codes and attempt history.
* `POST /api/operator/donations/{id}/resolve` body `{decision: "accept"|"decline", note: str≤500,
  expected_version: int}` + `Idempotency-Key`. CAS on version → `409 state_changed`.
* Existing `POST /api/operator/donations/{id}/confirm` stays for `testnet_manual`; for
  `testnet_wallet_verified` it returns `409 use_review_workflow`.

### 9.4 Typed result (B ↔ C and B → API)

> **(superseded)** The B ↔ C result is the v1 contract (`VERIFIER_RESULT_CONTRACT.md` §3), parsed in
> E1 by `services/verification/contract.py::parse_result`. The sketch below is the original draft.

```python
class VerifierStatus(StrEnum): CONFIRMED, PENDING, NOT_FOUND, REJECTED, ERROR
@dataclass(frozen=True)
class ReaderResult:
    attempt_id: str; status: VerifierStatus; reason: str          # reason ∈ documented code list
    txid: str | None; mined_height: int | None; confirmations: int | None
    scanned_height: int | None; tip_height: int | None; tip_observed_at: datetime | None
    verifier_version: str; schema_fingerprint: str
```

Bounded timeouts: pipe connect 1 s, reply 10 s, request handler total 12 s. Retry policy for the
sweep: exponential from 30 s to 10 min with ±20 % jitter per intent; reset on state change.

---

## 10. Test plan

### 10.1 Already covered by the harness (synthetic) — not to be duplicated

Matching rules, amount/pool/account/scope checks, confirmations with scan-queue gaps, reorg codes
with a prior observation, one-snapshot reads in DELETE and WAL, input validation, ATTACH denial,
error mapping in `verify_wallet`, plus the v1 result contract (428 tests at `ef970c4`; see the
harness review and `VERIFIER_RESULT_CONTRACT.md`).

### 10.2 New in VEILCARE (all with fakes; no wallet, no network)

| Area | Tests |
|---|---|
| Adapter contract | B builds the request only from persisted intent + config; memo text equals URI memo; JSON schema of request/response; unknown status or reason → treated as error |
| Fake reader | in-process fake: scripted verdicts, crashes, timeouts, malformed JSON (E1 `FakeReader`; no pipe protocol exists yet) |
| SQLite busy | synthetic wallet DB + a writer holding EXCLUSIVE → reader returns `wallet_db_busy` within budget; writer with 5 s busy timeout commits after reader finishes |
| Timeout / crash | fake reader sleeps 11 s → `reader_timeout`, late reply discarded; killed reader → `reader_unavailable`, no state change |
| Stale results | two attempts, older finishes last → discarded; version mismatch → discarded |
| Duplicate jobs | 20 concurrent rechecks → one attempt row |
| Duplicate output | two intents, fake reader returns same txid confirmed → first confirmed, second `review`; DB unique index rejects direct insert |
| Reorg after confirmation | confirmed intent; fake returns `previously_seen_payment_disappeared` → `review`, excluded from progress |
| Operator review | accept/decline with CAS, idempotency key replay returns same result, wrong version → 409 |
| Invalid transitions | table-driven: every (state, verdict) pair against §6.2; forbidden pairs leave state unchanged |
| Concurrent rechecks | donor + operator + sweep at once → one attempt, one transition, one audit event |
| Authorization & rate limit | recheck without/with wrong receipt token; 429 after limit; operator endpoints without token |
| Frontend cannot force confirmation | any body on recheck → 422; no endpoint accepts `status`; simulate-confirmation refuses non-simulated modes |
| Backward compatibility | existing 8 API tests unchanged; `status` values unchanged; legacy `testnet_manual` flow unchanged |
| Audit | one event per transition, no memo/path/UFVK in detail; concurrent writes keep a linear chain |
| Expiry | late payment on expired intent → `review`, never `confirmed` |

### 10.3 Requires a real testnet wallet (separate approval)

Snapshot duration and sync interaction; actual memo bytes from real wallets; Ironwood pool code on a
real NU8 note; scan-queue states during a real sync; reorg behaviour; `tip.json` freshness.

---

## 11. Implementation roadmap

| Phase | Content | Complexity | Exit criterion |
|---|---|---|---|
| **E0** (prereq, harness) — **done** `ef970c4` | Add output pool/index to `Verdict`; freeze reason-code list as a versioned contract; package harness as an importable module with a version string (**not done**) | S | harness tests + contract test |
| **E1** — **done, synthetic** `c2d40ee` | `verification.py` service + state machine + attempts table + fake reader + all §10.2 tests; feature flag `VEILCARE_WALLET_VERIFICATION=off` by default. **As built:** in-memory store instead of an attempts table; rate-limit, SQLite-busy and crash tests deferred to E3/E4 | M | VEILCARE tests green; no behaviour change with flag off |
| **E2** | Migration tooling (needs dependency approval) or explicit SQL script; new columns/indexes; `operator_confirm` CAS fix | M | migration up/down tested on a copy of the demo DB |
| **E3** | Wallet-reader process + named pipe + config validation + path/ACL checks | M–L | runs under its own account against a **synthetic** wallet file |
| **E4** | API endpoints, rate limits, frontend: `verification` field, recheck button, honest copy ("verified by VEILCARE's own wallet, testnet") | M | UI tests; copy reviewed |
| **E5** | Real testnet wallet (separate approval): view-only account, sync supervisor, measurements from §5.3, one real Ironwood payment end to end | L | documented evidence; only then remove "not demonstrated" wording |

## 12. Rollback strategy

* Feature flag off ⇒ the recheck endpoint returns `503 verification_disabled` (as built in E1), the sweep stops,
  donors see today's flow, operators use the existing manual endpoint.
* Schema changes are additive; old code ignores new columns. Down-migration drops only new objects.
* Donations confirmed as `wallet_verified` stay confirmed after rollback; operators can re-review them
  through a SQL report (attempt history is kept).
* Reader and sync accounts can be disabled without touching VEILCARE.
* Before each phase: back up `veilcare.db`; tag the commit.

## 13. Unresolved questions

1. Tip source: `tip.json` from the sync supervisor (same trust as `wallet.db`) vs. C querying
   lightwalletd itself (new gRPC dependency, network access for C). Which does `zcash-devtool` expose
   cheaply, and is `get-info`'s tip from the server or the DB? **[unverified]**
2. What `zcash-devtool sync` does when a commit gets `SQLITE_BUSY` after 5 s.
3. How long to keep checking expired intents for late payments.
4. Should donors see post-confirmation review?
5. Should txids appear in the public audit log?
6. How wallet-verified totals appear in progress/impact next to operator-attested ones.
7. Whether real wallets reproduce the memo text byte-exactly (no trailing whitespace/NUL handling
   differences) — the verifier matches exactly and will report `not_found` otherwise.
8. How the configured receive address is bound to `account_uuid` (today nothing checks that the
   address in `VEILCARE_TESTNET_RECEIVE_ADDRESS` belongs to the wallet account C reads).
9. Whether a second lightwalletd server is available for M4 mitigation.
10. Whether Alembic may be added (dependency approval).
