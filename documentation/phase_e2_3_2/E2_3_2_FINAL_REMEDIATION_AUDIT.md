# VEILCARE E2.3.2: Final independent audit of the post-audit remediation (L1–L4)

Audit date: 2026-12-13. This is a read-only audit.

* No application code, tests or existing documents were modified. This report is the only file
  the audit added.
* All probes and mutants ran from the session scratchpad, on scratch copies and temporary synthetic
  SQLite databases.

Evidence: **[S]** source inspection · **[T]** executable test or probe · **[I]** inference.

## 1. Verdict

**APPROVED WITH LIMITATIONS**

What holds:

* L3 and L4 are resolved.
* L1 is resolved for the exception chain.
* L2 is resolved for every label that goes through the label helper.
* The backend suite (909 passed, 13 skipped), the 16 remediation mutants and the 21 original
  mutants all reproduce.

Two low residues remain, and two statements in `E2_3_2_POST_AUDIT_REMEDIATION.md` are inaccurate:

* the contextlib frame reference **is** reachable from a production path (RL1);
* three pre-write labels bypass the normaliser (RL2).

There are no critical, high or medium findings, and nothing is exposed through API responses or
logs.

## 2. Findings

### Critical / High / Medium
None.

### Low

**RL1. The raw driver error is still held as a frame local, and this is reachable in production.**
[T] [S]

What the probe found (`probe_l1.py`):

* For a driver error raised inside the caller's `with store.transaction()` body, the typed error's
  traceback includes `contextlib._GeneratorContextManager.__exit__`.
* That frame's `value` local is the raw SQLAlchemy exception. Its text contains the SQL and the
  bound parameters; the marker was found in it.
* The remediation report says "No production path does this: the service runs no SQL in the
  body". **That is incorrect.**
  * `VerificationService.recheck` reads inside the body (`st.records.get`, the holder lookup).
  * A probe ran the real service on an unmigrated synthetic database: the body read failed with a
    real `OperationalError`. The resulting `VerificationStoreUnavailable` had a clean chain, but
    its traceback frames held the raw `OperationalError` with the marker intent id.
  * The holder lookup's parameters include a txid.
* A weakref probe (`probe_l1b.py`) showed the raw exception stays alive exactly as long as the
  typed error, and is freed with it.

What is not exposed:

* The exception chain, formatted tracebacks, API bodies and log lines (all [T]).
* Only a tool that captures frame locals of tracebacks would see it.

Flush and `COMMIT` failures (after the body) leave no such reference [T].

Options, for the owner to choose:

* clear the traceback (`err.with_traceback(None)`) where the typed error leaves the store or the
  service;
* use a class-based context manager that drops its exception argument before raising;
* or document this residue accurately.

**RL2. Three pre-write labels bypass the normaliser and degrade to `nonconforming_label`.** [S] [T]

* `sql_store.py` lines 438, 483 and 518 construct `InvalidStoreValue` with whole sentences:
  * "a verification record is never replaced, only updated";
  * "attempt ids are unique and never reused";
  * "an idempotency key is recorded once".
* These do not go through `_fail`/`pre_write_label`. The runtime check therefore replaces each of
  them with `nonconforming_label` [T]:
  * three distinct refusal sites share one label and lose their diagnostic value;
  * the `pre_write.` prefix is also lost.
* Fail-closed behaviour and typing (`verification_state_invalid`) are intact, and the labels are
  fixed literals, so there is no leakage.
* The remediation's AST label test inspects only the check-helper calls, no test or mutant
  exercises these three sites, and the report's statement "all labels conform" does not hold for
  them.

### Informational

* **I1. The AST isolation test detects only two spellings.** The test that "no `app/` module
  passes or assigns `test_only`" catches the `test_only=` keyword and `x.test_only = …`
  assignment. Four other spellings opt in undetected [T]: positional construction (6th field),
  a dataclass subclass default, `setattr`, and `**{"test_only": True}`. The guard accepts all of
  them, as it must. All four are deliberate-looking rather than accidental, and the trust boundary
  in `E2_OPERATIONS.md` §11 already says deliberate misuse is not prevented [I].
* **I2. R6 is equivalent, but the stated reason is imprecise.** The verification engine uses
  `NullPool` (`db.py:73`), so `conn.close()` closes the real SQLite connection, which discards the
  open transaction. There is no pool reuse. The outcome is the same, but the report's "returns the
  connection to SQLAlchemy's pool" description is imprecise [S].
* **I3. R15 is equivalent:** the router maps unlisted codes to 503 [S].
* **I4. The guard runs once per call.** It runs at the entry of each write path. `recheck` uses
  `self.store` again for its second transaction, so a store swapped *during* a call by another
  thread would not be re-checked. That needs deliberate concurrent mutation, not an accident [S] [I].
* **I5. `record()` (read-only) is unguarded.** It authorises nothing [S].
* **I6. `E2_OPERATIONS.md` §11 slightly overstates L1.** It says the typed error "keeps no
  reference to the driver error (neither `__cause__` nor `__context__`)". This is accurate for the
  chain, but RL1 means a frame-local reference can remain [S].

## 3. L1: exception chains, contextlib, locals, tracebacks, API, logging

| Check | Result |
|---|---|
| `__cause__` / `__context__` / `__suppress_context__`, for body, flush, COMMIT, operational, busy and connect failures | None / None / True everywhere [T] (the repository tests, re-run, plus the audit probe) |
| Walking the whole chain | only the typed error [T] |
| `traceback.format_exception`, `repr`, `str` | no markers, SQL or driver names [T] |
| contextlib generator behaviour | `_raise_translated` re-raises with a bare `raise`, so no context is recorded. Contextlib's `__exit__` re-raises the generator's exception unchanged [S] [T] |
| **Frame locals** | the `__exit__` frame holds `value` = the raw error for **body-originated** errors, including the production read path. Flush and commit leave none. **RL1** [T] |
| Lifetime | the raw error is freed together with the typed error [T] |
| API responses | code plus fixed message only; 503 for busy, unavailable and not-persistent [T] |
| Logging, all loggers at DEBUG, production read-path failure | no marker in any record [T] |
| Rollback preserved | nothing written for the body, flush and commit origins [T]. Mutant R6 is equivalent (I2) |

## 4. L2: labels

* An independent regex enumeration of every literal `what` passed to `_fail`, `_check_id`,
  `_check_aware`, `_check_int` and `_check_identity`, plus the field-name loop, found **52 labels**.
  After `pre_write_label` all conform to `[a-z0-9_.]+`, and there are no collisions [T].
* Non-literal arguments are only the pass-through `what` and the loop's `name` [S].
* All 98 catalog, trigger and `foreign_key` labels conform, as do the five fixed fallbacks in
  `integrity.py` [T].
* The runtime check uses `fullmatch` and replaces anything else, including `None` and the empty
  string [T].
* Exception: the three direct sentence constructions (**RL2**).

## 5. L3: runtime persistence guard

* **Checks only exact values** [S] [T]. `require_durable_store` accepts only `persistent is True`
  or `test_only is True`. Truthy strings and ints, `None` and missing attributes are refused.
* **Runs at every entry** [S] [T]: `VerificationService.__init__`, and the start of `recheck`,
  `expire_if_due` and `resolve_review` (both accept and decline), after the enabled check and
  before the intent source, reader or store is touched. A store swapped after construction is
  refused on every write path, with nothing read or written.
* **Error** [T]: `VerificationStoreNotPersistent`, a `VerificationStoreUnavailable`, code
  `verification_store_not_persistent`. Through the API it gives a 503 with a sanitised body.
* **Accidental bypass** [S] [T] [I]: the in-memory store defaults to `test_only=False` and is
  refused by default. The SQL store passes the guard and still refuses acceptance
  (`supports_operator_acceptance = False`). No `app/` module constructs any store or service, and
  `create_app` leaves `verification_service = None`. Deliberate opt-in spellings: see I1.
* **Isolation** [S] [T]: the 6 direct test sites (plus the `env` fixture and `inject` helper) opt
  in explicitly, and no assertion was weakened. The diff of those test files is exactly the
  keyword addition.

## 6. L4: documentation

* **`E1_VERIFICATION_SERVICE.md`** [S]: §9, §12.5 (current / test-only / deferred E2.3.3 /
  historical, in the past tense) and §12.7 (dated status note) are accurate. No present-tense
  statement presents the registry as existing.
* **`E2_OPERATIONS.md`** [S]: accurate, except the slight overstatement in I6.
* **`E2_2_IMPLEMENTATION_PLAN.md`** is a historical plan with a status header. Acceptable [S].
* **Historical reports intact** [S]: `BASELINE_AUDIT.md`, `E2_3_2_IMPLEMENTATION_REPORT.md` and
  `E2_3_2_FINAL_AUDIT.md` keep their original text and each has exactly one appended, dated
  addendum. For example, the original "the driver error is not chained" (implementation report)
  and the audit's original L1 text are still present.
* **`E2_3_2_POST_AUDIT_REMEDIATION.md`** contains the two inaccurate statements noted in RL1 and
  RL2, and the imprecise R6 rationale (I2).

## 7. Test results (independently run)

| Suite | Result |
|---|---|
| Full backend | **909 passed, 13 skipped** (212 s) [T] |
| Migration, downgrade, 0003 schema, claim integrity, `db_admin`, legacy | 247 passed [T] |
| Multi-process (`-m process`), 3 runs | 2/2 each time; skew 0.4–1.4 ms; max wait 1872–1882 ms; overlaps 0 [T] |
| Frontend `npm test` / `npm run build` | 6/6; build succeeds [T] |
| `git diff --check` | clean [T] |

**The 13 skips** [T] (JUnit listing) all come from `memory_only` (`test_verification_service.py:113`):

* `test_acceptance_refused_when_identity_disagrees_with_latest_result[sql]`
* `test_acceptance_with_a_malformed_identity_is_refused[sql-bad0…bad8]` (9 cases)
* `test_one_output_cannot_confirm_two_intents[sql]`
* `test_operator_accepts_review[sql]`
* `test_operator_idempotency_key[sql]`

All of them are SQL-store operator-acceptance cases deferred to E2.3.3.

## 8. Mutation review

* **Remediation set: 16 run, 14 caught.** This reproduces the report. Each defect targets the
  intended code and is caught by the intended tests [S] [T]:
  * R1–R5 by the chain tests;
  * R7–R8 by the label tests;
  * R9–R14 and R16 by the guard tests.

  R6 and R15 survive and are equivalent (I2, I3). The set has no mutant for the direct sentence
  labels (RL2) or for frame locals (RL1).
* **Original 21: 21/21 caught** [T]. Four were re-anchored to the post-L1 code with the same
  defect: raw re-raise, chaining, log text, and lock-as-integrity. I checked them [S].
  "Store says not persistent" now fails 32 tests, because the flag is consumed by the guard.

## 9. Scope and Git

* **No E2.3.3 or E2.4 code** [S]:
  * the SQL store writes no acceptances and keeps `supports_operator_acceptance = False`;
  * `db.py`, `main.py`, the donations router, migrations and the frontend have no diff.
* **Git** [T]:
  * 28 entries (20 modified or deleted, 8 untracked), identical to the remediation report's list;
    this report adds a file inside the already-untracked `documentation/`;
  * staged: 0;
  * HEAD `14da52ca2d7e4141f71c69f4e8773588091a8bb8`; nothing committed or pushed.
* **Remediated files not modified since** [T]: `sql_store.py` 13:35:40, `service.py` and
  `store.py` 13:36:06, router 13:36:13, `E2_OPERATIONS.md` 13:40:42.

## 10. Recommended follow-up (not done here)

1. **RL1:** drop the frame reference for body-originated errors (for example, clear the traceback
   at the store or service boundary), or correct the remediation report and `E2_OPERATIONS.md` to
   describe the residue accurately, including the production read path.
2. **RL2:** route the three direct `InvalidStoreValue` sentences through `pre_write_label`, or give
   them literal labels, and extend the label test to every `InvalidStoreValue(` construction.
3. Optionally, widen the AST isolation test to the spellings in I1.

## 11. Safety confirmation

* Only temporary synthetic SQLite databases, fake readers, synthetic identifiers and scratch copies
  were used.
* The demo database was not accessed. The test suite's pre-existing byte-fingerprint guard ran
  unchanged.
* No wallets, wallet databases, seeds, keys, secrets, transactions or networks were used.
* No file other than this report was created or modified. Nothing was staged, committed, pushed
  or deployed.
* E2.3.3 and E2.4 were not started.
