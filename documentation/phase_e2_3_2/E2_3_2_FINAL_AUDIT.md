# VEILCARE E2.3.2: Final independent read-only audit

Audit date: 2026-12-13. Scope: the uncommitted E2.3.2 changes (typed integrity errors and removal
of the volatile claim registry), on top of the uncommitted E2.3.1 work and HEAD `14da52c`.

This was a read-only audit:

* No application code, tests or existing documentation were changed. This report is the only file
  the audit added to the repository.
* All probes and mutants ran from the session scratchpad, on scratch copies and temporary synthetic
  SQLite databases.

Evidence labels: **[S]** source inspection · **[T]** executable test or probe · **[I]** inference.

## 1. Verdict

**APPROVED WITH LIMITATIONS**

Every claim in the implementation report was reproduced:

| Claim | Result |
|---|---|
| Test results | 880 passed, 13 skipped |
| Fault injection | 21/21 mutants caught |
| Registry | removed |
| Claim authority | SQL claims are the sole authority |
| Error typing | raw `IntegrityError` translated into typed errors |
| Git | nothing staged or committed |

No critical, high or medium findings. The low findings concern:

* defence-in-depth around exception context;
* label-format accuracy;
* a pre-existing lack of a runtime persistence gate;
* stale present-tense wording in one superseded doc section.

## 2. Findings

### Critical
None.

### High
None.

### Medium
None.

### Low

**L1. The raw driver error stays reachable through `__context__`.** [T] [S]

* `raise error from None` sets `__cause__ = None` and `__suppress_context__ = True`.
* `__context__` still references the SQLAlchemy `IntegrityError`.
* Probe P3: for a foreign-key refusal and an unexpected duplicate insert whose parameters carried
  synthetic marker values, `str(err.__context__)` contained the SQL (`INSERT …`), the marker
  intent id and the marker txid.
* It is not exposed today:
  * API bodies contain no marker;
  * `traceback.format_exception(err)` contains no marker;
  * the store's refusal log lines contain no marker (all asserted or probed).
* An error-reporting tool, or a future handler that walks `__context__` without honouring
  `__suppress_context__`, or that captures frame locals (`exc`), would see it.
* The implementation report's wording "the driver error is not chained" is therefore only
  partially accurate: it is not shown, but it is still attached.
* Recommendation: raise the typed error after leaving the `except` block, or set
  `error.__context__ = None`, and assert `__context__ is None` in the test.

**L2. Some pre-write labels do not match the documented label format.** [S]

* The report and the docstrings say labels are `[a-z0-9_.]+`.
* Four `InvalidStoreValue` labels contain `/` or `-`:
  * `pre_write.attempt_finished/outcome_pair`
  * `pre_write.in-flight_attempt_id`
  * `pre_write.in-flight_pair`
  * `pre_write.verifier_result_status/retry`
* All labels are fixed literals or attribute names. None carries a value, so there is no leakage.
* The label-format test checks only one pre-write case.

**L3. No runtime gate keeps a non-persistent store out of production.** [S] Pre-existing.

* `VerificationService` accepts any store and never reads `store.persistent`; nothing under `app/`
  reads it.
* `InMemoryVerificationStore` sets `persistent = False` but `supports_operator_acceptance = True`.
* Isolation therefore rests on two things:
  * no production wiring: `create_app` sets `verification_service = None` [T];
  * a source-scan test.
* That test is heuristic. It skips lines containing backticks or starting with quotes, and it
  picks the first file with a given basename. The only duplicate basename under `app/` is
  `__init__.py`, so the scan is currently correct [T].
* Recommendation (E2.3.3 or E2.4, when a service is wired): the service should refuse
  `persistent is not True` stores outside tests.

**L4. Stale present-tense statements in a superseded doc section.** [S]

* `docs/architecture/E1_VERIFICATION_SERVICE.md` §12.5 has a correct "Superseded (E2.3.1/E2.3.2)"
  note at the top.
* Only the first following bullet is prefixed "(E2.2)". Later bullets still say, in the present
  tense, that "Production construction is blocked … unless `allow_volatile_claims=True`" and that
  no code path "can reach the volatile registry".
* §12.7 item 1 still says "replacing the in-memory registry".
* `E2_OPERATIONS.md` is correct.

### Informational

* **I1.** Classification uses `sqlite_errorname` when present. When it is absent (a hand-built
  `sqlite3.IntegrityError`, or a driver without the attribute), the result-code check is
  permissive (`family == ""`). Probe P4: a hand-built exception with the claims-table UNIQUE text
  classifies as `OutputClaimConflict`. CPython ≥ 3.11 sets `sqlite_errorname` on every real
  SQLite error (Python 3.15 here), so this is not reachable from the real driver. [T] [I]
* **I2.** A persistent bug leaves one in-flight attempt per lease interval. Probe P5: with the
  holder check kept bypassed, each lease-expiry retry is refused again (`OutputClaimConflict`).
  Each leaves one unfinished, later superseded attempt (4 such rows after 3 retries). Growth is
  bounded by the 30 s lease per intent, and ownership is never duplicated. [T]
* **I3.** Two survivors among the 9 extra audit mutants are equivalent or near-equivalent (§9).
  X3 shows that the explicit rollback is redundant with the pool's reset-on-return. [T] [I]
* **I4.** Mutant names in the original runner overstate two cases. [S]
  * "claims read from memory" actually makes `claims` always empty.
  * "claim insert retried" duplicates the insert in every flush; it is not a retry after a
    refusal. Genuine retry-after-refusal mutants (X1 store-level, X2 service-level) were added in
    this audit and are caught.
* **I5.** "store says not persistent" is caught only by flag assertions, because no code consumes
  `persistent` (see L3). [S]
* **I6.** The 409 for `verification_state_conflict` signals a client-side conflict, but every
  reachable cause is a server bug. A 500 may be more honest. This is a policy choice, not a defect.
  [I]

## 3. Integrity error classification

| # | Requirement | Result |
|---|---|---|
| 1 | Expected failures map correctly | **Pass** [T]. Real SQLite refusals map as tabled in the report: output PK → `OutputClaimConflict`; `uq_voc_intent`, record PK, `ux_va_running` → `VerificationStateConflict`; named CHECK, NOT NULL, immediate FK, the 13 known triggers → `VerificationStateInvalid`. **Deferred FK at COMMIT** (probe P1, `PRAGMA defer_foreign_keys`): `VerificationStateInvalid`/`foreign_key`, `SQLITE_CONSTRAINT_FOREIGNKEY`, zero rows left. |
| 2 | Unexpected failures cannot become `OutputClaimConflict` | **Pass** [S] [T]. Only the exact claims-PK column list, from model metadata, maps to it. Unrelated tables, unknown checks and unknown or spoofed trigger text give the unexpected kind. Mutants for "every UNIQUE", "unknown → claimed" and "PK labelled conflict" are caught. Caveat I1. |
| 3 | Result codes and messages checked consistently | **Pass** [S] [T]. Every branch requires the family to agree with the message prefix (or be absent, I1). The spoofed-text test uses a real `SQLITE_CONSTRAINT_TRIGGER`. Mutant X5 (trigger branch ignores the code) survives as near-equivalent: SQLite emits those texts only through `RAISE`. |
| 4 | Unknown or changed messages fail closed | **Pass** [S] [T]. They give `verification_integrity_violation` (500). A test pins `TRIGGER_MESSAGES` to the `RAISE(ABORT …)` texts of 0002 and the 0003 trigger tuple, so a renamed message fails the suite. |
| 5 | INSERT / UPDATE / DELETE / flush / COMMIT / rollback | **Pass** [S] [T]. One `except IntegrityError` wraps the yield, `flush()` and `commit()`. DELETE and UPDATE (immutability triggers), INSERT (PK, FK, CHECK), and COMMIT (deferred FK) were all exercised. Rollback failures are swallowed by `_rollback_quietly`, and `conn.close()` then resets the connection. |
| 6 | No partial claim state | **Pass** [T]. Whole-table snapshots are equal before and after the refused apply transaction, the claim count is unchanged, and `check_invariants` holds. The process crash test (E2.3.1) still passes. |
| 7 | No raw text to API clients | **Pass** [T]. See §6. |
| 8 | Chaining does not expose details publicly | **Pass for public responses** [T]. Caveat L1 (context still attached). |
| 9 | Logging is clean | **Pass** [T]. P3 captured every logger at DEBUG during refusals. The store's lines contain only code, kind, label and SQLite code name; no marker path, txid, intent id, SQL or driver message. (Text matches on "SQL" were only `SQLITE_CONSTRAINT_*` names and Alembic's "SQLiteImpl".) |
| 10 | Operational and lock errors stay distinct | **Pass** [S] [T]. `IntegrityError` is caught before `DBAPIDatabaseError`; locks map to `verification_busy` and other driver errors to `verification_store_unavailable`. |

**The two tests added after the survivor** use real production code paths:

* **`test_lock_at_commit_is_busy_not_an_integrity_failure`** [S] [T]
  * It uses a real reader connection holding SHARED, in a rollback-journal database (asserted).
  * The real store runs `BEGIN IMMEDIATE`, which succeeds, and then a real `COMMIT` fails with a
    real `database is locked`. No exception is mocked.
  * Probe P2 repeated this through the real service, `recheck` with a verification write.
    Instrumentation showed flush completed, then `VerificationBusy` was raised at COMMIT of the
    start transaction. The reader was never called and nothing was written.
  * Limitation: the test's own write is DDL through `st._conn`, not a verification row. P2 covers
    the verification-write case.
* **`test_non_integrity_driver_error_during_flush_is_store_unavailable`** [S]
  * `flush` is monkeypatched only to append one real statement against a missing table after the
    real flush. The `OperationalError` is genuine and goes through the production handler.
  * Both tests fail under the "lock reported as integrity" mutant, for the intended reason [T].

## 4. Registry removal

| # | Requirement | Result |
|---|---|---|
| 1 | No in-memory production claim authority | **Pass** [S] [T]. `claims.py` is deleted, with no stale `.pyc`. No `ClaimRegistry`, `InMemoryClaimRegistry`, `allow_volatile_claims`, `claims_registry`, registry `session()`/`publish()` or `from .claims` remains under `app/`. Remaining hits are tests asserting absence and historical docs. `claims=` matches only the unrelated SD-JWT identity code and a negative test. The only claim memory is `SqlUnitOfWork._staged`, created per unit of work. |
| 2 | Authoritative across reconstruction | **Pass** [T]. A fresh store reads the claim from SQL, refuses another intent and accepts the holder (test plus P5/P6). |
| 3 | Two instances cannot both claim | **Pass** [T]. In-process (two live instances) and interleaved: probe P6 started instance A's attempt, then B confirmed I2 while A's reader ran; A then routed to `review`, leaving one claim. Cross-process: the E2.3.1 process tests (§8). DB PK and triggers are the backstop. |
| 4 | No silent memory fallback | **Pass** [T]. A missing directory, a non-database file or an unmigrated file fails closed, twice in a row. Staging is discarded on rollback and with each unit of work. |
| 5 | In-memory store cannot be used in production by accident | **Pass by wiring, not by gate** [S]. See L3. |
| 6 | No stale imports, shims or dead code | **Pass** [S]. No compatibility parameters remain; passing `claims=` or `allow_volatile_claims=` is a `TypeError` (tested). `persistent = True` is unused by app code (I5). |

**Test-only versus production.** `InMemoryVerificationStore` remains the E1 reference store for
the shared service tests, and for acceptance tests only on the memory parametrisation. No
production path constructs it, and it is volatile by design.

## 5. Transaction and recovery analysis

* **Two-transaction `recheck`** [S] [T].
  * Transaction 1 starts the attempt (in-flight pointer) and commits.
  * The reader runs outside any transaction.
  * Transaction 2 applies the result.
  * An integrity refusal in transaction 2 rolls back only transaction 2. The committed in-flight
    attempt remains.
* **Lease** [S] [T].
  * `attempt_lease = 30 s` (`service.py:59`), and `_gate` returns `in_progress` inside the lease.
  * After expiry a new attempt starts, and the stuck one is superseded and never finished (P5;
    E2.2 crash test).
  * Documented behaviour is correct.
* **No duplicate ownership through recovery** [T] [I].
  * Every new attempt re-reads the holder under `BEGIN IMMEDIATE`, and the DB refuses any second
    claim regardless.
  * P5 showed repeated refusals while the bug persisted, then `review` once fixed, with exactly
    one claim throughout.
* **Retry** [S] [T].
  * The store and the service contain no retry of integrity errors.
  * Extra mutants X1 (store re-flush and commit after a refusal) and X2 (service re-runs `recheck`)
    are both caught.
  * The claim insert executes exactly once per refused call (asserted).
* **Restart and reconstruction** [T]. Covered by the whole-flow restart tests, P5 and P6.
* Passing unit tests were not taken as proof of atomicity. In addition:
  * the deferred-FK-at-COMMIT probe;
  * the SHARED-lock COMMIT probe;
  * snapshot equality;
  * E2.3.1's OS-process crash test (`crash_after_claim_insert`), which passes.

## 6. API leakage

Each error was raised from a real store failure where possible (synthetic marker database path
`…/MARKERPATHzq9/v.db`, marker txid and intent id as bound parameters) and passed through the
real router (probe P3) [T].

| Error | Source | HTTP | Body |
|---|---|---|---|
| `OutputClaimConflict` | typed | 409 | `{"detail":{"code":"output_already_claimed","message":"Verification is not available for this intent."}}` |
| `VerificationStateConflict` | typed | 409 | `verification_state_conflict`, same message |
| `VerificationStateInvalid` | real FK refusal, and real NOT NULL | 500 | `verification_state_invalid`, same message |
| `VerificationIntegrityViolation` | real duplicate insert in a non-verification table | 500 | `verification_integrity_violation`, same message |
| `VerificationBusy` | real `BEGIN IMMEDIATE` blocker | 503 | `verification_busy`, same message |
| `VerificationStoreUnavailable` | real missing directory (marker path) | 503 | `verification_store_unavailable`, same message |

* No body contained the marker path, txid, intent id, SQL keywords, "sqlite", "constraint",
  "parameters" or the temp directory.
* The typed errors' `str()` contains only the kind and the label.
* `app = FastAPI(...)` runs without `debug`, so an unhandled exception gives the plain
  `Internal Server Error` (tested) [S] [T].
* The only consumer of the verification service is the `recheck` endpoint [S].

## 7. The 13 skipped tests

All 13 are `[sql]` parametrisations in `tests/test_verification_service.py`, skipped by
`memory_only()` (line 113) with the reason "operator acceptance needs persistent atomic output
claims (E2.3)" [T]:

* `test_one_output_cannot_confirm_two_intents`
* `test_operator_accepts_review`
* `test_operator_idempotency_key`
* `test_acceptance_with_a_malformed_identity_is_refused` (9 cases)
* `test_acceptance_refused_when_identity_disagrees_with_latest_result`

Each calls `resolve_review(accept=True)`. The SQL store still has `supports_operator_acceptance =
False` and contains no acceptance write path (no `verification_operator_acceptances` writes in
`sql_store.py`) [S]. They are correctly deferred to E2.3.3.

## 8. Test results (independently run)

| Suite | Result |
|---|---|
| Full backend (`pytest -q`) | **880 passed, 13 skipped** (195 s) |
| Migration, schema, claim integrity, `db_admin`, legacy, SQL store, whole flow, integrity errors, service, API (`-m "not process"`) | 659 passed, 13 skipped |
| Multi-process (`-m process`), 3 runs | 2/2 each; skew 0.4–3.1 ms, max wait 1655–1741 ms, overlaps 0 |
| Frontend `npm test` / `npm run build` | 6/6; build succeeds |
| `pip check` | no broken requirements |
| `git diff --check` | clean |
| Audit probes P1–P6 | all ran; results quoted above |

## 9. Mutation testing

* **Original 21 (implementation runner), re-run independently: 21/21 caught.**
  * Per-mutant failing counts match the report.
  * The failing tests are the intended ones. For example, "staging ignored" fails only the
    per-transaction staging test; "lock reported as integrity" fails exactly the two new
    operational-error tests; "router: message is the error text" fails the sanitisation and
    status tests.
  * Naming caveats: I4.
* **Extra audit mutants: 9, of which 7 were caught.**

| Mutant | Result |
|---|---|
| X1 store re-runs flush+commit after a refusal | caught (insert count) |
| X2 service retries `recheck` on an integrity error | caught |
| X3 explicit rollback removed on refusal | **survived**. Equivalent: SQLAlchemy's pool resets (rolls back) on `close()`; fail-closed is preserved [I] |
| X4 `raise error` (implicit context shown) | caught |
| X5 trigger branch ignores the result code | **survived**. Near-equivalent: SQLite produces those messages only through `RAISE`, which is always `SQLITE_CONSTRAINT_TRIGGER` [I] |
| X6 claims PK labelled state conflict | caught |
| X7 refusal not logged | caught |
| X8 `OutputClaimConflict` not an `OutputAlreadyClaimed` | caught |
| X9 deferred-FK refusal reported unexpected | caught |

Neither survivor is a genuine coverage gap for behaviour. X3 shows a redundant safety step that
no test pins.

## 10. Remaining limitations and recommended follow-up

1. L1: clear or avoid `__context__` on translated errors and assert it (small; before any
   error-reporting integration).
2. L2: normalise pre-write labels to `[a-z0-9_.]+`, or correct the documented format, and test
   every label.
3. L3: add a runtime persistence gate when a service is wired (E2.3.3/E2.4).
4. L4: mark the remaining E1 §12.5 and §12.7 bullets as historical.
5. Carried over and unchanged:
   * E2.3.1 audit L1–L4: backup lock wait, VOR FK backstop, process-test margins, indirect
     deferred-`BEGIN` detection;
   * legacy writes untranslated (E2.4);
   * no cross-path exclusivity claimed;
   * operator acceptance in E2.3.3.

## 11. Git status (exact, at the end of the audit)

```
 M backend/app/db_admin.py
 M backend/app/migrations.py
 M backend/app/models.py
 M backend/app/routers/verification.py
 D backend/app/services/verification/claims.py
 M backend/app/services/verification/service.py
 M backend/app/services/verification/sql_store.py
 M backend/pytest.ini
 M backend/tests/test_db_admin_e22.py
 M backend/tests/test_legacy_expiry.py
 M backend/tests/test_migrations.py
 M backend/tests/test_verification_sql_store.py
 M backend/tests/test_verification_whole_flow.py
 M backend/tests/verification_sql.py
 M docs/architecture/E1_VERIFICATION_SERVICE.md
 M docs/architecture/E2_OPERATIONS.md
?? backend/app/services/verification/integrity.py
?? backend/migrations/versions/0003_output_claims.py
?? backend/tests/claims_process_workers.py
?? backend/tests/test_claim_integrity.py
?? backend/tests/test_integrity_errors.py
?? backend/tests/test_output_claims_processes.py
?? backend/tests/test_output_claims_schema.py
?? documentation/
```

* Staged files: 0.
* HEAD: `14da52ca2d7e4141f71c69f4e8773588091a8bb8` (E2.2). Nothing was committed or pushed.
* Untracked `documentation/` now also contains this report.

**Baseline ordering** [S] [I]. Git history cannot show it, because the files are untracked or
uncommitted. Filesystem times (+0500) show:

* `BASELINE_AUDIT.md` created 12:14:49;
* the first E2.3.2 application edits after it: `service.py` 12:15:01, `integrity.py` created
  12:15:40, `sql_store.py` 12:16:36, router 12:16:46.

**E2.3.1 intact** [S] [T]. The E2.3.1 files (migration 0003, models, `migrations.py`, `db_admin`,
the E2.3.1 tests) were last modified 11:17–11:33, before E2.3.2 began. Their suites, including the
frozen-DDL hashes, pass. No E2.3.3 (acceptance writes) or E2.4 (legacy engine) code is present
[S].

## 12. Safety confirmation

* Only temporary synthetic SQLite databases, fake readers, synthetic identifiers and scratch copies
  of the source were used.
* No issuer keys, secrets, wallets, wallet databases, seeds, private or viewing keys were accessed.
* There were no network connections to Zcash or anything else, and no transactions were created or
  broadcast.
* The demo database was not opened, inspected, backed up, modified or adopted by the audit.
* The test suite's own pre-existing demo-database guard (`tests/conftest.py`) reads that file's
  bytes to compare its fingerprint before and after each run, never through SQLite. It reported no
  change.
* Disclosure: one audit shell command created a copy of the probe script at
  `backend/tests/_audit_probe_tmp.py` and deleted it in the same command, without running it. No
  such file remains, and git status is unchanged by it.
* No application code, tests or existing docs were modified. Nothing was staged, committed, pushed
  or deployed. E2.3.3 and E2.4 were not started.

---

## Addendum — 2026-12-13, remediation of L1–L4 (written after this audit)

The audit above is unchanged. All four low findings were remediated in an authorised, narrowly
scoped follow-up:

| Finding | Resolution |
|---|---|
| L1 | Translated errors are raised by `_raise_translated`: no `__cause__`, no `__context__`, nothing reachable through the chain |
| L2 | `pre_write_label` normalises all labels, and the base class replaces any non-conforming label |
| L3 | `require_durable_store` runs at service construction and before every write path |
| L4 | `E1_VERIFICATION_SERVICE.md` §9, §12.5 and §12.7 now separate current, test-only, deferred and historical behaviour |

This addendum records the remediation; it is not a re-audit. See
`E2_3_2_POST_AUDIT_REMEDIATION.md`.
