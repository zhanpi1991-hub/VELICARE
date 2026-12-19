# VEILCARE E2.3.3 — Stage 1 Implementation Plan (Definitive)

**Status:** Documentation-only planning. This plan authorizes nothing by itself; each gate
requires separate implementation authorization. No code, migration, test, or configuration is
changed by creating this document.

**Approved inputs (in precedence order where they speak):**

1. `docs/implementation/E2_3_3_FINAL_SQL_DESIGN_SPEC.md` — literal proposed 0004 SQL (authoritative
   for schema, triggers, eligibility, retention predicate, downgrade refusal).
2. `docs/architecture/E2_3_3_OPERATOR_ACCEPTANCE_PLAN.md` — architecture decisions (credential
   format/digest construction §6, lifecycle transitions, CLI bootstrap/rotation rules, HTTP
   status mapping). The SQL spec is design-only and defers to it for non-SQL behavior.
3. `docs/implementation/E2_3_3_STAGE_0_COMPATIBILITY_AUDIT.md` — verified source compatibility,
   0003 trigger/FK inventory, claim-reuse rule, test-isolation constraints.
4. Stage 1.0 read-only repository inventory (this conversation) — file-level current state.

**Verified source head:** `0003_output_claims` (revision metadata only). No 0004 exists.
Production state today: `app.state.verification_service = None` (`backend/app/main.py:70`);
`SqlVerificationStore` is constructed nowhere under `app/` and refuses operator acceptance
(`supports_operator_acceptance = False`, flush guards). Nothing below changes that.

---

## A. Scope and non-goals

### In scope (Stage 1, gated — see §J)

| Workstream | Content | Deliverable shape |
|---|---|---|
| Migration & persistence | New revision `0004_*` implementing SQL spec §§2–6, 8, 10, 12–14; matching SQLAlchemy models; frozen-DDL test hashes | New migration file + model parity |
| Operator identity & credential lifecycle | Bootstrap (local CLI, explicit confirmation), disable/enable, revoke, rotate; append-only lifecycle events; exact credential parse/digest/authenticate | New identity service + CLI commands (details §F) |
| Acceptance service | Authenticated accept/decline transaction in `SqlUnitOfWork` order (acceptance → audit → request → claim-if-permitted → record → event → pre-commit checks → commit), pointer-qualified claim reuse, same-transaction pre-commit invariant SELECTs, whole-transaction rollback | Store flush extension + service wiring inside existing transaction machinery |
| API contract | One new operator endpoint carrying the approved HTTP status mapping (§G); donor recheck route **unchanged** | Router + schemas (names provisional) |
| Retention & downgrade | `_select()` audit exclusion (dry-run + locked recheck); 0004 downgrade refusal preflight; `DOWNGRADE_TABLES` | Two small, separate changes |
| Tests | Disposable source-only checkout; synthetic temp SQLite only (§I) | New test modules; no protected paths |

### Explicit non-goals (excluded; separate approval required)

- **Production activation.** No production service wiring, no active endpoint by default, no
  startup provisioning, no auto-creation of DBs/keys. `verification_service` stays `None` in
  production wiring unless a later, separately approved activation task says otherwise.
- **Replacement identity after terminal revocation** — architecture §6/§19: out of scope,
  separately approval-gated. No command, endpoint, or DB backdoor.
- **Multiple simultaneous operators / roles / dual control.** Single-operator MVP; no role
  system; no client-supplied identity. Schema may represent more than one row, but Stage 1
  enforces singleton bootstrap and one active acceptance-capable identity.
- **Reusing `VEILCARE_OPERATOR_TOKEN`** (legacy shared secret, `routers/donations.py`
  `testnet_manual` route) for the new system — prohibited. The legacy route is untouched.
- **Modifying migration 0003** (or 0001/0002). Its 15 triggers and deferred FKs are frozen;
  0004 is purely additive except the `verification_events` batch reconstruction (§C).
- **Repairing claim pointers.** A pre-existing claim with an unset record pointer fails closed;
  no automatic attach/repair (§D).
- **Any access to `backend/.data/`.** Implementation/testing happen in the disposable checkout
  (§I) only.

---

## B. Exact file-by-file change matrix

Legend: **Create** = does not exist today (verified by inventory). **Modify** = exists; listed
changes are the *only* intended edits for that file. "Prod?" = can the change affect production
behavior if merged as-is. All Stage 1 changes are production-inert by construction (new tables
unused, gates refuse, service unwired) except rows marked otherwise; activation is a separate task.

| # | Path | Create/Modify | Purpose | Required changes | Dependencies | Verification | Prod? |
|---|---|---|---|---|---|---|---|
| 1 | `backend/migrations/versions/0004_operator_acceptance.py` *(proposed filename; revision id `0004_operator_acceptance`)* | **Create** | 0004 schema + triggers + downgrade refusal | Literal SQL from spec §§2–6, 8, 12–14; `verification_events` batch add of `operator_request_hash` + partial unique index `ux_ve_operator_request_hash` (§C order); preflight trigger-inventory guard; `DOWNGRADE_TABLES`; §10 refusal checks in `downgrade()` before any DDL. Frozen-file rule: no imports from `app` code that may change (mirror 0003 style). | §C sequencing; spec SQL text | Gate 1 tests (upgrade on synthetic DB, dirty-data refusals, FK-after-step clean) | No (new schema only; unused until acceptance path exists) |
| 2 | `backend/app/models.py` | Modify | Model parity with 0004; byte-equal DDL convention | Add `VerificationOperatorIdentity`, `VerificationOperatorCredential`, `VerificationOperatorIdentityEvent`, `VerificationOperatorAcceptanceAudit` classes mirroring spec DDL exactly (incl. `identity_lifecycle_revision IS 0` null-safe CHECK, typeof/≥0 revision CHECKs); add `operator_request_hash` column + FK `fk_ve_operator_request_hash` + partial unique index to `VerificationEvent`; attach new trigger DDL via `event.listen(..., "after_create", DDL(...))` exactly as `OUTPUT_CLAIM_TRIGGERS` does today (`models.py:415–513`) | #1 SQL text (single source; test enforces equality either way) | Frozen-DDL hash test (#13); diff of `create_all` snapshot vs migrated snapshot | No |
| 3 | `backend/app/services/verification/sql_store.py` | Modify | Atomic acceptance write path inside existing `SqlUnitOfWork` | Stage acceptance+audit rows; extend `flush()` write order to §D; add pointer-qualified claim-reuse branch; add pre-commit invariant SELECTs in `_Transaction` before commit; **remove** the two `OperatorAcceptanceUnavailable` flush guards only as part of Gate 3 (replace with the §D validation, not with blanket permission); flip `supports_operator_acceptance` to `True` **only** when Gate 3 lands completely — until then it stays `False` and acceptance remains refused | #1, #2, #5, #6 | Gate 3 store tests (atomicity, reuse matrix, rollback, trigger failures classified) | No while gates hold; flipping the flag is the single most sensitive edit — Gate 3 stop condition covers it |
| 4 | `backend/app/services/verification/service.py` | Modify | Authenticated `resolve_review`; typed errors | Extend `resolve_review(...)` with operator context (authenticated identity/credential id, source attempt binding, submitted tuple) — signature is provisional until Gate 4 review; authenticate **before** idempotency replay (§F); reuse existing `acceptable_identity`, state/version checks, idempotency helpers; add typed errors needed by §G (401-class credential error; map existing codes). Decline must work without acceptance/audit rows (§E). | #3, #5, #6 | Gate 4 service tests (auth-before-replay, replay/conflict matrix, decline matrix) | No (service still unwired in production) |
| 5 | `backend/app/services/verification/operator_identity.py` *(proposed)* | **Create** | Credential parse/digest/authenticate; lifecycle operations | §F: parse `vcop1_`+43-char base64url → strict decode to exactly 32 bytes → canonical re-encode equality → digest `SHA256(ASCII("VEILCARE:operator-bearer:v1") ‖ 0x00 ‖ secret)` → 64 lowercase hex; exact-one-row digest lookup; identity active + capability + credential unrevoked checks; bootstrap/disable/enable/revoke/rotate operations each in one `BEGIN IMMEDIATE` txn with lifecycle event (actor `local_admin`); terminal revoked states; rotation only for still-authorized identity; never persists raw secret | #1, #2 (models/triggers enforce lifecycle) | Gate 2 tests (format/digest vectors, lifecycle transition matrix, 401 equivalence) | No |
| 6 | `backend/app/services/verification/integrity.py` | Modify | Classify 0004 failures into typed errors | Extend `VERIFICATION_TABLES` with the four new tables; add every new `RAISE(ABORT,…)` message to `TRIGGER_MESSAGES` (spec trigger texts); keep exact-match-only classification and driver-text suppression. Until this lands, new-trigger failures classify as `verification_integrity_violation` (500) — acceptable fail-closed interim, not a silent gap to ship | #1, #2 | Gate 2/3 tests (`classify` unit tests per new message/check) | No |
| 7 | `backend/app/services/verification/retention.py` | Modify | Protect audited source attempts | Add spec §8 predicate to `_select()` (the single selection function used by dry-run **and** locked recheck): `attempt_id NOT IN (SELECT source_attempt_id FROM verification_operator_acceptance_audit …)`. No other retention behavior changes; `_delete` guards and FK/triggers are backstops, never the sole protection | #1 (audit table + attempt immutability triggers) | Gate 6 retention tests (audited attempt never selected, even after pointer moves on; dry-run digest excludes it) | **Yes, narrowly** — retention becomes more conservative (deletes strictly less). Intended and spec-mandated; flag in review |
| 8 | `backend/app/routers/verification.py` | Modify | New operator endpoint; donor recheck untouched | Add provisional route (name TBD at Gate 5) behind the same disabled-by-default posture: service `None` or acceptance disabled → 503-class refusal, no writes. Authenticate operator credential (§F) **before** any service/idempotency call. Apply §G status mapping for this route only; do **not** alter `_STATUS_BY_CODE` entries used by recheck. Never echo raw credential/key/tuple/SQL in responses or logs | #4, #9, #10 | Gate 5 API tests (full status matrix; recheck regression tests unchanged) | No while disabled/unwired; route existence alone must not enable acceptance |
| 9 | `backend/app/schemas.py` | Modify | Request/response shapes for new route | Add provisional schemas (fields provisional until Gate 5 approval): decision (`accept` + `expected_version`), exact output tuple, idempotency key, credential transport header definition. No client-supplied `operator_id` field exists — by design | #8 | Gate 5 schema validation tests (400 on malformed) | No |
| 10 | `backend/app/config.py` | Modify | Capability gate, default OFF | Add one boolean, default `False` (name provisional, e.g. following `wallet_verification_enabled` pattern), e.g. `VEILCARE_OPERATOR_ACCEPTANCE`. **No** credential material, no operator token reuse, no identity config. When off: router refuses before auth/domain work (§G 503) | #8 | Gate 5 tests (off ⇒ refused, nothing written) | No — default-off; enabling is an ops decision outside Stage 1 |
| 11 | `backend/app/db_admin.py` (and/or new `backend/app/services/verification/operator_admin.py` *(proposed, only if db_admin grows unwieldy)*) | Modify (+ maybe Create) | Local CLI: bootstrap + lifecycle | New subcommands following existing conventions (`--confirm` required to write; dry-run explains; backup-first where destructive migration ops are involved — lifecycle ops are append-only/status writes under `BEGIN IMMEDIATE`, no backup needed, but must state so). Bootstrap: interactive TTY only, refuse non-TTY stdin/stdout, explicit typed confirmation, no secret as argv/env, secret generated in-process, displayed **once after commit**, never written to file/log/clipboard; refuse forever once any identity/history exists. Rotate/disable/enable/revoke: explicit confirmation, permanent lifecycle event, no secret until rotation commit, then same one-time display | #5 | Gate 2 CLI tests (non-TTY refusal, confirmation required, single display, no secret in argv/output capture/logs) | No (manual local operation; creates no standing capability beyond the provisioned credential itself — that provisioning is the point and is operator-initiated) |
| 12 | `backend/app/main.py` | **No change in Stage 1** | — | `verification_service` stays `None`; no store construction; no startup provisioning. Recorded here so the "no wiring" boundary is explicit and reviewable. Any future wiring is a separate activation task with its own approval | — | Diff review: file untouched | — |
| 13 | `backend/tests/test_migrations.py` | Modify | Frozen 0004 DDL + upgrade/downgrade tests | Add `FROZEN_0004_DDL` hash set pattern (existing lines 37/49/58 style); `create_all` vs migrated-head equality must include 0004; upgrade refusal fixtures (unknown `verification_events` trigger, unsafe historical rows if preflight defines any); downgrade-refusal fixtures per §C/§H | #1 | Gate 1 + Gate 6/7 runs in disposable checkout (§I) | No (tests only) |
| 14 | `backend/tests/verification_sql.py` | Modify | Test template at new head | Template DB migrates to head automatically; ensure synthetic fixtures cover new tables' seed needs; no fixture may touch real paths (existing tmp-path conventions already guarantee this) | #1 | All gate suites | No |
| 15 | New: `backend/tests/test_operator_identity.py` *(proposed)* | **Create** | Gate 2 coverage | Credential format/digest vectors; authenticate matrix (unknown/disabled/revoked/duplicate/ambiguous all same generic failure); bootstrap single-use; disable→enable; revoke terminal; rotation rules (same identity only, old revoked atomically, no overlap); lifecycle event immutability; NULL-revision bypass regression (`IS 0` checks) | #5, #11 | Gate 2 | No |
| 16 | New: `backend/tests/test_operator_acceptance_sql.py` *(proposed)* | **Create** | Gates 3–4 coverage | §D write-order atomicity; pointer-qualified reuse matrix (§D table); accept/decline matrices (§E); source-attempt eligibility matrix (spec §7, incl. reason-specific mined/confirmations nullability); auth-before-replay; replay/conflict; rollback on trigger failure; concurrent accept race (two processes/threads, one wins, other typed-conflict/busy); uncertain-commit reconciliation | #3, #4 | Gates 3–4 | No |
| 17 | New: `backend/tests/test_operator_acceptance_api.py` *(proposed)* | **Create** | Gate 5 coverage | §G status matrix end-to-end via `TestClient` with injected service; disabled-by-default refusal; malformed ⇒ 400 before auth/domain; no secret leakage in bodies/logs | #8, #9, #10 | Gate 5 | No |
| 18 | Existing suites (`test_verification_sql_store.py`, `test_verification_service.py`, `test_verification_api.py`, `test_integrity_errors.py`, `test_output_claims_schema.py`, process tests) | Modify only where behavior intentionally changes | Regression net | E.g. tests asserting SQL acceptance is refused (`test_verification_sql_store.py:248–310`) must be updated **only** at Gate 3 when the capability flips, with the new expected behavior asserted instead. Donor-recheck tests must pass unmodified throughout | #3, #4, #8 | Gates 3–5 | No |

Files **not** touched at any gate: `0001/0002/0003` migrations, `routers/donations.py`,
`routers/identity.py`, SD-JWT services, frontend, `config.py` beyond row 10.

---

## C. Migration 0004 execution plan

Exact order (all inside the single migration transaction; migration 0003 untouched):

**Prerequisites (verified runner behavior, not assumptions)** — from source inspected for the
spec: `backend/app/migrations.py:118–126` builds the migration engine with `foreign_keys=False`;
`backend/app/db.py:77–87` sets `PRAGMA foreign_keys` at connect time (SQLite ignores changes
inside a transaction) and every transaction starts `BEGIN IMMEDIATE`;
`backend/migrations/env.py:36–47` runs one transaction with `render_as_batch=True`,
`transactional_ddl=True`, `on_version_apply=[check_foreign_keys_after_step]`;
`check_foreign_keys_after_step` (`migrations.py:129–141`) runs `PRAGMA foreign_key_check` after
each revision step and rolls back the whole run on any violation. 0004 **must** run under this
runner. If a different runner were ever introduced, FK-off-before-transaction +
`foreign_key_check` become prerequisites to establish and verify first (spec §6) — not assumed.

**Preflight (inside the transaction, before any DDL):**
1. **Trigger inventory guard (fail-closed).** Query `sqlite_master` for triggers attached to
   `verification_events`. Source-established inventory: **none** — 0002 creates
   `verification_events` + `ix_ve_intent` only (its sole trigger `tg_dv_created_height_fixed`
   is on `donation_verifications`); 0003's 15 triggers are all on other tables; 0001 has none.
   If any trigger on `verification_events` exists beyond that inventory, **refuse the upgrade**
   (rollback; nothing changed) — never silently drop/recreate an unknown trigger, never claim
   automatic preservation. (This is the spec §6 unresolved-prerequisite made operational:
   migration source cannot prove a given deployed file has no manually added trigger.)
2. Re-run the established upgrade preflight conventions (read-only state checks) as with 0003.

**DDL order:**
3. Create `verification_operator_identities` (spec §2.1) — first: credentials and audit FK to it.
4. Create `verification_operator_credentials` (spec §2.2) + indexes `ux_vo_credential_digest`,
   `ux_vo_one_active_credential`, `ux_vo_replacement_pair`.
5. Create `verification_operator_identity_events` (spec §2.3, incl. `typeof = 'integer'` and
   `>= 0` revision CHECKs and null-safe `identity_lifecycle_revision IS 0` shape rule) +
   indexes `ux_vo_identity_event_revision`, `ux_vo_credential_revocation_revision`,
   `ux_vo_rotation_new_credential`.
6. Create `verification_operator_acceptance_audit` (spec §4). Its FKs: →acceptances immediate,
   →requests **deferred** (request is written after audit in §D), →identities/credentials/
   source-attempt immediate.
7. `verification_events` batch reconstruction (spec §6): drop `ix_ve_intent`; `batch_alter_table(
   recreate="always")` adding `operator_request_hash` (FK `fk_ve_operator_request_hash` →
   `verification_operator_requests.key_hash`, immediate — request precedes event in §D) +
   partial unique index `ux_ve_operator_request_hash`; recreate `ix_ve_intent` afterward, once.
   No pre-0004 trigger exists on this table to recreate (guard in step 1 proves it at runtime);
   triggers on other tables are unaffected by reconstructing only this table.
8. Create triggers **after** their tables/columns exist, in dependency order:
   - Lifecycle immutability: `tg_vo_lifecycle_event_update`, `tg_vo_lifecycle_event_delete` (§3).
   - Identity: `tg_vo_identity_insert`, `tg_vo_identity_update`, `tg_vo_identity_delete`,
     `tg_vo_identity_lifecycle_event`, `tg_vo_identity_bootstrap_event` (§13).
   - Credential: `tg_vo_credential_insert`, `tg_vo_credential_update`, `tg_vo_credential_delete`,
     `tg_vo_credential_revoked_event`, `tg_vo_credential_rotated_event` (§14).
   - Lifecycle insert/state: `tg_vo_lifecycle_event_insert`, `tg_vo_lifecycle_event_identity_state`,
     `tg_vo_lifecycle_event_credential_state`, `tg_vo_lifecycle_event_rotation` (§12).
   - Acceptance audit: `tg_vo_acceptance_audit_insert` (the big `va.*` eligibility trigger),
     `tg_vo_acceptance_audit_update`, `tg_vo_acceptance_audit_delete` (§4).
   - Request audit: `tg_vo_request_acceptance_audit_insert` (§5; fires only on `accept = 1`).
   - Event link: `tg_vo_event_operator_insert`, `tg_vo_verification_event_update`,
     `tg_vo_verification_event_delete` (§6).
   - Audited-attempt immutability: `tg_vo_attempt_acceptance_update`,
     `tg_vo_attempt_acceptance_delete` (§8).
9. `PRAGMA foreign_key_check` (runner hook after the revision step); any violation ⇒ rollback.
10. Commit — only after step 9 is clean. Rollback requirement: **any** failure in steps 1–9
    (guard refusal, DDL error, FK violation, lock timeout) rolls back the entire revision;
    DDL is transactional under the existing runner, so the schema returns exactly to the
    0003-head snapshot. No partial 0004 state may ever be observable.

**Downgrade (0004 → 0003), exact refusal checks (spec §10)** — executed inside
`BEGIN IMMEDIATE`, **all before any destructive DDL**; any hit (or any failed query / missing
table) refuses the downgrade:

```sql
SELECT 1 FROM verification_operator_acceptance_audit LIMIT 1;
SELECT 1 FROM verification_operator_acceptances LIMIT 1;
SELECT 1 FROM verification_operator_requests WHERE accept = 1 LIMIT 1;
SELECT 1 FROM verification_output_claims WHERE claimed_by = 'operator' LIMIT 1;
SELECT 1 FROM verification_events WHERE operator_request_hash IS NOT NULL LIMIT 1;
SELECT 1 FROM verification_operator_identities LIMIT 1;
SELECT 1 FROM verification_operator_credentials LIMIT 1;
SELECT 1 FROM verification_operator_identity_events LIMIT 1;
```

If (and only if) all checks pass: drop 0004 triggers/indexes/tables and batch-reconstruct
`verification_events` back to its 0002/0003 shape (drop `operator_request_hash` + partial
index; restore `ix_ve_intent`), yielding the **exact previous (0003) schema snapshot** — the
planner already enforces this post-condition: `plan_downgrade` refuses on snapshot mismatch
(`migrations.py:722–726`) and `downgrade_database` re-verifies version row, integrity, FK check,
exact target snapshot, and row counts of non-dropped tables (`migrations.py:764–781`). No
history, claim, or event may be deleted or detached to make a downgrade pass.

---

## D. Atomic acceptance implementation

### Mapping spec order → `SqlUnitOfWork`

Today `flush()` writes: record inserts → attempt finishes → **operator requests** → verifier
claims → record CAS updates → new attempts → events, and *refuses* review→confirmed
(`sql_store.py:563–653`, guards 573–580). The E2.3.3 accept path changes the order and adds
rows; the verifier-only paths must keep working exactly as today.

| Step | Write | FK/trigger timing it satisfies |
|---|---|---|
| 1 | `verification_operator_acceptances` (key_hash, intent, accepted tuple) | `tg_voa_insert` (0003): record in `review`, accepted tuple = `seen_*`, pointer NULL or already = tuple. FK →request deferred |
| 2 | `verification_operator_acceptance_audit` (key_hash, operator_id, credential_id, source_attempt_id) | `tg_vo_acceptance_audit_insert` (§4): identity active+capable, credential unrevoked & owned, `last_result_attempt_id = source_attempt_id`, `seen_*` = accepted = source tuple, spec §7 `va.*` eligibility. FKs →acceptance/identity/credential/attempt immediate; →request deferred |
| 3 | `verification_operator_requests` (`accept=1`, expected/result versions, outcome `operator_resolved`, reason) | `tg_vor_insert` (0003) + `tg_vo_request_acceptance_audit_insert` (§5). Acceptance→request and audit→request deferred FKs still open until commit |
| 4 | Claim **only when permitted** (below) | `tg_voc_provenance` (0003) needs request + acceptance to exist ⇒ claim after step 3. Claim→record pointer FK deferred |
| 5 | `donation_verifications` CAS update (`row_revision`, state `review→confirmed`, `claimed_*` = accepted tuple, `confirmation_method='operator_reviewed'`; **`last_result_attempt_id` unchanged**) | `tg_dv_claim_update` (0003): first pointer assignment needs the step-4 operator claim (or pre-existing exact pointer); deferred pointer FK now satisfiable |
| 6 | `verification_events` (`actor='operator'`, `action='verification.review_resolved'`, `operator_request_hash = key_hash`, reason = request reason) | `tg_vo_event_operator_insert` (§6): full chain incl. `NEW.reason IS r.reason`, claim branch, `d.last_result_attempt_id IS a.source_attempt_id`. FK →request immediate (step 3 done) |
| 7 | Pre-commit invariant SELECTs (same transaction, after step 6, before commit) | Re-verify: record confirmed w/ exact pointer + method; acceptance/audit/request/claim/event chain consistent; §7 source-attempt fields unchanged; credential/identity still as authorized at step 2 (same-txn read). Any mismatch ⇒ raise ⇒ rollback |
| 8 | Commit | Deferred FKs (acceptance→request, audit→request, claim→pointer) checked here by SQLite |

**How flush changes:** staging gains acceptance/audit entries (new unit-of-work collections,
mirroring how `idempotency.new` stages requests today); the write loop becomes
acceptance → audit → request → (claim) → record update → event **for the operator-accept path
only**. Verifier confirmations keep today's order (request-less; claim cites finished attempt).
Decline keeps today's order minus acceptance/audit/claim (§E). The two `OperatorAcceptanceUnavailable`
guards are replaced by §D validation *inside* the same flush — the guard's fail-closed role is
preserved by making every validation failure raise before commit, never by skipping writes.

**Atomicity preservation:** everything stays in the one existing `_Transaction`
(`BEGIN IMMEDIATE`, `sql_store.py:681–754`): flush-then-commit on clean exit, whole-transaction
rollback on any exception, typed translation via `integrity.classify`. No new transaction
boundaries, no nested commits, no partial writes. Commit-outcome uncertainty (exception during
commit) is handled by §F reconciliation (same-key authenticated replay), never by blind retry
with a new key.

### Pointer-qualified claim reuse (binding rule; 0003 is frozen)

| Pre-existing state before accept | Action |
|---|---|
| No claim; record pointer unset | Insert new operator claim at step 4 (`claimed_by='operator'`, `operator_request`=this key_hash), then set pointer at step 5 |
| Claim exists for **this** intent, record pointer **already** equals the exact accepted tuple, and claim tuple = accepted tuple | **Reuse**: insert nothing; preserve original claim provenance (verifier or earlier operator). Step 5 retains the pointer unchanged |
| Claim exists (any provenance) but record pointer is **unset** | **Fail closed.** Raise typed conflict; roll back everything. Never repair/attach the pointer, never insert a duplicate (PK/`UNIQUE(intent_id)` would refuse anyway) |
| Pointer and claim disagree; pointer set but claim missing; claim belongs to another intent; claim tuple ≠ accepted tuple | **Fail closed** (typed conflict / invalid-state per §G), rollback |

Reuse is never inferred from claim existence alone — the already-set exact pointer is the
qualifying condition (spec §9 items 1–5; audit §6). A verifier-owned claim being reused must
trace to a valid finished applied confirmed attempt with the exact tuple (0003 provenance).

---

## E. Accept and decline behavior

### Accept (`accept=1`) — state-transition matrix

Preconditions (all checked inside the transaction, auth first per §F): authenticated active
identity with capability + unrevoked credential; record exists, state `review`,
`version = expected_version`; `acceptable_identity(record)` (exact candidate = `seen_*`, pool 4,
well-formed, not an ambiguous review reason); source attempt = `last_result_attempt_id`,
finished, same intent, exact tuple, spec §7-eligible; claim rule (§D) satisfied.

| Row | Writes | Record result |
|---|---|---|
| New operator claim needed & permitted | acceptance, audit, request, claim, record update, linked event | `confirmed`, version+1, pointer set, method `operator_reviewed` |
| Pointer-qualified reuse (verifier or prior operator claim) | acceptance, audit, request, record update (**pointer retained**), linked event; **no claim insert** | `confirmed`, version+1, pointer unchanged |
| Any precondition fails | **nothing** (whole-txn rollback; idempotency key not consumed) | unchanged `review` |

### Decline (`accept=0`) — state-transition matrix

| Aspect | Behavior |
|---|---|
| Acceptance row | **None** |
| Acceptance audit row | **None** (audit is accept-only; `tg_vo_request_acceptance_audit_insert` fires only on `accept=1`) |
| Request row | Yes: `accept=0`, `result_state='expired'`, `result_version = expected_version+1`, outcome `operator_resolved`, reason = record's review reason |
| Claim | None created; pre-existing claim/pointer (if any) untouched — claims are never released |
| Record update | `review → expired`, version+1, method/pointer unchanged |
| Event | `review_resolved` event with **`operator_request_hash IS NULL`** (spec §6: decline event carries no hash); trigger `tg_vo_event_operator_insert` does not fire for NULL hash |
| Preconditions | Same authentication (§F) and record/version checks; no tuple/source-attempt eligibility required (there is no accepted tuple) |

**Known provenance limitation (must be documented, not papered over):** because decline events
carry no `operator_request_hash` and no audit row exists, a decline event is attributable only
through the request row's (intent, expected/result version, reason, time) correspondence — it is
**not uniquely bound** to one request at the schema level when equivalent decline requests for
the same intent/version exist. Stage 1 must not claim unique request attribution for declines;
the API/service may correlate by version+time for display, labeled as correlation, not proof.
(Accept events, by contrast, are uniquely linked: partial unique index on
`operator_request_hash`.)

---

## F. Authentication and idempotency

### Credential parsing, digest, lookup (exact; architecture §6)
1. Transport: provisional header (Gate 5 approval) carrying the bearer value. Identity is
   **never** client-supplied (no `X-Operator-ID`, no body field).
2. Parse: require exact prefix `vcop1_`; payload exactly 43 chars from the base64url alphabet;
   strictly decode to **exactly 32 bytes**; re-encode unpadded base64url and require
   byte-for-byte equality with the supplied payload (rejects non-canonical forms). Any failure
   ⇒ generic 401, no DB write, no replay lookup.
3. Digest: `SHA256(ASCII("VEILCARE:operator-bearer:v1") ‖ 0x00 ‖ secret_bytes)` over the
   **decoded bytes** (not the text); stored form is 64 lowercase hex chars. Store only this.
4. Lookup by exact digest in `verification_operator_credentials`. Require **exactly one** row
   (global unique index `ux_vo_credential_digest` incl. revoked rows makes duplicates
   impossible in well-formed data; zero or >1 ⇒ fail closed, same generic 401).
5. Lifecycle checks, **inside the acceptance transaction**: credential `revoked_at IS NULL`;
   its `operator_id` resolves to exactly one identity; that identity is `status='active'` and
   `acceptance_capability=1`. Revoked identity/credential are terminal (triggers enforce;
   no reactivation path exists in service or CLI).
6. Compare in constant time where applicable; never log the raw credential, digest, or key.
   Failure responses/logs must not reveal whether an identity/credential exists.

### Lifecycle operations (CLI only; `local_admin` actor; spec §§12–14 triggers backstop)
- **Bootstrap**: dedicated local CLI, interactive TTY, explicit typed confirmation
  (`PROVISION FIRST OPERATOR` per architecture §6), single-use (refuses if any identity row or
  lifecycle history exists), generates opaque IDs + 32-byte secret in-process, persists
  identity + credential digest + `first_operator_bootstrapped` event in one `BEGIN IMMEDIATE`
  txn, displays secret **once after commit**. No argv/env secret input; no startup provisioning.
- **Disable/enable**: `active↔disabled` (capability flips with status per §2.1 CHECK);
  disabled ⇒ generic 401 until explicitly re-enabled.
- **Revoke identity**: `active|disabled → revoked`, terminal. **Revoke credential**:
  unrevoked → revoked (sets `revoked_at`), terminal, digest permanently burned.
- **Rotate credential**: only when the identity remains authorized (active + capable, not
  revoked); mints replacement and revokes old in **one** transaction; no overlap window;
  `replaces_credential_id` chain enforced by trigger/index. Rotation after a lost bootstrap
  secret is the recovery path for the *same* identity — identity replacement is out of scope.
- Every operation: explicit confirmation, one permanent lifecycle event, revision increments,
  no deletion of history, `BEGIN IMMEDIATE` serialization with acceptance transactions.

### Idempotency (authenticate before replay — binding order)
1. Authenticate + authorize (§F steps 2–5) **first**, inside the transaction. Unauthenticated
   callers never reach replay lookup and learn nothing from it.
2. Compute `key_hash = SHA256(raw_key)` (existing `idempotency.py` format/entropy rules
   unchanged); raw key never stored or logged.
3. Replay rules (`verification_operator_requests` PK `key_hash`, unchanged schema):
   - Existing row **and** same authenticated `operator_id` **and** canonical request identical
     (intent, `accept`, `expected_version`, accepted tuple for accepts) ⇒ return stored outcome
     (200-class replay); no new writes.
   - Existing row with different actor, or same actor with changed intent/decision/version/
     tuple ⇒ typed conflict (409-class, §G); no writes; no adoption.
   - **No identity-less historical adoption:** rows created before 0004 (or by legacy paths)
     have no operator attribution; they can never be replayed/adopted as operator acceptances.
     An accept-shaped historical event/request without audit fails preflight/upgrade checks
     rather than being retro-attributed.
4. Uncertain commit: client retries with the **same** key + credential; step 3 either replays
   the committed outcome or reports conflict — reconciliation, never a second acceptance.

---

## G. API implementation

Approved status mapping for the **new operator endpoint only** (route name, payload fields,
public error-code names remain **provisional** until Gate 5 approval):

| Status | Condition |
|---|---|
| 400 | Malformed request (bad JSON/schema, malformed idempotency key format, invalid field types/values) — refused before auth domain work; supplied values never echoed |
| 401 | Missing, malformed, unknown, disabled, or revoked credential; credential for disabled/revoked/incapable identity — one generic response, no existence oracle, no writes, no replay |
| 404 | Intent not found (after successful authentication) |
| 409 | Expected client-resolvable conflicts: not in `review`, version mismatch (`state_changed`), idempotency key reused with different actor/request, output already claimed / claim-pointer mismatch (fail-closed reuse cases), identity-required (no acceptable exact candidate) |
| 500 | Unexpected persistence/integrity/invariant failures: `verification_state_invalid`, `verification_integrity_violation`, unknown integrity classification, store-unavailable-as-bug errors |
| 503 | Temporary SQLite unavailability: busy/locked, store unavailable/not persistent, acceptance disabled/unconfigured (capability flag off or service unwired) |
| 200 | Successful accept/decline or authenticated same-actor replay (success shape provisional) |

Rules:
- **Donor recheck mapping unchanged.** `routers/verification.py` `_STATUS_BY_CODE` and its
  422 conventions for the recheck route are not modified; the new route uses its own mapping
  table. (Known tension, resolved at Gate 5 by scoping: current shared map sends unmapped
  codes — incl. `not_in_review`, `state_changed`, `idempotency_key_reused` — to 503; the new
  route must map them per the table above without changing recheck behavior.)
- Disabled by default: capability flag off ⇒ 503 before credential processing; service `None`
  ⇒ 503. Enabling requires both flag and (separate-task) wiring — Stage 1 enables neither.
- Ordering: malformed (400) → authenticate (401) → intent lookup (404) → domain/idempotency
  (409/200) → persistence failures (500/503). No raw credential, raw key, digest, tuple, SQL,
  or driver text in responses or logs, at any status.
- The request may carry the exact output tuple (provisional payload); the server still
  compares it against persisted `seen_*`/source attempt/acceptance and fails closed on mismatch.

---

## H. Retention and downgrade

**Retention exclusion (exact predicate, spec §8)** — added to the single selection function
`_select(conn, cutoff)` in `retention.py` (currently lines 88–123), so it applies identically
to the read-only dry-run selection (`select_prunable`) and to the locked transactional recheck
(`prune_verification` recomputes `_select` inside `BEGIN IMMEDIATE`, lines 207–212):

```sql
AND va.attempt_id NOT IN (
  SELECT source_attempt_id
  FROM verification_operator_acceptance_audit
  WHERE source_attempt_id IS NOT NULL
)
```

The exclusion is unconditional: an audited source attempt is never eligible, even after it
stops being the record's current `last_result_attempt_id` pointer. `_delete()`'s existing
guards and FK enforcement are secondary backstops only; spec §8 triggers
(`tg_vo_attempt_acceptance_update/delete`) make audited-attempt mutation fail at statement time
regardless of retention path.

**Downgrade:** §C lists the eight exact refusal checks (spec §10) and the planner contract:
0004 declares `DOWNGRADE_TABLES` (the four new tables) so `_downgrade_steps` accepts the step
(`migrations.py:687–695`); `plan_downgrade` refuses on non-empty declared tables, snapshot
mismatch, integrity/FK problems (dry-run); the migration's own `downgrade()` re-runs the §10
semantic checks (incl. `accept=1` requests, operator claims, linked events — conditions a
table-emptiness check cannot express) inside the transaction before destructive DDL; success
restores the exact 0003 snapshot, verified by `downgrade_database` (version row, integrity,
FK check, snapshot equality, unchanged row counts elsewhere).

---

## I. Verification strategy

**Disposable source-only checkout** (the only environment any test/migration may run in):
copy of tracked source **excluding `backend/.data/` entirely** (no `veilcare.db`, no
`issuer_key.jwk.json`, no backups); fresh venv/dependencies from lockfiles; all databases are
synthetic SQLite files under pytest tmp dirs created via `make_settings(tmp_path)` /
`upgrade_database(...)`. Rationale (audit §9): in the real checkout the autouse fixture reads
the protected DB bytes for its fingerprint, so *no test run is safe there* — this is a
pre-existing property of the guard, not something Stage 1 weakens or bypasses. In the
disposable checkout the fingerprint is over a nonexistent path (`None`) and the `sqlite3.connect`
patch still refuses any real-DB path. Suites may run migration/CLI code only against tmp URLs.

**Focused tests (none run in this planning task):**

| Area | Coverage |
|---|---|
| Migration constraints & triggers | 0004 upgrade from 0003 head on synthetic DB; every spec §11 invariant row exercised by a failing raw-SQL write; unknown-`verification_events`-trigger guard refuses; FK check clean; rollback leaves exact 0003 snapshot on induced failure; frozen-DDL equality models↔migration |
| Identity lifecycle | Bootstrap single-use + confirmation + TTY refusal; disable/enable; revoke terminal (all transitions from `revoked` refused); exactly-one-event-per-transition; lifecycle immutability; second-identity insert refused |
| Credential rotation/revocation | Rotate only for authorized identity; old revoked atomically, no overlap; digest reuse refused (incl. vs revoked); revoke without replacement ⇒ 401; revoked credential/identity never reactivatable; rotation chain triggers/indexes |
| Authentication before replay | Valid replay + revoked/disabled credential ⇒ 401 with **no** replay disclosure and no writes; malformed/non-canonical `vcop1_` forms ⇒ 401; digest-vector tests for the exact domain-separated construction; no raw secret/key in DB rows, responses, or logs |
| Accept/decline atomicity | §E matrices: accept writes exactly {acceptance, audit, request, claim?, record, linked event}; decline writes exactly {request, record, unlinked event} and no acceptance/audit; induced failure at each step ⇒ zero rows written, record unchanged |
| Claim reuse & pointer mismatch | All four §D rows; verifier-claim reuse on reconfirmation; prior-operator-claim reuse; claim-exists-pointer-unset fails closed; cross-intent claim fails closed |
| Concurrency | Two concurrent accepts (same intent, different keys): exactly one commits, other gets typed 409/busy; accept vs revoke race serialized by `BEGIN IMMEDIATE` (revoke-first ⇒ 401/rollback); accept vs recheck race ⇒ one wins via CAS/busy, no partial state; process-termination test mirroring existing claim-worker pattern (kill after claim insert, before commit ⇒ nothing persists) |
| Trigger & integrity failures | Each new trigger's `RAISE(ABORT)` message classifies to the intended typed error via updated `integrity.py`; unknown failures ⇒ 500-class `verification_integrity_violation`; driver text never surfaces |
| Retention | Audited attempt excluded from dry-run selection **and** locked recheck digest; exclusion survives pointer moving on; unaudited eligible attempts still pruned; `tg_vo_attempt_acceptance_*` refuses manual update/delete |
| Downgrade refusal | Each §10 condition independently blocks downgrade (dry-run and confirmed); clean 0004 (empty new tables, no accept history) downgrades to exact 0003 snapshot; row counts of preserved tables unchanged |
| API status mapping | Full §G matrix via `TestClient`: 400/401/404/409/500/503 + 200 replay; disabled-by-default ⇒ 503 with zero writes; donor recheck regressions pass unmodified |

---

## J. Implementation gates

Each gate: separate review checkpoint. **Stop condition = hard stop**: do not proceed to the
next gate; report and await direction. No gate authorizes production wiring/activation.

### Gate 1 — Migration and model parity
- **Work:** matrix rows 1, 2, 13 (0004 + models + frozen hashes). Acceptance path still absent;
  `supports_operator_acceptance` stays `False`.
- **Acceptance criteria:** upgrade 0003→0004 on synthetic DB succeeds; post-step
  `foreign_key_check` clean; unknown-trigger guard refuses a doctored DB; induced mid-DDL
  failure rolls back to exact 0003 snapshot; `create_all` snapshot == migrated-head snapshot;
  frozen 0004 DDL hashes recorded; downgrade of empty 0004 restores exact 0003 snapshot.
- **Stop if:** any spec SQL cannot be expressed as written; snapshot parity fails; batch
  reconstruction alters any pre-existing column/index semantics; 0003 would need modification.

### Gate 2 — Identity and credential lifecycle
- **Work:** rows 5, 6, 11, 15 (+ integrity messages for lifecycle triggers).
- **Acceptance criteria:** §F parse/digest vectors pass (incl. non-canonical rejection);
  bootstrap is TTY+confirmation+single-use; disable/enable/revoke/rotate matrix matches
  spec §§12–14 (revoked terminal; rotation same-identity-only, atomic, no overlap); lifecycle
  events immutable and exactly-one-per-transition; `IS 0` NULL-bypass regression covered;
  no secret in argv/env/logs/DB; §I lifecycle tests green in disposable checkout.
- **Stop if:** lifecycle rules need schema changes beyond spec; secret-handling cannot meet
  the one-time-display/no-persistence rules; any test needs the real checkout or protected files.

### Gate 3 — Atomic acceptance persistence
- **Work:** row 3 + row 18 updates to refusal-expecting tests; `integrity.py` completed for
  acceptance-path triggers.
- **Acceptance criteria:** §D order implemented; §E accept matrix exact (incl. claim-reuse
  rows and fail-closed pointer cases); spec §7 eligibility enforced identically in both
  triggers (raw-SQL probes for each matrix row); rollback-at-each-step ⇒ zero writes;
  pre-commit SELECTs present; concurrency tests pass; `supports_operator_acceptance` flipped
  only with the full path in place — if any criterion is unmet, flag stays `False`.
- **Stop if:** 0003 triggers force an order different from §D; reuse requires pointer repair;
  atomicity needs a second transaction; any §7 branch is ambiguous against `contract.py`/
  `state.py` (resolve from source, never by broadening eligibility).

### Gate 4 — Verification service integration
- **Work:** row 4 (`resolve_review` extension, auth-before-replay, typed errors).
- **Acceptance criteria:** authenticate-before-replay proven by tests (incl. revoked-credential
  replay attempt ⇒ generic 401, no disclosure); same-actor/canonical replay returns stored
  outcome; changed actor/request ⇒ 409-class conflict; no identity-less adoption of historical
  rows; decline path works with tuple/source checks skipped as specified; uncertain-commit
  reconciliation via same-key retry demonstrated; in-memory store behavior for existing
  service tests unchanged or explicitly re-specified.
- **Stop if:** auth-before-replay cannot be honored within the existing transaction shape;
  replay semantics would leak operator existence; decline would require acceptance/audit rows.

### Gate 5 — API and error mapping
- **Work:** rows 8, 9, 10 (route, schemas, default-off flag). **Route name, payload fields, and
  public error-code names are provisional until approved at this gate's review** — implementation
  proceeds against the approved §G status mapping with those names marked provisional in code/docs.
- **Acceptance criteria:** full §G matrix green via `TestClient`; flag off / service unwired ⇒
  503-class refusal with zero writes; malformed ⇒ 400 before domain work; no secret/tuple/SQL
  leakage anywhere; donor-recheck suite passes **unmodified** (its mapping untouched).
- **Stop if:** route/payload names cannot be approved without architecture change; mapping
  requires altering recheck behavior; disabled-by-default cannot be guaranteed.

### Gate 6 — Retention and downgrade
- **Work:** rows 7, 13 (retention predicate; downgrade refusal tests).
- **Acceptance criteria:** dry-run and locked-recheck selections both exclude audited attempts
  (digest-stable); manual update/delete of audited attempt refused by triggers; each §10
  downgrade condition independently refuses (dry-run and confirmed paths); empty-0004 downgrade
  restores exact 0003 snapshot with preserved row counts; pre-0004 prune behavior otherwise
  unchanged.
- **Stop if:** exclusion cannot live in the single `_select` path; downgrade would need to
  delete/detach any history; snapshot equality fails after downgrade.

### Gate 7 — Disposable verification and independent audit
- **Work:** full §I suite in a fresh disposable source-only checkout (no `.data`, no key, no
  protected DB); independent review of the complete diff.
- **Acceptance criteria:** entire backend suite green from a clean checkout; evidence reviewed
  gate-by-gate against this plan; production-inertness re-verified (`verification_service`
  still `None` in production wiring, flag default off, no startup provisioning, legacy token
  untouched, 0003 byte-identical); secrets audit (no raw credential/key in code, tests fixtures
  use synthetic values only, logs clean).
- **Stop if:** any test requires the protected checkout; any production behavior changed beyond
  row 7's conservative retention; review finds spec deviations. **Gate 7 completion does not
  authorize activation** — production wiring/enablement remains a separate decision.

---

## K. Conflicts and unresolved items

**No unresolved architectural blockers.** Fixed by the task constraints + approved architecture:
bootstrap = local CLI with explicit confirmation; no legacy-token reuse; single-operator MVP,
no roles; `vcop1_` 32-byte credentials with domain-separated SHA-256 digests **only**;
auth-before-replay; revoked = terminal for identity and credential; rotation only for
still-authorized identities; no automatic replacement identity; production acceptance disabled
and unwired throughout Stage 1.

**Spec ↔ source conflicts found (documented, not silently resolved by changing architecture):**

1. **HTTP mapping scope (resolved by scoping, needs Gate-5 vigilance).** The approved
   400/401/404/409/500/503 mapping differs from current router conventions (422s; unmapped
   codes default 503, incl. `not_in_review`/`state_changed`/`idempotency_key_reused`). Stage 1
   applies the approved mapping **only** to the new endpoint; recheck behavior is frozen.
   If reviewers later require one global mapping, that is an architecture change, not a
   Stage 1 edit.
2. **`verification_state_conflict` status tension (audit §8).** Current code maps it to 409;
   architecture treats unexpected state conflicts as 500-class. Resolution for Stage 1: the
   new endpoint maps *expected client-resolvable* conflicts to 409 and *unexpected*
   integrity/invariant failures to 500 per §G, with the classification coming from
   `integrity.classify` kinds — recheck's existing 409 stands. Gate 5 review must confirm
   the per-kind table before coding.
3. **Decline provenance is weaker than accept provenance by design** (§E): decline events are
   unlinked (`operator_request_hash IS NULL`) and unattributable to a unique request at schema
   level. Documented limitation; not a Stage 1 defect to "fix" without architecture approval.
4. **`_select` operates on pre-0004 schema in existing DBs.** The new predicate references
   `verification_operator_acceptance_audit`; retention already refuses non-current schemas
   (`_require_current`), so no compatibility path is needed — but Gate 6 tests must cover
   running prune against a 0003-head DB (refused as not-current) and a 0004-head DB.
5. **Test guard reads protected bytes in the real checkout** (audit §9, pre-existing). Stage 1
   neither weakens nor relies on bypassing it; all execution happens in the disposable
   checkout. Recorded here so no gate is mistakenly run in-place.
6. **Existing-DB trigger proof (spec §6 prerequisite).** Migration source proves the
   *built-by-migrations* inventory (no `verification_events` triggers); it cannot prove a
   deployed file free of manual triggers. Operationalized as the Gate 1 fail-closed inventory
   guard — an explicit runtime check, not an assumption. This is the one item that remains a
   per-deployment prerequisite at upgrade time, by design.

**Provisional until Gate 5 approval (not blockers):** route path/name, request/response field
names, public error-code strings, credential transport header name, capability-flag env var
name, proposed filenames marked *(proposed)* in §B.

---

## L. Safety confirmation for this planning task

This document is the only file created by this task. No application code, migration, test,
configuration, or other document was modified; migration 0003 untouched. `backend\.data\veilcare.db`
and `backend\.data\issuer_key.jwk.json` were not opened, read, hashed, copied, backed up, or
accessed; no code path that could touch them was invoked. No tests, services, application
startup, migrations, or database commands were run. No Git staging, commit, push, reset, clean,
or metadata change was made. Production operator acceptance was not enabled or wired.
