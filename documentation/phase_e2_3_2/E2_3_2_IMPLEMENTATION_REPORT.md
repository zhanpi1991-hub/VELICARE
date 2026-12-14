# VEILCARE E2.3.2 — Typed integrity errors and volatile registry removal: implementation report

Status: implemented on top of the uncommitted, audited E2.3.1 work; **nothing staged, committed or
pushed**. Investigation first: `BASELINE_AUDIT.md` (this folder) was written before any application
code changed.

## 1. What changed and why

**A. Typed integrity errors.** The SQL store used to re-raise SQLAlchemy's `IntegrityError`
unchanged. Its text carries the SQLite message, the SQL statement and its parameters (txids, intent
ids, key hashes). Nothing reached a client in production, because no service is wired. But the
error was untyped, so callers could not tell an output conflict from a bug, and any future wiring
or log would have exposed it.

Now every integrity refusal in a store transaction does the following:

* it is rolled back completely;
* it is classified from SQLite's exact message and extended result code by
  `app/services/verification/integrity.py`;
* it is raised as a typed `VerificationIntegrityViolation` subclass with `raise … from None`, so
  the driver error is not chained;
* it is logged once, with fixed identifiers only;
* it is never retried.

The new errors extend the existing `VerificationError` hierarchy (stable `code`, router mapping),
so this is not a parallel error architecture. `InvalidStoreValue` (the store's pre-write
validation) joins the same hierarchy as invalid persistence state. It stays a `ValueError` for
compatibility, and its text is now a fixed label without the value.

**B. Volatile registry removal.** After E2.3.1 the claims table was already authoritative. The
registry could only add refusals. It also blocked honest construction of the store, kept
`persistent` False, and made `store.claims` report process memory. Its only remaining job, within
one transaction ("this output was staged for intent X a moment ago"), is now done by a
per-transaction dict on the unit of work, which is discarded with it. `claims.py` (`ClaimRegistry`,
`InMemoryClaimRegistry`) is deleted, as are the constructor parameters `claims=` and
`allow_volatile_claims=`, the registry lock and staging, and the publish-after-commit step.

## 2. Files changed in E2.3.2

| File | Change |
|---|---|
| `backend/app/services/verification/integrity.py` | **new**: classifier and fixed labels |
| `backend/app/services/verification/service.py` | `VerificationIntegrityViolation`, `OutputClaimConflict`, `VerificationStateConflict`, `VerificationStateInvalid`; docstring |
| `backend/app/services/verification/sql_store.py` | translation, logging, typed `InvalidStoreValue`; registry removed; per-transaction staging; `persistent = True`; `claims` read from SQL; docstrings |
| `backend/app/services/verification/claims.py` | **deleted** |
| `backend/app/routers/verification.py` | statuses for the four codes |
| `backend/tests/test_integrity_errors.py` | **new**, 35 tests |
| `backend/tests/verification_sql.py` | `make_sql_store` without a registry |
| `backend/tests/test_verification_sql_store.py` | 3 registry-refusal tests replaced (see §6); restart test now expects the persisted claim |
| `backend/tests/test_verification_whole_flow.py` | registry-refusal test replaced; docstrings |
| `docs/architecture/E2_OPERATIONS.md` | §10/§11: claims, refused writes, log line |
| `docs/architecture/E1_VERIFICATION_SERVICE.md` | §12.5 marked superseded |
| `documentation/phase_e2_3_2/*` | baseline audit, this report |

The other entries in `git status` are the E2.3.1 work, unchanged by this phase.

## 3. Error mapping

| SQLite refusal (exact message prefix + extended code) | Typed error | `code` | HTTP | `constraint` label |
|---|---|---|---|---|
| `UNIQUE … verification_output_claims.txid, .output_pool, .output_index` (PRIMARYKEY) | `OutputClaimConflict` (also `OutputAlreadyClaimed`) | `output_already_claimed` | 409 | `verification_output_claims.output` |
| other PK / UNIQUE / unique index of a verification table (`uq_voc_intent`, record PK, attempt PK, `ux_va_running`, operator-request PK, `ux_dv_claim_pointer`, …) | `VerificationStateConflict` | `verification_state_conflict` | 409 | `<table>.primary_key` or `<table>.<index>` |
| named CHECK of a verification table | `VerificationStateInvalid` | `verification_state_invalid` | 500 | the CHECK name, e.g. `ck_dv_state` |
| NOT NULL of a verification column | `VerificationStateInvalid` | same | 500 | `<table>.<column>.not_null` |
| `FOREIGN KEY constraint failed` (immediate or deferred at COMMIT) | `VerificationStateInvalid` | same | 500 | `foreign_key` |
| known verification trigger message (0002, 0003: 13 messages) | `VerificationStateInvalid` | same | 500 | trigger name, e.g. `tg_voc_no_delete` |
| store pre-write validation | `InvalidStoreValue` (`VerificationStateInvalid`, `ValueError`) | same | 500 | `pre_write.<what>` |
| anything else: unknown table/index/check, unknown trigger text, trigger text imitating a UNIQUE message, non-SQLite error | `VerificationIntegrityViolation` | `verification_integrity_violation` | 500 | `unique.unknown`, `check.unknown`, `not_null.unknown`, `unrecognised`, `not_an_sqlite_integrity_error` |
| locked / busy (unchanged) | `VerificationBusy` | `verification_busy` | 503 | — |
| other driver errors (unchanged) | `VerificationStoreUnavailable` | `verification_store_unavailable` | 503 | — |

How the classifier decides:

* Only exact matches against names taken from the SQLAlchemy models, and against the fixed
  trigger messages, are classified. A test pins the trigger table to the messages actually raised
  by the migrations.
* The extended result code must agree with the message family. A trigger whose text imitates
  SQLite's UNIQUE message has code `SQLITE_CONSTRAINT_TRIGGER`, so it is reported as unexpected,
  not as an output claim.
* Integrity errors and operational errors stay separate. Locks are never reclassified.

**Examples.**

* A second intent confirming an already-claimed output, with the store's holder check bypassed
  (a simulated bug):
  * client: `409 {"detail": {"code": "output_already_claimed", "message": "Verification is not available for this intent."}}`
  * log: `verification store refused a write: code=output_already_claimed kind=output_already_claimed constraint=verification_output_claims.output sqlite=SQLITE_CONSTRAINT_PRIMARYKEY`
* An attempt row for an unknown intent:
  * client: `500 {"detail": {"code": "verification_state_invalid", "message": "…"}}`
  * log: `… kind=invalid_state constraint=foreign_key sqlite=SQLITE_CONSTRAINT_FOREIGNKEY`
* A duplicate row in a non-verification table inside a store transaction:
  * client: `500 verification_integrity_violation`
  * kind `unexpected`, label `unique.unknown`; it is never reported as a business conflict.

In the normal flow the service still never reaches the database refusal. It checks the holder
under the write lock, and the second intent goes to `review` with reason `output_already_claimed`,
exactly as before. The typed errors are the backstop for bugs and tampering.

## 4. Registry architecture before and after

| | Before (E2.2 / E2.3.1) | After (E2.3.2) |
|---|---|---|
| Authority for exclusivity | DB table (E2.3.1) **and** an in-memory registry consulted in addition | DB table only (PK, `uq_voc_intent`, triggers), read under `BEGIN IMMEDIATE` |
| Store construction | `claims=` required; refused a non-persistent one unless `allow_volatile_claims=True` (tests only) | `SqlVerificationStore(url, *, busy_timeout_ms, clock)`; passing either old parameter is a `TypeError` |
| `persistent` | False (from the registry) | True |
| Within-transaction staging | registry staging, published after COMMIT under a second lock | dict on the unit of work, discarded with it; no cross-transaction memory, no second lock |
| `store.claims` | registry snapshot (memory) | `SELECT … FROM verification_output_claims` |
| Two store instances | separate registries | share claims through the file (tested with two live instances) |
| Operator acceptance | refused | still refused (`supports_operator_acceptance = False`, E2.3.3) |

**Remaining legitimate in-memory functionality, and why it is kept:**

* `InMemoryVerificationStore` (E1, `persistent = False`) has its own claims dict. It is the
  reference implementation that the shared service tests run against: both the `[memory]` and the
  `[sql]` parametrisation. It is also the only store on which operator acceptance can be exercised
  today. It is test-only: nothing under `app/` constructs it or any verification service, and
  `create_app` leaves `verification_service = None`. Both are asserted by tests.
* The per-transaction staging dict described above. It lives only as long as one transaction.

There is no fallback. If the database is missing, not a database or unmigrated, every transaction
fails closed with `verification_store_unavailable` (or a typed integrity error), and nothing is
accepted in memory. This is tested twice in a row, so the first refusal leaves no state behind.

## 5. Security implications

* **No leakage.** Typed errors carry a kind and a label from a fixed set (`[a-z0-9_.]+`, asserted).
  They never carry the driver message, SQL, parameters, identities or paths. The driver error is
  not chained (`__cause__ is None`, `__suppress_context__`), so even a full traceback of the typed
  error contains none of it (asserted). API bodies are the code plus a fixed message (asserted
  against synthetic "sensitive" marker values, SQL keywords, the database path and the label). As
  defence in depth, a raw driver error that somehow escaped would still give FastAPI's plain
  `Internal Server Error` body (asserted).
* **Fail closed.** The refused transaction is rolled back entirely. `recheck`'s earlier,
  committed "start attempt" transaction leaves an in-flight attempt. That attempt is recovered
  exactly like an interrupted one: the lease expires, then a new attempt runs. It is never left
  confirmed or claimed (tested).
* **No retry.** Integrity errors are raised once; the claim insert runs exactly once (asserted).
* **Smaller trusted surface.** One authority (the database) instead of two, and one lock instead
  of two. No process memory can make a claim look free or taken across transactions.
* **Unchanged.** State-transition rules, the service's checks, the `review` routing for a claimed
  output, and the browser's inability to confirm anything.

## 6. Tests

Existing tests changed (no assertion weakened; each replaced guarantee has a stronger successor):

* `test_volatile_claim_registry_is_refused_by_default` → `test_store_takes_no_claim_registry`:
  the parameters do not exist, and passing one is a `TypeError`.
* `test_store_with_volatile_claims_is_not_persistent_and_refuses_acceptance` →
  `test_store_is_persistent_and_still_refuses_acceptance`.
* `test_nothing_under_app_constructs_the_test_only_registry` →
  `test_no_claim_registry_remains_under_app`: no `claims.py` file, and no
  `ClaimRegistry` / `claims_registry` / `allow_volatile_claims` / import under `app/`.
* `test_non_sqlite_url_is_refused`: same assertion, without the registry argument.
* `test_production_construction_refuses_volatile_claims` →
  `test_store_construction_needs_no_claim_registry`.
* `test_confirm_persists_every_table_and_survives_restart`: previously asserted that claims were
  **lost** after a restart (`== {}`, the E2.2 defect). It now asserts that the claim **survives**.

New tests, all in `tests/test_integrity_errors.py`:

* **Classification of real SQLite refusals:**
  * output PK;
  * `uq_voc_intent`;
  * record PK;
  * `ux_va_running`;
  * CHECK;
  * NOT NULL;
  * FK;
  * the disagreement trigger;
  * the immutability triggers;
  * an unrelated UNIQUE (unexpected);
  * unknown and spoofed trigger text (unexpected);
  * non-integrity errors;
  * the fixed-label format;
  * the trigger table against the migrations.
* **Store:**
  * a bypassed holder check is refused by the database as `OutputClaimConflict`;
  * nothing is written;
  * the claim insert runs once;
  * no chained cause;
  * no traceback or log leakage;
  * the store stays usable and later routes to review;
  * pre-write validation is typed.
* **API:**
  * sanitised bodies for real refusals that carry marker values;
  * a stable status for every new code;
  * an untranslated driver error still gives a plain 500.
* **Operational errors stay operational:**
  * a real lock at `COMMIT` (a reader's SHARED lock) stays `verification_busy`;
  * a real non-integrity driver error during flush stays `verification_store_unavailable`.
* **Registry:**
  * two live store instances share claims;
  * claims survive reconstruction and come from SQL;
  * staging is per-transaction;
  * a missing, invalid or unmigrated database fails closed with no memory fallback;
  * production wires no store, service or registry;
  * the in-memory store stays volatile and test-only.

Results: see §8.

## 7. The 13 skipped tests

They are unchanged and still skipped. All 13 are `[sql]` cases in
`tests/test_verification_service.py`, skipped by `memory_only()` with the reason
"operator acceptance needs persistent atomic output claims (E2.3)". Each one calls
`resolve_review(accept=True)`, which is the E2.3.3 operator-acceptance write path; it was not
implemented here:

* `test_one_output_cannot_confirm_two_intents`
* `test_operator_accepts_review`
* `test_operator_idempotency_key`
* `test_acceptance_with_a_malformed_identity_is_refused` (9 cases)
* `test_acceptance_refused_when_identity_disagrees_with_latest_result`

## 8. Results

**Suites:**

| Check | Result |
|---|---|
| Backend, full suite | **880 passed, 13 skipped** (baseline 845 + 35 new); the only skip reason is the 13 E2.3.3 acceptance tests above |
| Migration, downgrade, schema, claim integrity, `db_admin`, legacy suites | 247 passed |
| Multi-process tests (`-m process`), 5 extra runs | 2/2 passed each time; skew 1.3–5.6 ms, max wait 1652–1767 ms, overlaps 0 |
| Frontend `npm test` / `npm run build` | 6/6 passed; build succeeds (frontend unchanged) |
| `pip check` | no broken requirements |
| `git diff --check`, plus a whitespace scan of the untracked new files | clean |
| Staged files | none |

**Fault injection.** There were 21 mutants, each applied to a scratch copy of `app/`, `migrations/`
and `tests/` (never the repo). Each ran against `test_integrity_errors.py`,
`test_verification_sql_store.py`, `test_verification_api.py` and `test_verification_whole_flow.py`.
**All 21 were caught.**

| Mutant | Failing tests |
|---|---|
| raw `IntegrityError` re-raised | 4 |
| driver error chained (`from exc`) | 1 |
| log line carries the driver text | 1 |
| every UNIQUE is reported as output claimed | 6 |
| an unknown failure is reported as output claimed | 1 |
| the result-code family is ignored (spoofed trigger text) | 1 |
| a foreign key is reported as a state conflict | 2 |
| a CHECK is reported as unexpected | 1 |
| one trigger message is forgotten | 2 |
| a non-SQLite error is classified | 1 |
| the claim insert is retried | 20 |
| router: `verification_state_invalid` status missing | 2 |
| router: message is the error text | 7 |
| pre-write error untyped | 12 |
| per-transaction staging ignored | 1 |
| staging shared between transactions | 3 |
| database holder not consulted | 6 |
| store says not persistent | 3 |
| claims read from memory | 5 |
| registry parameter accepted again | 3 |
| a lock or operational error at flush/`COMMIT` reported as integrity | 2 |

The last mutant **survived the first run**: no test produced an operational error after
`BEGIN IMMEDIATE`. The two operational-error tests in §6 were added for it, and it is now caught.

## 9. Remaining limitations

* **Classification is message-based.** It relies on SQLite's stable message formats and on the
  extended result codes; the two must agree. A future SQLite version that changed the message
  wording would degrade to `unexpected` (fail closed, 500), never to a false business conflict.
* **Trigger messages are listed by hand.** `TRIGGER_MESSAGES` duplicates the trigger text. A test
  pins it to the migrations, so a renamed message fails the suite instead of silently degrading.
* **Two separate 409s for a claimed output.** `output_already_claimed` with HTTP 409 can now
  reach the API from the database backstop. The normal path still returns 200 with state `review`.
  Clients see the same code either way.
* **Interrupted attempts after a refusal.** A refused apply transaction leaves the earlier
  committed in-flight attempt behind. It recovers after the 30 s lease (E2.2 behaviour), not
  immediately.
* **Other persistence paths are untranslated.** Legacy donation and intent writes (the application
  engine) are outside the verification store and are not translated here; they are unchanged and
  still belong to E2.4. They do not use the claims table.
* **Earlier audit limitations L1–L4 are untouched.** These are the lock wait in
  `backup_database`, the VOR FK backstop, process-test margins, and indirect detection of deferred
  `BEGIN`.
* **No cross-path global exclusivity is claimed.** The E2.4 scope is unchanged, and operator
  acceptance is still E2.3.3.

## 10. Safety confirmation

Only temporary synthetic SQLite databases, fake readers and synthetic identifiers were used. No
real wallet, wallet database, seed, private or viewing key, issuer key or other secret was
accessed. There were no network calls and no Zcash transactions. The demo database
(`backend/.data/veilcare.db`) was not opened, read, backed up, modified or adopted; the test
suite's demo-database guard stayed active for every run. The frontend was not changed. Nothing was
staged, committed, pushed or deployed.

---

## Addendum — 2026-12-13, post-audit remediation of L1–L4

The report above is kept as written for the audited implementation. The independent audit
(`E2_3_2_FINAL_AUDIT.md`, APPROVED WITH LIMITATIONS) found four low issues, since remediated. Two
statements above are corrected by that work:

| Statement above | Correction |
|---|---|
| §5: "the driver error is not chained (`__cause__ is None`, `__suppress_context__`)" | It was still reachable through `__context__` (L1). Since the remediation, translated errors carry neither `__cause__` nor `__context__`. |
| §3 and §5: labels are `[a-z0-9_.]+` | Four pre-write labels contained `/` or `-` (L2). All labels are now normalised, and the base class enforces the format at runtime. |

Also added:

* a runtime persistence guard (L3, error code `verification_store_not_persistent`, 503);
* corrected architecture docs (L4).

Details, test results and mutants: `E2_3_2_POST_AUDIT_REMEDIATION.md`.

## Resumption addendum — 2026-12-14

The RL1/RL2 fixes referenced in `E2_3_2_POST_AUDIT_REMEDIATION.md` were checked against the
working tree rather than assumed complete from that report. Focused mutation checks and refreshed
test results are recorded in `E2_3_2_FINAL_RL_REMEDIATION.md`. The separate final audit is
recorded in `E2_3_2_RESUMED_FINAL_AUDIT.md`.

* RL1: the transaction is a class-based context manager and clears its raw exception and traceback
  arguments before raising the typed error. Weak-reference and traceback-frame tests cover eight
  real driver-error origins, including the production `recheck` read path.
* RL2: all `InvalidStoreValue` construction now passes through `_fail` and `pre_write_label`.
  Tests assert the three repaired labels and enforce this construction path across `app/`.
* Fresh results: backend non-process suite, **920 passed, 13 skipped, 2 deselected**; process suite,
  **2 passed**; frontend, **6 passed** and production build succeeded; `pip check` clean.
* The earlier 21-mutant and 16-mutant sets remain historical results from the prior reports; their
  scratch copies were not present in this resumed workspace. The two missing RL-focused mutation
  checks were run here on isolated scratch copies and both were caught. No mutation run remains
  outstanding in the available evidence.
