# VEILCARE E2.3.2: final RL1/RL2 remediation verification

Date: 2026-12-14. Scope: verify and complete the two low findings, RL1 and RL2, from
`E2_3_2_FINAL_REMEDIATION_AUDIT.md`. No E2.3.3 or E2.4 work.

## Changes verified

**RL1 — raw driver error reachable through a context-manager frame.** The SQL transaction uses a
class-based context manager rather than `@contextmanager`. On translation, `__exit__` clears its
`exc` and `tb` arguments before raising the typed error. This avoids retaining a body-originated
driver exception in the contextlib generator frame. `test_integrity_errors.py` checks weak-reference
lifetime and traceback-frame locals for eight real driver-error origins, including a failed read
inside `VerificationService.recheck`.

**RL2 — three labels bypassed normalization.** Record replacement, attempt-id reuse and idempotency
key reuse now call `_fail`, which routes labels through `pre_write_label`. Tests assert the three
fixed normalized labels. An AST guard asserts that `_fail` is the sole `InvalidStoreValue`
constructor under `app/` and that it invokes the normalizer.

The corresponding architecture note in `docs/architecture/E2_OPERATIONS.md` describes the
class-based manager and the error-reference guarantee. The implementation report has a dated
resumption addendum; historical findings and prior reports were not rewritten.

## Mutation checks

Both mutants ran against scratch copies of `backend/app`, `backend/migrations` and
`backend/tests`; no repository source was altered for mutation injection. The scratch copies did
not include `.data` or either virtual environment.

| Injected defect | Targeted tests | Result |
|---|---|---|
| RL1: omit clearing `exc` and `tb` before raising | `test_the_driver_error_is_unreachable_while_the_typed_error_lives` (8 origins) | **Caught**: 3 failed, 5 passed. Failures were body-originated integrity, operational and production `recheck` errors, where the raw exception remained reachable. |
| RL2: pass raw `what` directly to `InvalidStoreValue`, bypassing `pre_write_label` | repaired-label test and AST construction guard | **Caught**: both tests failed; labels collapsed to `nonconforming_label`, and the source guard rejected the bypass. |

The previous reports record 21 original mutants caught and 14 of 16 remediation mutants caught,
with the two survivors judged equivalent (rollback-on-close and an explicit router mapping whose
default is already 503). Those historical scratch runs were not present in this resumed workspace
and were not rerun. No current/incomplete mutation artifacts were found; the missing RL1/RL2
coverage is now exercised by the runs above.

## Refreshed validation

| Check | Result |
|---|---|
| Backend, `pytest -m "not process"` | **920 passed, 13 skipped, 2 deselected** |
| Backend process tests, `pytest -m process` | **2 passed, 933 deselected** |
| Frontend tests | **6 passed** |
| Frontend production build | **Succeeded** |
| `pip check` | **No broken requirements** |

The 13 skips remain SQL operator-acceptance tests deferred to E2.3.3. The two deselected tests in
the non-process run are the process tests, run separately above. The only test warning was the
known Starlette/httpx deprecation warning.

## Safety and scope

Tests used the existing synthetic SQLite fixtures and their demo-database protection guard. The
real database under `backend/.data` was not opened through SQLite, modified, migrated, backed up or
started. No issuer key, wallet material, real transaction or Zcash network operation was used.
Nothing was staged, committed or pushed.
