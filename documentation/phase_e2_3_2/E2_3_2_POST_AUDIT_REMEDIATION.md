# VEILCARE E2.3.2: Post-audit remediation of L1–L4

Date: 2026-12-13.

Scope: the four low findings of `E2_3_2_FINAL_AUDIT.md` (verdict APPROVED WITH LIMITATIONS), and
nothing else. No E2.3.3 or E2.4 work. Nothing was staged, committed or pushed.

## 1. Findings and resolutions

### L1: the raw driver exception was retained in `__context__`

**Investigation (Python 3.15.2, executed).** Three ways of raising the typed error were tried, for
a driver error raised during flush or commit and for one raised in the caller's `with` body.

| Strategy | flush / commit | `with` body |
|---|---|---|
| `raise typed from None` (before) | `__context__` = raw, suppressed | `__context__` = raw, suppressed |
| raise after leaving the handler | clean | `__context__` = raw and **shown** in the traceback (the caller is still handling the raw error) |
| raise, clear `__cause__` and `__context__`, re-raise with bare `raise` | clean | clean |

A bare `raise` (re-raise) never records a context. Assigning `__cause__ = None` also sets
`__suppress_context__`.

**Resolution.** In `sql_store.py`:

* Each driver error is handled inside its `except` block: rollback, classification, then the log
  line with fixed identifiers. The result is kept as a typed error.
* After the handler, the typed error is raised by `_raise_translated`: raise, clear both links,
  bare re-raise.
* This applies to every translation in `SqlVerificationStore.transaction()`: connect, `BEGIN
  IMMEDIATE`, the body, flush, and `COMMIT`.
* Rollback behaviour, the typed hierarchy, classification and logging are unchanged.

### L2: pre-write label format

**Investigation.** Every `what` argument of `_fail`, `_check_id`, `_check_aware`, `_check_int` and
`_check_identity` is a string literal, or one of the field names of a single loop. There are 40+
labels. Four of them produced `/` or `-`.

**Resolution.**

* `pre_write_label(what)` lower-cases the text and turns every run of characters outside
  `[a-z0-9]` into one `_`. For example, `in-flight pair` becomes `in_flight_pair` and
  `verifier result status/retry` becomes `verifier_result_status_retry`.
* `VerificationIntegrityViolation.__init__` enforces `LABEL_FORMAT = [a-z0-9_.]+` at runtime. Any
  non-conforming label is replaced by `nonconforming_label`, so free text can never become a label.
* Error semantics, classes and codes are unchanged.

### L3: runtime persistence guard

**Capability model investigated.**

* `persistent`: SQL store True; in-memory store False. Before this fix it was read by nothing.
* `supports_operator_acceptance`: SQL store False (E2.3.3); in-memory store True. It is read by
  `resolve_review`.
* `VerificationService` accepted any store.
* 6 test sites construct a service on `InMemoryVerificationStore` directly (two more go through the
  `env` fixture and the API `inject` helper).

**Resolution.** This is the narrowest explicit guard that works; no capability framework was added.

* `require_durable_store(store)` in `service.py` accepts a store only if
  `store.persistent is True` (the SQL store), or `store.test_only is True`.
* Anything else raises `VerificationStoreNotPersistent`:
  * code `verification_store_not_persistent`;
  * a subclass of `VerificationStoreUnavailable`;
  * empty message;
  * HTTP 503.
  This includes a missing attribute, or a merely truthy one such as `"yes"` or `1`.
* The guard runs in `VerificationService.__init__`, and again at the start of `recheck`,
  `expire_if_due` and `resolve_review`, right after the enabled check. It runs before the intent
  source, the reader or the store is touched, so a store swapped in later is refused too.
* `InMemoryVerificationStore` has a new dataclass field, `test_only: bool = False`. Tests pass
  `test_only=True` explicitly. A test asserts that no `app/` module passes or assigns `test_only`.
* There is no fallback. The SQL store passes the guard, and on its own failures it still fails
  closed with `verification_store_unavailable`.
* This is not E2.3.3. The SQL store still refuses acceptance (`output_claims_unavailable`), which
  is tested.

**Trust boundary.**

* The guard stops *accidental* wiring of a volatile store.
* It does not defend against code that deliberately constructs `test_only=True` or forges
  `persistent = True`. Code review and the AST test cover that.
* Documented in `E2_OPERATIONS.md` §11.

### L4: stale documentation

`docs/architecture/E1_VERIFICATION_SERVICE.md`:

* §9: "claims are still volatile" now reads as history.
* §12.5 is rewritten into four labelled parts:
  * **Current**: persistent SQL output claims;
  * **Test-only**: the in-memory reference store and its opt-in;
  * **Deferred to E2.3.3**: operator acceptance;
  * **Historical (E2.2, superseded)**, in the past tense.
* §12.7 has a dated status note, and the original list is kept.

`docs/architecture/E2_OPERATIONS.md` §11 documents the guard and its trust boundary, and records
that translated errors keep no driver reference.

The phase reports were not rewritten. `BASELINE_AUDIT.md`, `E2_3_2_IMPLEMENTATION_REPORT.md` and
`E2_3_2_FINAL_AUDIT.md` each gained a dated addendum.

## 2. Files changed in this remediation

| File | Change |
|---|---|
| `backend/app/services/verification/sql_store.py` | `_raise_translated`; translation moved out of handlers; `pre_write_label`; `NoReturn` / `VerificationError` imports; docstring |
| `backend/app/services/verification/service.py` | `LABEL_FORMAT` and runtime label check; `VerificationStoreNotPersistent`; `require_durable_store`, called in `__init__` and the three write paths; `import re` |
| `backend/app/services/verification/store.py` | `test_only` field; comment |
| `backend/app/routers/verification.py` | `verification_store_not_persistent` → 503 |
| `backend/tests/test_integrity_errors.py` | the bypass test also asserts `__context__ is None`; sections 6–8 add 29 test cases |
| `backend/tests/test_verification_service.py`, `test_verification_api.py`, `test_verification_intents.py` | the test sites that build a service on the in-memory store pass `test_only=True` (no assertion changed) |
| `docs/architecture/E1_VERIFICATION_SERVICE.md`, `docs/architecture/E2_OPERATIONS.md` | L4, L3 trust boundary, L1 note |
| `documentation/phase_e2_3_2/BASELINE_AUDIT.md`, `E2_3_2_IMPLEMENTATION_REPORT.md`, `E2_3_2_FINAL_AUDIT.md` | dated addenda only |
| `documentation/phase_e2_3_2/E2_3_2_POST_AUDIT_REMEDIATION.md` | this report |

## 3. Before and after

| | Before | After |
|---|---|---|
| Translated error chain | `__cause__` None; `__context__` = raw `IntegrityError` / `OperationalError` (SQL, parameters); suppressed only | `__cause__` None, `__context__` None, `__suppress_context__` True; chain = the error itself |
| Where the typed error is raised | inside the driver's `except` block | after the handler, through `_raise_translated` |
| Pre-write labels | `what.replace(" ", "_")`; 4 non-conforming | `pre_write_label`; all conform; runtime enforcement in the base class |
| Store accepted by the service | anything | `persistent is True`, or `test_only is True`; checked at construction and on every write path |
| In-memory store in a service | implicit | explicit `InMemoryVerificationStore(test_only=True)` |
| `persistent` flag | declared, read by nothing | read by the guard |

## 4. Exception-chain verification

`test_translated_errors_keep_no_driver_exception` uses six REAL driver failures. Their SQL text and
bound parameters carry synthetic markers (`MARKERSQLzq9`, the marker intent id, the marker txid,
and the marker in the database path):

* `integrity_in_body`: duplicate primary key inside the caller's `with` body;
* `integrity_in_flush`: foreign key in the store's flush step;
* `integrity_at_commit`: deferred foreign key at `COMMIT`;
* `operational_in_body`: missing table;
* `busy_at_begin`: a lock held at `BEGIN IMMEDIATE`;
* `unavailable_at_connect`: a missing directory named with the marker.

Each case asserts that:

* `__cause__ is None`, `__context__ is None` and `__suppress_context__`;
* walking `__cause__`/`__context__` reaches only the error itself;
* `traceback.format_exception`, `repr` and `str` contain no marker, `INSERT`, `SELECT`, `[SQL`,
  `parameters`, `sqlite3` or `sqlalchemy.exc`;
* the real API returns exactly `{"code": …, "message": "Verification is not available for this
  intent."}`, with no marker.

`test_a_rollback_still_happens_for_every_translated_refusal` confirms that nothing from the three
integrity origins was written.

## 5. Runtime persistence guard behaviour

| Store | Construction | Write paths |
|---|---|---|
| `SqlVerificationStore` | accepted | accepted; acceptance still `output_claims_unavailable` |
| `InMemoryVerificationStore(test_only=True)` | accepted (tests) | accepted |
| `InMemoryVerificationStore()` / `test_only=False` | `verification_store_not_persistent` | — |
| missing attributes, `persistent="yes"`, `1` or `None`, `test_only="yes"` or `1` | refused | — |
| a valid store swapped for a non-durable one later | — | `recheck`, `expire_if_due`, accept and decline are all refused; reader not called, store untouched |
| the test store losing its opt-in while in review | — | acceptance refused; record, claims, audit and idempotency unchanged |
| through the API | — | `503 {"code": "verification_store_not_persistent", "message": "Verification is not available for this intent."}` |

## 6. Test results

| Check | Result |
|---|---|
| Full backend suite | **909 passed, 13 skipped**: 880 before, plus 29 new cases. The only skip reason is the 13 E2.3.3 acceptance tests |
| Integrity errors, SQL store, whole flow, claim integrity, migrations and downgrade, 0003 schema, `db_admin`, legacy (`-m "not process"`) | 370 passed |
| Verification service, API, intents, integrity, SQL store, whole flow, `db_admin` (after the L3 test-site updates) | 487 passed, 13 skipped |
| `test_integrity_errors.py` alone | 64 passed |
| Multi-process (`-m process`), 3 runs | 2/2 each time; skew 0.7–6.4 ms; max wait 1639–1881 ms; overlaps 0 |
| Frontend `npm test` / `npm run build` | 6/6; build succeeds (frontend unchanged) |
| `pip check` | clean |
| `git diff --check`, plus a whitespace scan of the untracked new files | clean |

## 7. Mutation results

**Remediation mutants: 16 run, 14 caught.** All were applied to scratch copies and run against
`test_integrity_errors`, `test_verification_service`, `test_verification_api`,
`test_verification_sql_store` and `test_verification_whole_flow`.

| Mutant | Result |
|---|---|
| R1 back to `raise … from None` | caught (2) |
| R2 raise after the handler without clearing | caught (7) |
| R3 only `__cause__` cleared | caught (2) |
| R4 integrity error raised inside its handler | caught (4) |
| R5 connect failure `raise … from None` | caught (1) |
| R6 rollback dropped on refusal | **survived**: equivalent |
| R7 old label normalisation | caught (2) |
| R8 runtime label check removed | caught (6) |
| R9 guard removed at construction | caught (8) |
| R10 guard removed from `recheck` | caught (2) |
| R11 guard removed from `expire_if_due` | caught (1) |
| R12 guard removed from `resolve_review` | caught (2) |
| R13 guard accepts truthy declarations | caught (4) |
| R14 in-memory store opted in by default | caught (2) |
| R15 router status entry removed | **survived**: equivalent |
| R16 guard raises a plain `ValueError` | caught (11) |

**Why the two survivors are equivalent:**

* **R6.** `conn.close()` in the `finally` returns the connection to SQLAlchemy's pool, which rolls
  back on return. The refused transaction is undone either way. This is the same as audit mutant X3.
  The explicit rollback is kept as the clearer, pool-independent statement.
* **R15.** The router maps any unlisted code to 503, the status the entry declares. The entry
  documents the status; it does not change it.

**Original 21 mutants: 21/21 caught.** Four of them had anchored on text that L1 replaced (`raise
error from None`, the old log and lock lines). They were re-anchored to the equivalent new lines,
with the same defect injected, in `scratchpad/rem/orig21_v2.py`; the other 17 are unchanged.
"Store says not persistent" now fails 32 tests instead of 3, because the guard consumes the flag
(audit I5).

## 8. Remaining limitations

* **L1 residue in the `with`-body case only.** When a caller itself executes raw SQL inside
  `with store.transaction()`, contextlib's `__exit__` frame (`value` parameter) still holds the
  raw exception while it is handled. That frame appears in the typed error's traceback, so a tool
  that captures **frame locals** could see it. The exception chain is clean.
  * No production path does this: the service runs no SQL in the body. Production integrity errors
    arise in flush or commit, after the body has exited normally, where `__exit__` receives `None`.
* **The guard's trust boundary.** See §1 L3: deliberate misuse of `test_only=True` or a forged
  `persistent` is not prevented at runtime.
* **Carried over unchanged:**
  * audit I1: classification is permissive when `sqlite_errorname` is absent, which is unreachable
    with CPython ≥ 3.11;
  * audit I2: a persistent bug leaves one superseded attempt per lease interval;
  * audit I6: 409 for state conflicts;
  * E2.3.1 L1–L4;
  * legacy writes untranslated (E2.4);
  * no cross-path exclusivity claimed;
  * operator acceptance on the SQL store in E2.3.3.

## 9. Git status

At the end of this remediation:

```
 M backend/app/db_admin.py
 M backend/app/migrations.py
 M backend/app/models.py
 M backend/app/routers/verification.py
 D backend/app/services/verification/claims.py
 M backend/app/services/verification/service.py
 M backend/app/services/verification/sql_store.py
 M backend/app/services/verification/store.py
 M backend/pytest.ini
 M backend/tests/test_db_admin_e22.py
 M backend/tests/test_legacy_expiry.py
 M backend/tests/test_migrations.py
 M backend/tests/test_verification_api.py
 M backend/tests/test_verification_intents.py
 M backend/tests/test_verification_service.py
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
* HEAD: `14da52c` (E2.2).
* New since the audit: `store.py`, `test_verification_api.py`, `test_verification_intents.py`,
  `test_verification_service.py`, and this report.

## 10. Confirmations

* **Data.** Only temporary synthetic SQLite databases, fake readers, synthetic identifiers and
  scratch copies of the source were used.
* **Demo database.** It was not accessed. The test suite's pre-existing guard compares its byte
  fingerprint, without SQLite, and reported no change.
* **Wallets, keys, network.** No wallets, wallet databases, seeds, private, viewing or issuer keys,
  or secrets were used. No transactions were created or broadcast, and no network was used.
* **Scope.** No E2.3.3 (operator acceptance write path) or E2.4 (legacy engine, cross-path
  exclusivity) work was started. The frontend was not changed.
* **Git.** Nothing was staged, committed, pushed or deployed.

## Addendum (2026-12-13): corrections after the final remediation audit

This addendum corrects two statements above, which are left unchanged as the record of what was
claimed. It was written after `E2_3_2_FINAL_REMEDIATION_AUDIT.md` (findings RL1 and RL2). The fixes
are described in `E2_3_2_FINAL_RL_REMEDIATION.md`.

1. **§8, "No production path does this: the service runs no SQL in the body." This is incorrect.**
   * `VerificationService.recheck` reads inside `with store.transaction()`: the record, the
     attempts and the holder lookup.
   * The audit reproduced a real `OperationalError` on that path (an unmigrated synthetic
     database). Contextlib's `__exit__` frame then held the raw exception, with SQL and bound
     parameters, for as long as the typed error lived.
   * **Final result:** the transaction is now a class-based context manager whose `__exit__` drops
     its references before raising. Weak-reference tests over seven origins (body, flush, commit
     integrity, commit lock, BEGIN, connect, and the production `recheck` path) show the driver
     error is freed while the typed error is still alive, and no traceback frame local refers to
     it.
2. **§6 R6 rationale, "returns the connection to SQLAlchemy's pool, which rolls back". This is
   inaccurate.**
   * The verification engine uses `NullPool` (`db.immediate_sqlite_engine`), so there is no pool
     reuse.
   * R6 survives because `conn.close()` closes the real SQLite connection, and SQLite discards an
     uncommitted transaction when its connection closes.
   * The explicit rollback is still kept.

The statement in the L2 section that every label conforms was also inaccurate. Three direct
`InvalidStoreValue` sentences bypassed `pre_write_label` (RL2); they now go through `_fail`.
