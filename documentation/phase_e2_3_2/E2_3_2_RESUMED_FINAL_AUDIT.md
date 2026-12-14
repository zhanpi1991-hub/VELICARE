# VEILCARE E2.3.2: resumed final independent audit

Date: 2026-12-14. Read-only review after RL1/RL2 verification and refreshed tests. Scope is the
current uncommitted E2.3.1/E2.3.2 worktree at HEAD `14da52ca2d7e4141f71c69f4e8773588091a8bb8`.

Evidence was taken from the current source, migration, tests, architecture documentation, fresh
backend/frontend runs, and isolated RL1/RL2 mutants. This review does not treat the previous
implementation reports or audits as proof where current evidence was available.

## Verdict

**APPROVED WITH DOCUMENTED LIMITATIONS**

No Critical, High or Medium findings. The RL1 and RL2 findings from the previous audit are
resolved in the current tree and covered by tests and focused mutation checks. The remaining Low
findings and documented limitations below do not invalidate E2.3.2's current scope: the persistent
verification service is not wired into the application, and SQL operator acceptance remains
disabled.

## Findings

### Critical

None.

### High

None.

### Medium

None.

### Low

**L1. A concurrent mutation of `VerificationService.store` during a `recheck` can cross the two
transactions.** The persistence guard runs at the method entry, but `recheck` starts an attempt in
one transaction, calls the reader, and uses `self.store` again to apply the result in a second
transaction. If another thread deliberately replaces the public `store` attribute between those
steps, the second store is not revalidated and the operation may span two stores. No production code
currently constructs or wires this service, and the demonstrated path requires concurrent mutation
of an internal service object. This is a real trust-boundary limitation, not a normal claim race;
it remains documented here and was not changed in E2.3.2.

**L2. `verification_state_conflict` is mapped to HTTP 409 although its unique-key failures
represent persistence conflicts, normally server-side defects.** The code and status are stable and
sanitized, and tests pin the mapping. A 500 could better signal that clients cannot resolve these
failures; this is an API policy decision, not a data-integrity failure.

### Informational

**I1. Constraint classification depends on SQLite message text and extended result codes.** Exact
known matches are classified; unknown or mismatched failures fail closed as
`verification_integrity_violation` (500). A future SQLite message change can reduce diagnostics or
business classification, but does not create a permissive success path. The current trigger-message
test pins the classifier catalog to the migration messages.

## Audit checks

| Area | Finding |
|---|---|
| RL1 exception retention | **Resolved.** `_Transaction` is class-based and clears `exc`/`tb` before raising. Tests hold weak references to real driver errors and inspect typed-error traceback locals across eight origins, including the production `recheck` body-read path. Removing the clear operation caused three relevant cases to fail in the RL1 mutant run. |
| RL2 labels | **Resolved.** `_fail` is the only `InvalidStoreValue` constructor and calls `pre_write_label`; the three former sentence sites produce fixed labels. Both the label regression and AST guard failed under the bypass mutant. |
| Typed classification and API | Real SQLite unique, check, not-null, foreign-key, trigger and deferred-FK failures map to typed errors. Unrelated/unknown failures do not become output-claim conflicts. Operational and lock failures remain unavailable/busy errors. API bodies and refusal logs contain fixed codes/labels, not SQL, values or paths. |
| Transaction boundaries | Claim/state writes and flush are in one `BEGIN IMMEDIATE` transaction. Integrity refusals roll back the applying transaction and are not retried. The earlier committed attempt-start transaction can remain in-flight until its lease expires; the existing recovery path supersedes it. Process-kill and rollback tests exercise synthetic databases. |
| Claim authority | SQL `verification_output_claims` is the only production authority. Holder reads occur under the write lock; a per-unit-of-work staging map handles only same-transaction operations. Claims are read from SQL, shared by store instances/processes, and survive reconstruction. No `ClaimRegistry` or volatile SQL-store fallback remains under `app/`. |
| Runtime wiring / acceptance | `create_app` leaves the verification service unset. The SQL store declares `supports_operator_acceptance = False`; `resolve_review` refuses acceptance before writing. Decline remains separate. No E2.3.3 acceptance implementation was introduced. |
| Migration 0003 | The revision creates the claim/acceptance tables, unique and composite keys, checks, the parent-pointer index, and 15 triggers. Model/migration schema comparison, upgrade preflight, re-check inside the migration transaction, rollback, and downgrade refusal with permanent rows are covered by the passing schema/migration suites. Foreign keys are enabled on application/store connections; migration connections disable them only while running DDL and run `foreign_key_check` after each revision. |
| Process behavior | Separate OS processes race on a synthetic SQLite file; the fresh run observed zero overlapping write-lock intervals and one claim/confirmation. A killed writer left no uncommitted claim. This is evidence for this machine's SQLite/local-file behavior, not a multi-host or power-loss guarantee. |
| Tests | The complete non-process backend suite and separately selected process tests passed. The 13 skips are SQL operator-acceptance cases deferred to E2.3.3. Frontend tests/build are unchanged-scope regressions and pass. |

## Mutation evidence

The current RL1 mutant (retaining `exc` and `tb`) was caught: 3 failing and 5 passing cases out of
8. The current RL2 mutant (bypassing `pre_write_label`) was caught by both targeted tests. The
previous implementation reports record 21/21 original mutants caught and 14/16 remediation
mutants caught, with two equivalent survivors. Those earlier scratch copies were unavailable in
this workspace and were not rerun; these are reported historical results, not fresh audit evidence.

## Remaining limitations

* The verification service is not wired into production, and no wallet/network verification is
  performed.
* SQL operator acceptance remains disabled until E2.3.3.
* SQLite/local-file locking is the supported persistence model. No PostgreSQL, network filesystem,
  multi-host, power-loss, or real-wallet guarantee is made.
* E2.4 cross-path exclusivity and legacy write concurrency remain out of scope.
* The persistence guard prevents accidental volatile-store wiring, not deliberate construction of a
  store with `test_only=True` or forged `persistent=True`.
* A concurrent mutation of `VerificationService.store` during one `recheck` remains the Low finding
  L1 above.
* Existing claims are permanent. A refused apply transaction leaves the separately committed
  in-flight attempt for lease-based recovery.

## Validation and safety

Fresh results: backend non-process **920 passed, 13 skipped, 2 deselected**; process **2 passed**;
frontend **6 passed** and production build succeeded; `pip check` clean. The only test warning was
the known Starlette/httpx deprecation warning.

All tests and mutation copies used synthetic SQLite databases. The real database in
`backend/.data` was not opened through SQLite, modified, migrated, backed up or started. No issuer
key, wallet material, real transaction or network operation was used. No files were staged or
committed.
