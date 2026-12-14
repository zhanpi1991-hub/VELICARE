# VEILCARE E2.3.2 — Baseline audit (before any code change)

Phase: E2.3.2, typed integrity errors and removal of the volatile claim registry.
Baseline: E2.2 commit `14da52ca2d7e4141f71c69f4e8773588091a8bb8` plus the uncommitted, audited
E2.3.1 work (verdict APPROVED WITH LIMITATIONS; 845 passed, 13 skipped; 16 working-tree entries,
nothing staged). This file records what was found by reading the code; no application code was
changed before it was written.

## 1. Current architecture (verification persistence)

| Layer | File | Role |
|---|---|---|
| HTTP | `app/routers/verification.py` | One endpoint, `POST /api/donations/intents/{id}/verification/recheck` (donor trigger). Catches `VerificationError`, maps `e.code` to a status via `_STATUS_BY_CODE` (unknown codes → 503) and returns `{"code", "message"}` with a fixed generic message. Any other exception reaches FastAPI's default handler (plain `500 Internal Server Error`, no detail). |
| Service | `app/services/verification/service.py` | `VerificationService.recheck`, `expire_if_due`, `resolve_review`. Domain errors: `VerificationError` and subclasses, each with a stable `code` (`intent_not_found`, `state_changed`, `output_already_claimed`, `output_claims_unavailable`, `verification_busy`, `verification_store_unavailable`, …). |
| Store (SQL) | `app/services/verification/sql_store.py` | `SqlVerificationStore` / `SqlUnitOfWork`: one `BEGIN IMMEDIATE` transaction per unit of work, validation before any SQL (`InvalidStoreValue`), compare-and-set (`StoreConflict` → `verification_busy`), lock → `VerificationBusy`, other driver errors → `VerificationStoreUnavailable`. |
| Store (memory) | `app/services/verification/store.py` | `InMemoryVerificationStore` (E1, `persistent = False`, its own `claims` dict, `supports_operator_acceptance = True`). Used only by tests; nothing under `app/` constructs it. |
| Registry | `app/services/verification/claims.py` | `ClaimRegistry` protocol, `InMemoryClaimRegistry` (test-only). |
| Database | `migrations/versions/0003_output_claims.py` (+ `app/models.py`) | `verification_output_claims` (PK = output, `UNIQUE(intent_id)`), acceptances, 15 triggers, deferred FKs. Authoritative for exclusivity since E2.3.1. |

Production wiring: `create_app` sets `app.state.verification_service = None`; nothing under `app/`
constructs `SqlVerificationStore`, `InMemoryVerificationStore` or `VerificationService`. With the
flag on, the endpoint answers `503 verification_unavailable`.

## 2. Current integrity error paths

* `SqlVerificationStore.transaction()` (`sql_store.py` ~652): `except IntegrityError: rollback;
  raise` — the **raw** SQLAlchemy `IntegrityError` propagates. Its `str()` contains the SQLite
  message (trigger text or `UNIQUE constraint failed: table.columns`), `[SQL: …]` and, for
  parameterised statements, `[parameters: (…)]` with txids, intent ids and key hashes (shown by an
  executable probe in the E2.3.1 audit).
* Sources of `IntegrityError` in a store transaction: every flush statement (record inserts and
  CAS updates, attempt CAS updates, operator-request inserts, claim inserts, attempt inserts,
  superseded marking, event inserts) and the deferred foreign keys at `COMMIT`.
* Constraint families that can fire: PRIMARY KEY / UNIQUE (claims output PK, `uq_voc_intent`,
  record PK, attempt PK, `ux_va_running`, operator-request PK, `ux_dv_claim_pointer`), CHECK
  (0002 and 0003 named checks), NOT NULL, FOREIGN KEY (immediate and deferred), trigger `RAISE(ABORT)`
  (0002 `created_height is immutable`; 0003 provenance, immutability, disagreement, malformed
  identity, operator request/acceptance invalid).
* `InvalidStoreValue` (a `ValueError`, pre-write validation): not a `VerificationError`; reaches
  the API as a plain 500.
* API exposure today: none in production (no service wired). In tests with an injected SQL-backed
  service, an `IntegrityError` would become a plain 500 with no body detail, but the traceback
  logged by the server would include the SQL and parameters.

## 3. Current volatile registry responsibilities (after E2.3.1)

`SqlVerificationStore(database_url, *, claims: ClaimRegistry, allow_volatile_claims=False, …)`:

1. Construction gate: refuses a non-persistent registry unless `allow_volatile_claims=True`.
   Only tests pass it; there is no persistent registry implementation, so the SQL store can only
   be built by tests.
2. `persistent` property = `claims_registry.persistent` (False for the only implementation).
3. Per transaction: the registry lock is taken after `BEGIN IMMEDIATE`; `SqlUnitOfWork.claim` /
   `claimed_by_other` consult it **in addition to** the `verification_output_claims` table (it can
   only add refusals); staged claims are published after `COMMIT`, discarded on rollback.
4. `store.claims` (inspection, used by tests) returns the registry snapshot, not the database.

Since E2.3.1 the database table is authoritative: the holder is read under the write lock, the
claim row is written from the record diff in the same transaction, and triggers/PK refuse any
second claim. The registry therefore no longer provides any guarantee; it is a leftover that
(a) keeps `persistent` False, (b) blocks honest construction of the store, and (c) makes
`store.claims` report process memory instead of the database. No production path uses it.

## 4. Exact files expected to change

| File | Change |
|---|---|
| `app/services/verification/service.py` | Typed integrity errors in the existing hierarchy; docstring of `OutputClaimsUnavailable`. |
| `app/services/verification/integrity.py` (new) | Classifier: SQLite constraint failure → typed error with a fixed, safe constraint label. |
| `app/services/verification/sql_store.py` | Translate `IntegrityError`; remove the registry (constructor, lock, staging, publish); per-transaction staging only; `persistent = True`; `claims` read from SQL; `InvalidStoreValue` becomes a typed invalid-state error (still a `ValueError`). |
| `app/services/verification/claims.py` | Delete (no remaining responsibility). |
| `app/routers/verification.py` | Statuses for the new codes. |
| `tests/verification_sql.py`, `tests/test_verification_sql_store.py`, `tests/test_verification_whole_flow.py` | Construction without a registry; the volatile-registry tests replaced by tests of the new guarantees. |
| New tests | Translation, API sanitisation, registry removal. |
| Docs | `docs/architecture/E1_VERIFICATION_SERVICE.md` §12.5 (registry text is now wrong), this folder. |

## 5. Compatibility risks

* Tests that construct the store with `claims=` / `allow_volatile_claims=True` (via
  `make_sql_store`) must change: the parameters disappear. The three tests that assert the
  volatile-registry refusal test a guarantee that no longer exists in that form; they are replaced
  by tests of what replaces it (no registry exists; persistent claims are authoritative), not
  deleted silently.
* `store.claims` changes source (memory → database). Tests comparing it to `{}` or to a dict of
  identities keep the same shape.
* `persistent` becomes True for the SQL store. Nothing under `app/` reads it; the service does not
  gate on it. Operator acceptance stays refused (`supports_operator_acceptance = False`) — the 13
  skipped tests stay skipped.
* The in-transaction registry staging also answered "already claimed" for a second claim within
  the SAME unit of work. That is kept with a per-transaction staging dict (no cross-transaction
  memory).
* New API codes must not change existing codes or statuses.

## 6. Proposed implementation sequence

1. Add the typed errors and the classifier; translate in `transaction()` (rollback first,
   `raise … from None`, internal log with code/kind/label only).
2. Make `InvalidStoreValue` a typed invalid-state error (keeps `ValueError`).
3. Remove the registry from the SQL store; per-transaction staging; `claims` from SQL;
   `persistent = True`; delete `claims.py`.
4. Router statuses for the new codes.
5. Update the test helpers and replace the volatile-registry tests.
6. New tests; full suite; fault injection; docs; report.

## 7. Tests required

* Each constraint family → the intended typed error and kind; output PK conflict →
  `output_already_claimed`; other uniques → state conflict, not output claimed; unknown text →
  unexpected; operational/locked errors are not reclassified as integrity.
* Through the real store: an injected conflicting claim at flush → typed error, full rollback, no
  retry (statement counted once).
* Through the API: sanitised body (no SQL, parameters, txid, intent ids, key hashes, paths,
  SQLite text); stable status and code.
* Logs: diagnostic record carries code, kind and label only.
* Registry: no `claims.py`, no registry references under `app/`; two store instances on one file
  share claims; `persistent` true; a missing/unreadable database fails closed
  (`verification_store_unavailable`) with nothing accepted in memory; nothing under `app/`
  constructs any verification store or service.
* Regression: all E2.3.1, migration, downgrade and process tests; the 13 skips unchanged.

## 8. The 13 skipped tests (unchanged scope)

All in `tests/test_verification_service.py`, SQL parametrisation, skipped by `memory_only()`
(reason "operator acceptance needs persistent atomic output claims (E2.3)"); each calls
`resolve_review(accept=True)`: `test_one_output_cannot_confirm_two_intents`,
`test_operator_accepts_review`, `test_operator_idempotency_key`,
`test_acceptance_with_a_malformed_identity_is_refused` (9 cases),
`test_acceptance_refused_when_identity_disagrees_with_latest_result`. Deferred to E2.3.3.

## 9. Safety

Read-only investigation. No demo database, keys, wallets, network or real transactions accessed.

---

## Addendum — 2026-12-13, post-audit remediation (not part of the original baseline)

This baseline is kept as written before E2.3.2. Its description of the claim registry was accurate
when it was written. After E2.3.2:

* the registry no longer exists;
* persistent SQL output claims are the only authority;
* `InMemoryVerificationStore` is a test-only reference store that the service accepts only with an
  explicit `test_only=True` (finding L3);
* operator acceptance on the SQL store is still deferred to E2.3.3.

See `E2_3_2_POST_AUDIT_REMEDIATION.md`.
