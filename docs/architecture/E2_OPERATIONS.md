# Database operations (Phase E2.1)

How VEILCARE's database schema is versioned, and the explicit procedures for adopting, backing up,
upgrading and restoring a database. SQLite only. Nothing here touches a wallet, keys or the network.

Design: `E2_DATABASE_PERSISTENCE_DESIGN.md`; plan: `E2_1_IMPLEMENTATION_PLAN.md`.

## 1. What happens at startup

`create_app` calls `app.migrations.ensure_schema` before anything else touches the database:

| Database | Startup |
|---|---|
| File missing, empty, or with no tables | Created from the migrations (`0001_baseline`), then seeded. |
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
says what to do next. **Startup never upgrades, stamps or adopts an existing database.**

Application connections run with `PRAGMA foreign_keys = ON` (decision D1). This checks new writes
only. Rows stored before enforcement are not re-validated; `db_admin check` reports them.

## 2. Expected behaviour for the existing demo database

`backend/.data/veilcare.db` was created before E2.1. A read-only inspection at planning time found
that its schema is identical to `0001_baseline`, that it passes `integrity_check` and that it has no
foreign-key violations. It has no version table, so **after E2.1 the backend refuses to start on it**
with `database_not_adopted` until it is adopted. It has **not** been adopted or backed up: that needs
separate approval.

Options:

* adopt it (§3), which keeps its data; or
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

`adopt-baseline --confirm` and `upgrade --confirm` make their own backup first (labels
`pre-adoption`, `pre-upgrade-<revision>`).

## 5. Upgrades (from E2.2 on)

```powershell
.\.venv\Scripts\python.exe -m app.db_admin upgrade            # says what it would do
.\.venv\Scripts\python.exe -m app.db_admin upgrade --confirm  # backup, then upgrade
```

Each run is **one** transaction started with `BEGIN IMMEDIATE`. Foreign-key enforcement is off
during the run, because batch mode recreates tables and SQLite cannot switch the setting inside a
transaction. `PRAGMA foreign_key_check` runs after every revision step, and any violation rolls back
the entire run (`foreign_key_violation`). A revision that raises also rolls back everything,
including its DDL. In E2.1 the only revision is the baseline, so `upgrade` reports "Nothing to do".

## 6. Rollback and restore

* **Code rollback after adoption.** Code from before E2.1 runs `create_all`, which ignores the extra
  `alembic_version` table, so no database change is needed. This is tested.
* **Restore a backup** (needs approval each time; not automated):
  1. stop the backend;
  2. check the backup's SHA-256 against `backups/manifest.txt`;
  3. rename the current database to `<name>.replaced-<timestamp>`; never delete it;
  4. copy the backup into place under the database's name;
  5. run `db_admin status`.
* `0001_baseline` cannot be downgraded: that would drop every table. Its `downgrade()` raises.
  Later revisions must ship tested downgrades.

## 7. Limitations

* **SQLite only.** PostgreSQL is not supported or tested (decision Q11).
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
