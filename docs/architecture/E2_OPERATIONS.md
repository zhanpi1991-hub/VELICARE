# Database operations (Phases E2.1 and E2.2)

How VEILCARE's database schema is versioned, and the explicit procedures for adopting, backing up,
upgrading, downgrading, pruning and restoring a database. SQLite only. Nothing here touches a wallet,
keys or the network. Every procedure below was exercised only on temporary synthetic test databases;
none has been run on the demo database.

Design: `E2_DATABASE_PERSISTENCE_DESIGN.md`; plans: `E2_1_IMPLEMENTATION_PLAN.md`,
`E2_2_IMPLEMENTATION_PLAN.md` (as-built notes in its §15).

Revisions: `0001_baseline` (E2.1) and `0002_verification_state` (E2.2, head).

## 1. What happens at startup

`create_app` calls `app.migrations.ensure_schema` before anything else touches the database:

| Database | Startup |
|---|---|
| File missing, empty, or with no tables | Created from the migrations (up to head), then seeded. |
| At the code's head revision | Starts normally. |
| No `alembic_version` table (created before E2.1) | **Refuses**: `database_not_adopted`. |
| At an older known revision | **Refuses**: `database_behind`. |
| At a revision this code does not know | **Refuses**: `database_revision_unknown`. |
| `alembic_version` without exactly one row | **Refuses**: `version_table_invalid`. |
| Not SQLite, in-memory, or a URI-style URL | **Refuses**: `unsupported_database`. |
| Not readable as SQLite | **Refuses**: `database_unreadable`. |
| Folder missing or not writable (new database) | **Refuses**: `database_unavailable`. |

The checks for an existing database open it read-only (`mode=ro`). A refused start leaves the file
byte-for-byte unchanged, which the tests check. The error names the database by file name only, and
says what to do next. **Startup never upgrades, stamps, adopts, downgrades or prunes an existing
database** (a test makes downgrade and prune fail if startup called them, and checks that only
`db_admin` calls them).

Application connections run with `PRAGMA foreign_keys = ON` (decision D1). This checks new writes
only. Rows stored before enforcement are not re-validated; `db_admin check` reports them.

## 2. Expected behaviour for the existing demo database

`backend/.data/veilcare.db` was created before E2.1. A read-only inspection at planning time found
that its schema is identical to `0001_baseline`, that it passes `integrity_check` and that it has no
foreign-key violations. It has no version table, so **after E2.1 the backend refuses to start on it**
with `database_not_adopted` until it is adopted. It has **not** been adopted or backed up: that needs
separate approval.

Options:

* adopt it (§3) **and then upgrade it** (§5), which keeps its data. Adoption alone is not enough
  for E2.2 code: an adopted database is at `0001_baseline`, and startup refuses it with
  `database_behind` until it has been upgraded to `0002_verification_state`; or
* point the backend at a new database: `VEILCARE_DATABASE_URL=sqlite:///C:/path/new.db`. A missing
  file is created and seeded; the demo database stays untouched.

## 3. Adopting a pre-E2.1 database (explicit, not run by the application)

Run from `backend/`, with the backend **stopped**:

```powershell
.\.venv\Scripts\python.exe -m app.db_admin status                    # read-only
.\.venv\Scripts\python.exe -m app.db_admin check                     # read-only preflight
.\.venv\Scripts\python.exe -m app.db_admin adopt-baseline            # read-only dry run
.\.venv\Scripts\python.exe -m app.db_admin adopt-baseline --confirm  # backup, then adopt
```

`adopt-baseline --confirm` stops at the first failure, in this order:

1. Refuse if the database already has a version (`already_versioned`) or does not exist
   (`nothing_to_adopt`).
2. Read-only preflight, all of which must pass (`adoption_preflight_failed` otherwise):
   * `PRAGMA integrity_check` is `ok`;
   * `PRAGMA foreign_key_check` finds nothing (reported as table and count, never row contents);
   * the schema equals `0001_baseline` exactly: the CREATE TABLE text, columns, indexes and foreign
     keys of every table, with no extra or missing objects. The baseline is built in a throwaway
     temporary database for the comparison.
3. Verified backup (§4). If it fails (`backup_failed`), nothing else happens.
4. One `BEGIN IMMEDIATE` transaction creates `alembic_version` with the single row
   `0001_baseline`. If another process holds the database: `database_locked`; nothing changed.
5. Read-only verification: the version row, integrity, unchanged row counts, unchanged schema of the
   existing tables.

Adoption never creates, alters or drops an existing table and never changes a row. It never repairs
anything: a failed preflight must be investigated, not forced.

**After adoption the database is at revision `0001_baseline`, not at the code's head.** With E2.2
code the backend still refuses to start on it (`database_behind`; the refusal says to run the
upgrade). Bringing it to `0002_verification_state` is a second, separate and explicit step with its
own dry run, confirmation and verified backup (§5), backend still stopped:

```powershell
.\.venv\Scripts\python.exe -m app.db_admin upgrade            # read-only dry run
.\.venv\Scripts\python.exe -m app.db_admin upgrade --confirm  # backup (pre-upgrade-...), then upgrade
.\.venv\Scripts\python.exe -m app.db_admin status             # expect: current
```

Adoption never upgrades, and the upgrade never adopts: each needs its own `--confirm`, and each
makes its own verified backup first. Neither is run by the application.

## 4. Backups

```powershell
.\.venv\Scripts\python.exe -m app.db_admin backup --confirm
```

* SQLite's online backup API is used, reading the source through a read-only connection.
* Destination: `backups/` next to the database (for the demo DB, `backend/.data/backups/`, which is
  git-ignored), named `<db>-<UTC timestamp>-<label>.db`.
* An existing file is never overwritten.
* Verified after copying: `integrity_check`, `foreign_key_check`, and row counts equal to the
  source's.
* A manifest line is appended to `backups/manifest.txt`: timestamp, file name, SHA-256, source file
  name, label and total row count. It contains no data and no full paths.
* Backups contain the same data as the database. Keep them where the database is; do not copy them
  elsewhere.

`adopt-baseline --confirm`, `upgrade --confirm`, `downgrade --confirm` and
`prune-verification --confirm` make their own backup first (labels `pre-adoption`,
`pre-upgrade-<revision>`, `pre-downgrade-<revision>`, `pre-prune`).

**Backups are sensitive.** From E2.2 on a backup contains verification history: transaction ids,
output indexes, mined heights, review reasons and timestamps of every attempt, plus the SHA-256
hashes of operator idempotency keys. In the tests these are synthetic values; in any later real
deployment they would be real payment identifiers that link donations to the chain. A backup made
before a prune still holds every pruned row. Treat backups exactly like the database: same machine,
same access, no copies to chat, tickets or cloud storage. Deleting old backups is a manual decision;
nothing deletes them.

## 5. Upgrades (from E2.2 on)

```powershell
.\.venv\Scripts\python.exe -m app.db_admin upgrade            # says what it would do
.\.venv\Scripts\python.exe -m app.db_admin upgrade --confirm  # backup, then upgrade
```

Each run is **one** transaction started with `BEGIN IMMEDIATE`. Foreign-key enforcement is off
during the run, because batch mode recreates tables and SQLite cannot switch the setting inside a
transaction. `PRAGMA foreign_key_check` runs after every revision step, and any violation rolls back
the entire run (`foreign_key_violation`). A revision that raises also rolls back everything,
including its DDL.

Upgrading an E2.1 database (at `0001_baseline`) to `0002_verification_state` creates four empty
tables, their indexes and one trigger. It does not change any existing table or row; the existing
`donation_intents.status` column is not touched (decision U9). After the upgrade the application
starts normally; until then it refuses with `database_behind`. Procedure, backend stopped:

```powershell
.\.venv\Scripts\python.exe -m app.db_admin status
.\.venv\Scripts\python.exe -m app.db_admin check
.\.venv\Scripts\python.exe -m app.db_admin upgrade            # dry run
.\.venv\Scripts\python.exe -m app.db_admin upgrade --confirm  # backup, then upgrade
```

## 6. Rollback and restore

* **Code rollback after adoption.** Code from before E2.1 runs `create_all`, which ignores the extra
  `alembic_version` table, so no database change is needed. This is tested.
* **Restore a backup** (needs approval each time; not automated):
  1. stop the backend;
  2. check the backup's SHA-256 against `backups/manifest.txt`;
  3. rename the current database to `<name>.replaced-<timestamp>`; never delete it;
  4. copy the backup into place under the database's name;
  5. run `db_admin status`.
* `0001_baseline` cannot be downgraded: that would drop every table. Its `downgrade()` raises, and
  `db_admin downgrade` refuses `base` or any target below the baseline.
* `0002_verification_state` can be downgraded only while its tables are empty (§8). Once
  verification data exists, the only way back to an E2.1 schema is restoring the backup taken before
  the upgrade, which also discards everything written since.
* `0003_output_claims` can be downgraded only while `verification_output_claims` and
  `verification_operator_acceptances` are empty (§7). Claims are permanent: once one exists, the
  only way back is restoring the backup taken before the upgrade.

## 7. Upgrading to `0003_output_claims` (E2.3.1)

`0003_output_claims` adds two tables (`verification_output_claims`,
`verification_operator_acceptances`), one index (`ux_dv_claim_pointer`) and fifteen triggers. It does
not alter or rebuild any existing table. From then on the database itself refuses: a second claim
on an output, a second claim for an intent, a claim without matching provenance, a confirmed record
without a matching claim, a claim pointer set by any update that does not enter `confirmed`, a
changed claim pointer, entering `confirmed` from a state the service never confirms from (the
verifier confirms only from `awaiting_payment` / `pending`, an operator only from `review`), any
update or deletion of a claim, operator acceptance or operator request, and identity values with the
wrong SQLite storage class (BLOB, REAL, out of range).

**Foreign keys.** Some of these rules are foreign keys, two of them deferred (checked at COMMIT): a
claim must match its record's `claimed_*` pointer, and an operator acceptance must have its operator
request. SQLite enforces foreign keys **only on connections that set `PRAGMA foreign_keys = ON`**;
its default is OFF. Every connection this application and `db_admin` open sets it (migrations run
with it off, as SQLite requires for table rebuilds, and run `PRAGMA foreign_key_check` after every
step instead). Another program that opens the file with the default, such as the `sqlite3` shell, can
still commit an orphan claim or acceptance. Startup and `db_admin check` therefore look for such rows
and refuse with `claim_integrity_violation` (table names and counts only, never row contents). This
**detects** a violation that is already in the file; it cannot stop such a program from writing one
later, between checks. Do not edit the rows: investigate, and restore a verified backup taken before
the change.

A database that another process has locked is reported as `database_locked` (stop the other
program and retry), not as unreadable; only a file SQLite cannot read is `database_unreadable`.

The upgrade **refuses** (code `upgrade_refused_reconciliation_required`, nothing changed) when the
database already holds data it cannot take over safely:

| Category | Meaning |
|---|---|
| `confirmed_records`, `claimed_pointers`, `confirmation_methods` | an existing confirmation; a claim would have to be invented for it |
| `malformed_seen_identity`, `malformed_claimed_identity`, `malformed_attempt_identity` | an identity value with the wrong storage class or range |
| `unsupported_operator_requests` | an accepting request, or one whose result does not match its decision |
| `existing_claim_objects` | a table, index or trigger with a name this revision creates already exists |

The check runs read-only before the backup (`db_admin upgrade`, with or without `--confirm`) and
again inside the migration transaction, so a row written in between still aborts the upgrade.
Claims are never reconstructed and nothing is repaired or deleted automatically. The dry run lists
the affected intent ids per category; investigate them and, where needed, restore a verified backup
taken before they were written. Procedure, backend stopped:

```powershell
.\.venv\Scripts\python.exe -m app.db_admin status
.\.venv\Scripts\python.exe -m app.db_admin upgrade            # preflight; lists refused data
.\.venv\Scripts\python.exe -m app.db_admin upgrade --confirm  # preflight, backup, then upgrade
```

**Limits.** The triggers bind every writer that leaves them in place, not someone who can edit the
file and drop them; the foreign keys bind only writers with foreign keys on (above).
`PRAGMA foreign_key_check`, run by startup and `db_admin check`, then reports a claim whose record
pointer was changed or an orphan claim or acceptance.
Serialisation of concurrent writers relies on SQLite file locking on one host with a local file
system. Claims cover the wallet-verified path only: a legacy `testnet_manual` confirmation is not
checked against them, so exclusivity across both paths is not guaranteed (Phase E2.4). A claim
records what the verifier or an operator accepted; it is only as trustworthy as that evidence. The
application cannot independently prove that a wallet database is truthful merely because it opens it
read-only, and SQLite transactions do not solve a compromised wallet database or an untrusted
lightwalletd server.

## 8. Downgrade (E2.2, decision U8)

```powershell
.\.venv\Scripts\python.exe -m app.db_admin downgrade --to 0001_baseline            # dry run
.\.venv\Scripts\python.exe -m app.db_admin downgrade --to 0001_baseline --confirm  # backup, then downgrade
```

`--to` is required. Without `--confirm` the command is read-only and prints what would be undone and
which tables would be dropped. With `--confirm` it stops at the first failure:

1. **Plan, read-only.** Refused unless all of these hold (nothing changed, no backup made):
   * the database is at a revision this code knows (`database_*` codes as at startup);
   * the target is an earlier revision of it; `base` or an unknown target: `downgrade_target_invalid`;
   * every revision to undo declares the tables it drops (`DOWNGRADE_TABLES`), has a single parent,
     and is not the baseline; otherwise `downgrade_unsafe`;
   * `integrity_check` is `ok` and `foreign_key_check` finds nothing; otherwise `downgrade_unsafe`;
   * the schema exactly equals that revision's (columns, indexes, foreign keys, triggers): an extra
     index, a changed column or anything else unexpected means a safe rollback cannot be established
     (`downgrade_unsafe`);
   * every table to be dropped is empty; otherwise `downgrade_refused_data_present`, naming the
     tables. **Verification history and operator idempotency records are never deleted to make a
     downgrade possible**; there is no force option.
2. **Verified backup** (`pre-downgrade-<revision>`). If it fails, nothing else happens.
3. **One `BEGIN IMMEDIATE` transaction** runs the migration's `downgrade()`, which counts the rows
   again inside the transaction and raises if any exist. A row written between step 1 and step 3
   therefore rolls everything back (`downgrade_failed`, backup kept). Another process holding the
   lock: `database_locked`, nothing changed.
4. **Verification, read-only:** the version is the target, integrity and foreign keys pass, the
   schema equals the target revision's, and every remaining table has the row count the backup has.
   Any difference: `downgrade_verification_failed`; restore the backup (§6).

Repeating it once at the target prints "Nothing to do" and makes no backup. A downgraded database is
refused at startup by E2.2 code (`database_behind`) until it is upgraded again; code from E2.1 runs
on it.

Limitations: only empty tables can be dropped, so in practice downgrade is for a database that was
upgraded and never used for verification. It does not undo data, only schema.

## 9. Pruning verification attempts (E2.2, decision U6)

```powershell
.\.venv\Scripts\python.exe -m app.db_admin prune-verification                                # dry run
.\.venv\Scripts\python.exe -m app.db_admin prune-verification --confirm --digest <64 hex chars>
```

Never automatic, never scheduled, never run at startup or in the background. Run it with the backend
stopped.

**What can be deleted.** Only rows of `verification_attempts`, and only an attempt for which every
one of these holds:

* it did not change anything: its outcome is not `applied` and it recorded no state transition;
* its intent's verification state is final (`confirmed` or `expired`);
* its intent has no attempt in flight;
* it is not the record's `last_attempt_id`, `last_result_attempt_id` or `in_flight_attempt_id`;
* it is not running: it finished, or it was superseded without finishing;
* that moment (`finished_at`, or `superseded_at` for an unfinished attempt) is **strictly more than
  90 days** before now. Exactly 90 days is kept.

Timestamps are parsed, not compared as text; one unreadable timestamp or an attempt whose intent has
no record refuses the whole run (`prune_unsafe`).

**What is never deleted:** `verification_events` (permanent audit history),
`verification_operator_requests` (operator idempotency records, kept permanently; this replaces the
plan's earlier 30-day proposal), `donation_verifications`, `donation_intents`, and every attempt that
changed state, is referenced, is running, or belongs to a non-final or in-flight intent.

**Digest confirmation.** The dry run prints the sorted attempt ids (never intent ids or references)
and `selection digest: <hex>`: SHA-256 of the policy name `veilcare-prune-verification/v1` and the
sorted ids. `--confirm` requires `--digest` (`prune_digest_required`); a malformed value is
`prune_digest_invalid`. With `--confirm`:

1. The selection is computed again; if its digest differs from the one given, nothing happens
   (`prune_selection_changed`; run the dry run again and review it).
2. Verified backup (`pre-prune`). An empty selection deletes nothing and makes no backup.
3. One `BEGIN IMMEDIATE` transaction, which holds the write lock from its first statement to
   COMMIT or ROLLBACK, so no other writer can change anything in between:
   1. The current counts of `verification_events` and `verification_operator_requests` are read.
   2. The selection is recomputed **inside this locked transaction**, with every rule listed above
      (final state, nothing in flight, not referenced, not running, older than 90 days, unchanged).
      If its digest differs from the confirmed one, the run aborts (`prune_selection_changed`).
   3. The `DELETE` is restricted to the **selected attempt ids**, in chunks of 500. Its `WHERE` also
      repeats only the two conditions that can be checked on the attempt row itself: the outcome is
      not `applied` and the attempt recorded no transition. The other rules (intent state, in-flight
      attempt, references from the record, age) are **not** repeated in the `WHERE`; they are
      enforced by step 2, which ran under the same lock.
   4. The number of deleted rows must equal the size of the selection.
   5. Before COMMIT: the event and operator-request counts must equal those read in step 1; no
      `donation_verifications` row may point (`last_attempt_id`, `last_result_attempt_id`,
      `in_flight_attempt_id`) at an attempt that no longer exists; `PRAGMA foreign_key_check` must
      find nothing.

   Only then does it commit. Any failure rolls back everything (`prune_failed`, backup kept); a lock
   held elsewhere is `database_locked`.

Repeating the command once nothing is eligible deletes nothing and makes no backup. Because "now"
moves, an attempt can become eligible between the dry run and `--confirm`; that is refused as a
changed selection, and the dry run must be repeated.

## 10. Verification state at restart and after a crash (E2.2)

Verification state lives in `donation_verifications`, `verification_attempts`, `verification_events`
and `verification_operator_requests`, written only through `SqlVerificationStore`, one
`BEGIN IMMEDIATE` transaction per step.

**How it was tested.** Everything below comes from `tests/test_verification_whole_flow.py` (and the
SQL store tests), on temporary synthetic SQLite databases with a fake reader and a controlled clock.
All of it runs inside **one operating-system process** (the pytest process). Three techniques are
used, and the results only claim what each technique can show:

* **Logical restart:** every store, engine and service is discarded and
  new ones are constructed on the same database file. This shows that what is committed is read
  back correctly by fresh objects. It is not a restart of a real backend process.
* **In-process crash simulation:** an exception that the service does not catch (a `BaseException`
  subclass) is raised at a chosen point: while the reader runs, after the store has issued its SQL
  but before COMMIT, or at a single statement of the confirming transaction. The store's own
  rollback path then runs. This shows that a failure at those points leaves no partial write. It
  does **not** show what SQLite does when the process is killed mid-transaction (that recovery is
  SQLite's journal rollback, which VEILCARE does not test).
* **Multi-thread concurrency:** several threads, each calling through its own store instance and
  engine (so its own SQLite connections), on the same file. SQLite's file locking applies between
  those connections exactly as between processes, but the test is still one OS process.

Results under those techniques:

* **Restart.** State, attempts, events and operator requests are read back unchanged by a new store
  and service; repeating a recheck after a restart changes nothing. One test also restarts the
  FastAPI application object (`create_app`, `ensure_schema`) and finds the state unchanged.
* **Interrupted while the reader runs** (simulated). The attempt start was committed, so the record
  shows an attempt in flight. For 30 seconds (the attempt lease) further rechecks answer
  `in_progress`; after that a new attempt supersedes it (`superseded_at` set, never finished) and
  verification continues.
* **Failure before COMMIT** (simulated). Nothing of that transaction is visible: no state change, no
  attempt result, no event, no claim. Tested by failing each of the three statements of the
  confirming transaction in turn, and by an uncaught exception after all SQL was issued.
* **COMMIT succeeded, reply lost** (simulated by raising after COMMIT). A retried operator request
  with the same idempotency key, even after a logical restart, returns the stored outcome and writes
  nothing; a different request with that key is `idempotency_conflict`. A retried recheck sees the
  committed state (`no_change`).
* **Concurrent requests** (threads, two store instances): eight identical operator requests with
  one key produce one outcome, one operator request row and one event.
* **Stale replies** from a slower attempt that was overtaken by a newer one from another store
  instance are discarded.
* **Locked database:** `verification_busy` (HTTP 503), nothing written. **Unavailable database**
  (tested: folder missing; file that is not an SQLite database): `verification_store_unavailable`
  (HTTP 503), no verification data written, the reader is not called, no file path in the error.

**Not tested, so not claimed:**

* termination of the operating-system process during a transaction (kill, crash of the interpreter)
  and SQLite's journal recovery afterwards;
* several independent OS processes (for example several backend workers) using one database;
* power loss, a full disk, I/O errors and filesystem or SQLite file corruption;
* several machines, network filesystems, and PostgreSQL;
* any real wallet, verifier, chain data or Zcash transaction.

**Claims (since E2.3.1/E2.3.2):** output claims are rows of `verification_output_claims`, written
in the same transaction as the confirmation and read under the write lock. The E2.2 in-memory claim
registry was removed in E2.3.2; claims survive restarts and are shared by every store instance on
the file. No verification service is wired into the application.

## 11. Limitations

* **SQLite only.** PostgreSQL is not supported or tested (decision Q11).
* **No persistent verification service is wired in.** `create_app` sets `verification_service` to
  `None`; with `VEILCARE_WALLET_VERIFICATION` on, the endpoints answer `verification_unavailable`.
  `SqlVerificationStore` keeps its claims in the database and takes no claim registry (E2.3.2), but
  nothing under `app/` constructs it.
* **Operator acceptance (review → confirmed) is disabled on the SQL store**
  (`supports_operator_acceptance = False`, `output_claims_unavailable`) until E2.3.3.
* **Runtime persistence guard (E2.3.2, audit L3).** `VerificationService` accepts a store only if it
  declares `persistent is True` (the SQL store), or if it is an in-memory reference store constructed
  with `test_only=True` (tests only). It checks when it is built and again before `recheck`,
  `expire_if_due` and `resolve_review`, so a store swapped in later is refused too. Anything else
  raises `verification_store_not_persistent` (503), with nothing read or written and no fallback.
  **Trust boundary:** the guard stops accidental wiring of a volatile store. It is not a defence
  against code that deliberately constructs a store with `test_only=True` or forges
  `persistent = True`; only code review and the test that no `app/` module sets `test_only` cover
  that.
* **Refused writes (E2.3.2).** When a database constraint, foreign key or trigger refuses a
  verification write, the whole transaction is rolled back and the store raises a typed error, never
  the driver error: `output_already_claimed` (409), `verification_state_conflict` (409),
  `verification_state_invalid` (500) or `verification_integrity_violation` (500, unrecognised). The
  API returns only the code and a fixed message. The log line `verification store refused a write`
  (logger `veilcare.verification.store`) carries the code, kind, a fixed constraint label and the
  SQLite result-code name, never SQL, parameters, identities or paths. The typed error keeps no
  reference to the driver error: not through `__cause__` or `__context__` (audit L1), and not
  through a traceback frame either. The store transaction is a class-based context manager that
  drops the driver error before raising (RL1), so the driver error is freed as soon as it is
  translated. Consequence: the typed error's traceback ends in the store and does not show the
  driver's message or internal frames; the log line above is the diagnostic record. Such a refusal
  indicates a bug or a tampered database: it is not retried; run `db_admin check` and investigate.
* **The application engine's transaction handling is unchanged until E2.4:** legacy `sqlite3`
  control, with `BEGIN` only before the first write. The races in the design document §7 are not
  fixed by E2.1.
* **Schema comparison by CREATE TABLE text only applies to the frozen baseline.** After a batch
  migration SQLite stores a re-rendered statement (quoted table name, possibly reordered
  constraints), so later revisions must be verified structurally (columns, indexes, foreign keys).
  `schema_snapshot` captures both.
* **Detecting a running backend.** Adoption cannot see that a backend is running except through
  SQLite's lock. A backend that is idle, holding no lock, does not block it. Stopping the backend
  first is part of the procedure.
* **Writing commands are not wired into any script.** `scripts/dev.ps1` and `setup.ps1` never run
  them.
