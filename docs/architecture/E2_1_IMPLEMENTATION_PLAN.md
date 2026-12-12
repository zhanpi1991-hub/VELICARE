# E2.1 implementation plan: migration foundation

Status: **plan only**. Nothing here is implemented. Alembic is not installed, no migration exists,
and no source, test, configuration or database file was changed to prepare this plan.
Revised after approval of D1 and the package-index lookup (pins in §3).

Inputs: `E2_DATABASE_PERSISTENCE_DESIGN.md` (committed `35ab2be`), `E2_ARCHITECTURE_DECISION_BRIEF.md`
(untracked at the time of writing). HEAD verified as `35ab2bef8552d09612d5116e2670b06fd5eb771e`.

Tags: **[verified]** checked for this plan, by reading code or by a read-only query; **[proposal]**
what E2.1 will do; **[assumption]** must be confirmed during E2.1, with the check named.

---

## 1. Decisions this plan implements

Approved:

* **Q10**: Alembic, exact versions pinned (alembic 1.20.1, Mako 1.4.3, MarkupSafe 3.0.4; §3). No
  install until the install itself is approved (§10, gate G2).
* **Q11**: SQLite only. No PostgreSQL code paths, no PostgreSQL claims.
* **D1** (approved after the first draft of this plan):
  * enable SQLite foreign-key enforcement on application database connections in E2.1;
  * defer app-wide transaction-handling changes to E2.4;
  * keep explicit foreign-key integrity checks during migrations;
  * do not assume that turning enforcement on repairs existing data (it does not: SQLite checks
    only new writes, so the preflight in §6 and the per-migration check in §4.1 remain required).
* **Package-index lookup (gate G1)**: approved for metadata and hashes only. Done; results in §3.

Recorded as provisional decisions for later phases. **They are not implemented in E2.1**, and E2.1
must not make them harder:

* **Q3**: permanent output-claim history; no automatic release, including after a reorg or an
  operator review (E2.3).
* **Q4**: no operator acceptance of a wallet-verified donation without a specific output identity;
  a manually supplied identity is checked and claimed atomically (E2.3).
* **Q5**: cross-path transaction conflicts go to review (E2.3). Public legacy audit details stop
  showing txids through a separate, reviewed privacy change.

E2.1 creates no verification tables and changes no donation, audit or operator behaviour.

---

## 2. Baseline facts [verified]

| Fact | Evidence |
|---|---|
| HEAD `35ab2be`; working tree has only the untracked decision brief | `git status` |
| Dependencies are declared in `backend/requirements.txt` with `>=` ranges (except `sd-jwt==0.10.4`); no lock file; no `pyproject.toml` | file read |
| `scripts/setup.ps1` installs `requirements.txt`; `scripts/dev.ps1` runs `uvicorn app.main:app --reload`; `scripts/test.ps1` runs pytest, `tsc -b` and vitest | file read |
| Installed: SQLAlchemy 2.1.10, typing_extensions 4.16.0, pip 26.3.1, Python 3.15.2 (win-amd64, GIL build), SQLite 3.53.4. Not installed: alembic, Mako, MarkupSafe. pip has no cached wheels | `pip list`, `pip cache list` |
| Schema is created by `Base.metadata.create_all` in the `create_app` lifespan, followed by `seed()` (which returns early if any organization exists) | `app/main.py` |
| No `backend/.env`; the default database is `backend/.data/veilcare.db` (git-ignored via `backend/.data/` and `*.db`) | `config.py`, `.gitignore` |
| Demo DB: 7 tables, 6 automatic indexes, no `alembic_version`, `user_version` 0, page size 4096, journal mode `delete` | read-only `sqlite_master` and pragmas |
| **Demo DB schema text is identical to what `create_all` produces from the current models** (all 7 `CREATE TABLE` statements compared byte for byte against an in-memory `create_all`) | read-only comparison |
| Demo DB `PRAGMA integrity_check` = `ok`; `PRAGMA foreign_key_check` = no rows | read-only |
| Demo DB row counts: organizations 6, campaigns 12, campaign_updates 4, donation_intents 1, credential_records 1, presentation_challenges 1, audit_events 5; no duplicate `audit_events.prev_hash` | read-only |
| Tables with foreign keys: `campaigns`, `campaign_updates`, `donation_intents` | `PRAGMA foreign_key_list` |
| Demo DB file last modified 2026-12-12 14:36:11, before E1; it is unchanged by all inspections so far | file timestamp |
| Python 3.15 `sqlite3` uses `LEGACY_TRANSACTION_CONTROL` by default; with `isolation_level = None` the connection runs `PRAGMA`s outside a transaction; **`PRAGMA foreign_keys` cannot be changed inside an open transaction** (silently stays at its previous value) | in-memory check |
| Tests build every app on a fresh `tmp_path` database (`tests/conftest.py::make_settings`); no test touches `backend/.data` | file read |

---

## 3. Dependencies and pinning [proposal]

### 3.1 Target environment [verified]

* CPython 3.15.2, 64-bit, Windows 11 (`win-amd64`), standard GIL build (not free-threaded). The
  first supported wheel tags are `cp315-cp315-win_amd64`, `cp315-abi3-win_amd64`, … and `py3-none-any`.
* Already installed and relevant: SQLAlchemy 2.1.10 (requires `typing-extensions>=4.6.0`),
  typing_extensions 4.16.0. pip 26.3.1, default package index, no pip configuration.

### 3.2 Lookup performed (gate G1, 2026-12-12) [verified]

Network use was limited to package metadata:

* `https://pypi.org/pypi/{alembic,mako,markupsafe}/json`, the project JSON API: versions, release
  dates, yanked flags, `requires_python`, `requires_dist`, file digests.
* `https://pypi.org/simple/{alembic,mako,markupsafe}/` (PEP 691 JSON), the index pip itself uses:
  used to cross-check every SHA-256 from a second endpoint. All matched.
* `https://pypi.org/pypi/sqlalchemy/2.1.10/json`: metadata of the installed SQLAlchemy.

No package file was downloaded and nothing was installed. The metadata was saved only in the session
scratch directory, outside the repository.

### 3.3 Proposed pins

| Package | Version | Released | File to install | SHA-256 (PyPI, both endpoints agree) |
|---|---|---|---|---|
| alembic | **1.20.1** | 2026-10-22 | `alembic-1.20.1-py3-none-any.whl` | `9970712cfb81ea26c8658d378aaa5b8f6ff9146e5bb111d70497c164016cf598` |
| Mako | **1.4.3** | 2026-09-22 | `mako-1.4.3-py3-none-any.whl` | `723296007c870bfd6b3f0c3230dba7198096e5269297ebf5e4eff9e7ffa39d4f` |
| MarkupSafe | **3.0.4** | 2026-10-02 | `markupsafe-3.0.4-cp315-cp315-win_amd64.whl` | `d882a373d8093c2941e01291b7ced96e9cbe4781da9a7751ca7e6c70385e5214` |

Source distributions, recorded for reference only (not to be installed; see §3.5):

| File | SHA-256 |
|---|---|
| `alembic-1.20.1.tar.gz` | `83490def1f723413db5096591f7609ac52544805be93849170088ed04f5a2e0b` |
| `mako-1.4.3.tar.gz` | `cd6537fe88d5fec315c55c2f8529bc4ce7a9a352ad7db3eeaa6a66e2dd4ec37a` |
| `markupsafe-3.0.4.tar.gz` | `2e9ad7dd851bf45fab9f75cbff4cb493fee9979e8d8c7c9c3ee119022518edd6` |

### 3.4 Compatibility reasoning

From the package metadata [verified]:

* **alembic 1.20.1**:
  * `requires_python >=3.10`; Python classifiers list 3.10–3.15.
  * `requires_dist`: `SQLAlchemy>=2.0` (2.1.10 satisfies it; there is no upper bound), `Mako` (any
    version), `typing-extensions>=4.12` (4.16.0 satisfies it), `tomli` only below Python 3.11 (not
    needed), `tzdata` only with the `tz` extra (not used).
  * Pure-Python wheel; latest release; not yanked.
* **Mako 1.4.3**:
  * `requires_python >=3.10`; classifiers list 3.10–3.15.
  * `requires_dist`: `MarkupSafe>=2.0` (3.0.4 satisfies it); the other entries are extras that are
    not used.
  * Pure-Python wheel; latest release; not yanked.
  * **1.4.0 is yanked** on the index, another reason to pin exactly.
* **MarkupSafe 3.0.4**:
  * `requires_python >=3.9`; no dependencies.
  * Publishes a `cp315-cp315-win_amd64` wheel, an exact match for this interpreter's first
    supported tag, so nothing is compiled locally.
  * The `cp315t` (free-threaded) wheel is not the one for this build.
  * Latest release; not yanked.
* Resulting new packages: exactly these three. No other new transitive dependency, and no installed
  package changes version.

Not established from metadata [assumption]:

* Alembic's metadata lists no upper bound on SQLAlchemy, which says it is *allowed* with 2.1, not
  that this combination is *tested*. Its changelog was not read: the approval covered metadata and
  hashes only.
* Confirmation comes after installation (gate G2):
  * `pip check` is clean;
  * all 326 existing backend tests are unchanged and green;
  * the E2.1 tests in §9 exercise exactly the Alembic features used (programmatic config, batch
    mode, stamp, `compare_metadata`) on SQLAlchemy 2.1.10.
* If any of these fails, the fallback is the newest earlier alembic patch release that passes,
  re-pinned with its hash. The custom runner (design §3.4) is the last resort.
* Alembic 1.20.x is a recent minor series (1.20.0 released 2026-09-11). Pinning exactly limits
  surprise from later releases.

### 3.5 How the pins and hashes will be used (after approval G2)

* `backend/requirements.txt` gains three lines: `alembic==1.20.1`, `Mako==1.4.3` and
  `MarkupSafe==3.0.4`.
* Hashes are **not** written into `requirements.txt`. pip switches to hash-checking mode for the
  whole file as soon as one line has a hash, and the other requirements are unpinned ranges (B6), so
  `scripts/setup.ps1` would stop working.
* The one-time E2.1 install is hash-verified separately with a temporary requirements file in the
  session scratch directory (never committed) containing the three hashed lines:

  ```
  alembic==1.20.1 --hash=sha256:9970712cfb81ea26c8658d378aaa5b8f6ff9146e5bb111d70497c164016cf598
  Mako==1.4.3 --hash=sha256:723296007c870bfd6b3f0c3230dba7198096e5269297ebf5e4eff9e7ffa39d4f
  MarkupSafe==3.0.4 --hash=sha256:d882a373d8093c2941e01291b7ced96e9cbe4781da9a7751ca7e6c70385e5214
  ```

  installed with
  `.\.venv\Scripts\python.exe -m pip install --require-hashes --only-binary=:all: --no-deps -r <that file>`.
  * `--only-binary=:all:` forbids building from source.
  * `--no-deps` stops pip from resolving anything else. The dependency set was established above,
    and SQLAlchemy and typing_extensions are already installed.
* Then `pip check`, `pip list` (exactly three new packages), and the full test suite, before any E2.1
  code is written.

---

## 4. Layout and configuration [proposal]

```
backend/
  migrations/
    env.py                     # programmatic: URL from app settings, never from an ini file
    script.py.mako             # revision template
    versions/
      0001_baseline.py
  app/
    migrations.py              # small API used by startup and the admin command
    db_admin.py                # python -m app.db_admin {status|check|backup|adopt-baseline|upgrade}
  tests/
    test_migrations.py
```

* **No `alembic.ini`**, so no file can hold a database URL. `app/migrations.py` builds
  `alembic.config.Config()` in code with `script_location = backend/migrations`. The URL is taken
  from `Settings.database_url` (the same source the app uses) and is never logged. Log lines name
  the database by file name only, never by full path.
* Revision ids are explicit and readable (`0001_baseline`), not random hashes.
* `env.py` uses `context.configure(connection=…, target_metadata=Base.metadata,
  render_as_batch=True, transaction_per_migration=True, compare_type=True)`.
* Online mode only. Offline SQL generation is not needed for SQLite and is not offered.
* SQLite-only guard: `app/migrations.py` refuses any URL that does not start with `sqlite:` (Q11).

### 4.1 Transaction control for the migration connection

Under legacy transaction control, DDL is not transactional unless `BEGIN` is emitted (§2). The
migration engine (not the application engine) gets the two hooks from design §5.1:

* on connect: `isolation_level = None`, `PRAGMA foreign_keys = OFF`, `PRAGMA busy_timeout = 5000`;
* on begin: `BEGIN IMMEDIATE`. A migration takes the write lock at the start, so a running
  application cannot write halfway through it.

`PRAGMA foreign_keys` is **off** during migrations deliberately. Batch mode drops and renames
tables, which with enforcement on can fail or cascade, and the pragma cannot be switched inside the
migration's transaction (§2). Instead, every migration runs `PRAGMA foreign_key_check` just before
its commit and raises if any row is returned, so a violating migration rolls back.

### 4.2 Application engine in E2.1 (decision D1, approved)

The design's E2.1 scope included the application-wide `BEGIN` hooks and `PRAGMA foreign_keys = ON`.
D1 **splits** them (approved):

* **In E2.1: `PRAGMA foreign_keys = ON` on application connections**, after the preflight (§6).
  It changes no schema. It makes SQLite enforce the foreign keys the models already declare. Its
  risk is covered by the full test suite plus a dedicated test (§9).
* **Deferred to E2.4: the application-wide `BEGIN DEFERRED/IMMEDIATE` hooks.** They change locking
  for every request. They should land together with the race-condition regression tests that
  justify and verify them, not in a phase that has none.

Enforcement on application connections is set in a `connect` event (`PRAGMA foreign_keys = ON`)
outside any transaction, which is the only place it takes effect (§2). It does not validate rows
already stored. Existing data is covered by the read-only preflight (§6 step 2) and by the
`foreign_key_check` each migration runs before commit (§4.1). The application engine's transaction
behaviour (legacy `sqlite3` control, `BEGIN` emitted only before the first write) is left exactly as
it is until E2.4.

---

## 5. Baseline migration `0001_baseline` [proposal]

### 5.1 Content

* `upgrade()`: seven explicit `op.create_table(...)` calls written out by hand, with column order,
  types, nullability, primary keys, `UNIQUE(reference)` on `donation_intents` and the three foreign
  keys exactly as `models.py` declares them today. It **does not** call `Base.metadata.create_all`:
  the baseline must stay frozen when the models change later.
* `downgrade()`: raises `RuntimeError("0001_baseline cannot be downgraded: it would drop every
  table")`. Dropping the whole schema is never a rollback.
* No data, no seed rows. Seeding stays in `app/main.py::seed`.

### 5.2 Exactness checks (tests, §9)

The baseline is accepted only if a fresh database built by `upgrade head` matches a fresh database
built by `create_all` on **all** of the following, compared table by table:

1. the `sqlite_master.sql` text of every table and index (the demo DB already matches `create_all`
   byte for byte, §2);
2. `PRAGMA table_info` (name, type, notnull, default, pk) for every table;
3. `PRAGMA index_list` and `PRAGMA index_info` (uniqueness, column order);
4. `PRAGMA foreign_key_list` (target table, columns, actions);
5. the same set of objects, apart from `alembic_version`.

Plus `alembic.autogenerate.compare_metadata(context, Base.metadata)` must report no differences.

**[assumption]** `op.create_table` renders the same DDL text as `create_all` for identical
definitions, because both use SQLAlchemy's DDL compiler. Check 1 confirms or refutes it. If only the
whitespace differs, the authoritative comparison is checks 2–5 and the text check is normalised
(whitespace collapsed); any other text difference fails the baseline.

---

## 6. Adopting the existing demo database [proposal]

Adoption marks an existing, `create_all`-built database as being at `0001_baseline` without
changing any of its tables. It is the **only** E2.1 operation that writes to the demo DB, and it
needs your explicit approval (gate G4).

Command: `python -m app.db_admin adopt-baseline`. Order of steps, stopping at the first failure:

1. **Refuse if already adopted** (an `alembic_version` table exists).
2. **Preflight, read-only** (connection opened with `mode=ro`):
   1. `PRAGMA integrity_check` must be `ok`.
   2. `PRAGMA foreign_key_check` must return no rows. A violation is reported as table, row id and
      parent table only, never row contents, and adoption stops. **Nothing is repaired
      automatically.**
   3. Schema comparison against `0001_baseline`. The baseline is built into a throwaway in-memory
      database and compared with checks 1–5 of §5.2. Any extra, missing or different table, column,
      index or foreign key → refuse, with a list of the differences.
3. **Backup** (§8). Adoption refuses to continue without a verified backup.
4. **Stamp**, in one `BEGIN IMMEDIATE` transaction: create `alembic_version` and insert
   `0001_baseline` (through Alembic's `command.stamp`, on the migration engine with the §4.1 hooks).
   `BEGIN IMMEDIATE` fails with a clear "database is in use, stop the backend first" message after
   the busy timeout if the app is writing.
5. **Verify**, read-only: version is `0001_baseline`; `integrity_check` ok; row counts equal the
   counts recorded in step 3; the schema of the seven original tables is still identical to step 2.

Adoption never creates, drops, alters or rewrites any of the seven existing tables, and never
deletes rows.

---

## 7. Startup schema-version enforcement [proposal]

`create_app`'s lifespan replaces `Base.metadata.create_all(engine)` with
`migrations.ensure_schema(engine)`:

| Database state | Behaviour | Writes? |
|---|---|---|
| Fresh: file missing or no user tables | `upgrade head`, then `seed()` (same outcome as today's `create_all` + `seed`) | yes, new DB only |
| Tables present, no `alembic_version` | **refuse to start**: "database predates migrations; back it up and run `python -m app.db_admin adopt-baseline`" | no |
| At head | start normally | no |
| Behind head | **refuse**: "run `python -m app.db_admin upgrade` after a backup" | no |
| Unknown revision (ahead of the code, e.g. after a code rollback) | **refuse**: "database revision X is not known to this code" | no |
| More than one row in `alembic_version` | **refuse** | no |

* No automatic upgrade of an existing database at startup. The design's optional
  `VEILCARE_AUTO_MIGRATE` is **not** added in E2.1.
* The checks for existing databases are read-only. A test proves the file's bytes and timestamp are
  unchanged after a refused start (§9).
* "Fresh" is decided before anything is written: SQLite creates an empty file on first connect, so
  "no user tables" (not "file exists") is the test.
* The refusal is an exception raised in the lifespan, so `uvicorn` exits with the message and the
  app never serves requests against the wrong schema.

---

## 8. Backup and rollback [proposal]

### 8.1 Backups

* `python -m app.db_admin backup` (also run by `adopt-baseline` and `upgrade`) uses
  `sqlite3.Connection.backup()` from a `mode=ro` source connection, which gives a consistent
  snapshot even if the app is reading.
* Destination: `backend/.data/backups/veilcare-<UTC timestamp>-<revision or 'unversioned'>.db`.
  That path is already git-ignored (`backend/.data/`). An existing file is never overwritten.
* Verification of the copy: `integrity_check` ok, `foreign_key_check` empty, row counts per table
  equal the source's, SHA-256 of the backup file recorded.
* A manifest line (timestamp, file name, SHA-256, revision, row counts; no contents, no paths
  beyond the file name) is appended to `backend/.data/backups/manifest.txt`.
* Backups contain the same data as the demo DB (synthetic seed data, one simulated donation, audit
  events). They are covered by the same git-ignore and must not be copied elsewhere.

### 8.2 Rollback

* **Code rollback after adoption** (back to `35ab2be`-era code): old code runs `create_all`, which
  ignores the extra `alembic_version` table. No database change is needed. **[assumption]**
  Confirmed by a test that runs the pre-E2.1 startup path (`create_all` + `seed`) against an adopted
  synthetic database.
* **Undo adoption** (optional; needs approval, gate G5): `python -m app.db_admin unadopt` drops
  `alembic_version` after a backup, and only if the version is exactly `0001_baseline`. Or restore
  the pre-adoption backup.
* **Restore from backup** (needs approval, gate G5): with the backend stopped, copy the chosen
  backup over `veilcare.db` after verifying its SHA-256 against the manifest. The replaced file is
  kept as `veilcare.db.replaced-<timestamp>`, never deleted.
* `0001_baseline` has no working downgrade (§5.1). Later revisions bring their own tested downgrades
  (E2.5).

---

## 9. Tests [proposal]

All tests use synthetic databases under `tmp_path`. **No test opens `backend/.data/veilcare.db`.**
A guard test asserts the demo DB's SHA-256 and modification time are unchanged across the whole
suite run.

### 9.1 Fresh databases

* `upgrade head` on an empty database → version `0001_baseline`; schema identical to `create_all`
  (§5.2 checks 1–5); `compare_metadata` empty.
* `create_app` on a fresh `tmp_path` database starts, seeds, and passes all **16 existing tests and
  310 E1 tests unchanged** (they already use fresh databases via `conftest.py`).
* Running `ensure_schema` twice → second run is a no-op (idempotent startup).

### 9.2 Existing (pre-migration) databases, synthetic copies

A fixture builds a "legacy" database the way the demo DB was built: pre-E2.1 `create_all` + `seed`
+ one simulated donation, written to `tmp_path`.

* Startup on the legacy DB → refuses with the adoption message; file bytes and modification time
  unchanged.
* `adopt-baseline` → stamped `0001_baseline`; the seven tables' schema and row counts are unchanged;
  a backup exists and verifies; startup now succeeds.
* `adopt-baseline` twice → second refuses (already adopted).
* Refusals, each leaving the file unchanged and no `alembic_version`:
  * an extra column;
  * a missing index;
  * an extra table;
  * a changed column type;
  * a foreign-key violation (orphan row inserted with enforcement off), reported without row
    contents;
  * a corrupted file (`integrity_check` fails; corrupt a copy by truncating it);
  * a backup failure (destination not writable).
* Behind / unknown revision / two rows in `alembic_version` → startup refuses; nothing is written.
* Database locked by another connection holding `BEGIN IMMEDIATE` → adoption fails with the "stop
  the backend" message after the busy timeout; nothing is written.
* Pre-E2.1 startup path against an adopted database still works (§8.2 rollback assumption).

### 9.3 Foreign keys (decision D1, approved)

* Application connections report `PRAGMA foreign_keys = 1`.
* Inserting a `donation_intents` row with an unknown `campaign_id` is refused. Today it would be
  accepted. This is the intended behaviour change, and it is the only one.
* Seeding a fresh database succeeds with enforcement on (insert order satisfies the keys).
* Enforcement does not repair or reject rows already stored: a synthetic database with an orphan
  row (inserted with enforcement off) still opens, `foreign_key_check` still reports it, and
  adoption refuses it (§6). This documents that enforcement is not a retroactive check.

### 9.4 SQLite batch-mode compatibility (no shipped migration)

A test-only revision, defined inside the test module and run against a synthetic adopted database,
exercises what E2.2–E2.4 will need:

* `batch_alter_table("donation_intents")` adding a `CHECK` → data preserved; `UNIQUE(reference)` still
  enforced; the `campaign_id` foreign key still present; `foreign_key_check` empty; the
  table's other indexes recreated.
* `CREATE UNIQUE INDEX` on an existing nullable column (shape of E2.4's `txid` index) → multiple
  NULLs accepted; duplicates refused.
* A partial index (`WHERE …`) created and reflected correctly (shape of E2.2's running-attempt index).
* A revision that leaves a foreign-key violation → rolled back by the pre-commit
  `foreign_key_check`; database unchanged.
* A revision that raises halfway through → whole revision rolled back (proves DDL is transactional
  with the §4.1 hooks); version unchanged.

**[assumption]** Batch mode keeps an unnamed `UNIQUE` constraint when the table is recreated
(SQLite reflection of unnamed constraints). The first bullet checks this. If it fails, E2.1 adds an
explicit naming convention for *new* constraints only and documents the limitation; the baseline
DDL is not changed.

### 9.5 Configuration and pins

* `requirements.txt` pins `alembic==1.20.1`, `Mako==1.4.3` and `MarkupSafe==3.0.4`, and the installed
  versions equal the pins (`importlib.metadata`).
* `app.migrations` refuses non-SQLite URLs.
* No `alembic.ini` exists, and no log line contains the database's full path (log capture).

---

## 10. Operations that could modify the demo database, and approval gates

The demo database is `backend/.data/veilcare.db`. Gates G1–G5 each need your explicit approval
before they run.

| # | Operation | Modifies the demo DB? | Gate |
|---|---|---|---|
| 1 | Index metadata and hash lookup for alembic, Mako, MarkupSafe (network) | no | **G1: approved and done** (§3.2) |
| 2 | Hash-verified, wheel-only `pip install` of the three pins into `backend/.venv` (§3.5) | no (changes the venv; downloads three files) | **G2** |
| 3 | Writing E2.1 code, tests and docs; running the test suite | no: tests use `tmp_path`; guard test proves it | **G3** (approval to implement) |
| 4 | Starting the backend (`dev.ps1`, `uvicorn`) **with today's code** | **yes**: normal use writes (lazy expiry, new intents, audit events, challenges). Not run by me during E2.1 | ask first |
| 5 | Starting the backend **after** E2.1 against the unadopted demo DB | no: startup refuses, read-only | none, but the dev server stays down until adoption |
| 6 | `db_admin backup` | no: reads the demo DB read-only, writes a new file under `.data/backups/` | **G4** (part of adoption) |
| 7 | `db_admin adopt-baseline` (creates `alembic_version`, inserts one row) | **yes** | **G4** |
| 8 | `db_admin upgrade` (future revisions, E2.2+) | **yes** | per revision, later phases |
| 9 | `db_admin unadopt` / restore from backup | **yes** | **G5** |
| 10 | Direct `alembic` CLI use (`stamp`, `upgrade`, `downgrade`) against the demo DB | **yes** | not used: only `db_admin` commands, each gated |
| 11 | Opening the demo DB without `mode=ro` (any ad-hoc script) | possible (journal file, accidental write) | not done: all inspections use `mode=ro` |
| 12 | Deleting and recreating the demo DB (alternative to adoption) | **yes, destructive** | not proposed; only if you ask |

---

## 11. Implementation order (keeps the app runnable at every step)

| Step | Work | App state afterwards |
|---|---|---|
| 1 | G1: choose pins, fill in §3.3 (**done**) | unchanged |
| 2 | G2: hash-verified install of the pins (§3.5); `pip check`; run the 326 backend tests | unchanged |
| 3 | G3: add `migrations/`, `0001_baseline`, `app/migrations.py`, `app/db_admin.py`, and tests §9.1, §9.2 (adoption only), §9.4, §9.5. **Startup still uses `create_all`** | unchanged; adoption tooling exists |
| 4 | Switch startup to `ensure_schema` (§7) and add the §9.2 startup tests | fresh DBs: work as before; **demo DB: backend refuses until adopted** |
| 5 | Enable `PRAGMA foreign_keys = ON` on application connections (D1, approved) and add §9.3 | unchanged for valid data |
| 6 | Docs: README run section (adoption step), `.env.example` comment "PostgreSQL untested; SQLite only" (Q11), `E2_OPERATIONS.md` stub (backup/adopt/restore) | — |
| 7 | Full verification: backend suite, frontend tests and build, demo-DB guard, diff check | — |
| 8 | G4: with the backend stopped, `db_admin backup` then `adopt-baseline` on the demo DB | demo DB adopted; dev server starts again |

Steps 3–7 can be one commit or one commit per step, as you prefer. Steps 4 and 8 are the only
point where the dev server on the existing demo DB stops working. If step 8 is not approved, the
demo DB stays untouched, and the old code (or any pre-step-4 commit) still runs against it.

---

## 12. Remaining blockers and decisions

| # | Blocker / decision | Needed for |
|---|---|---|
| B1 | ~~G1: package-index lookup~~ **resolved**: pins and hashes in §3.3 | — |
| B2 | **G2**: approve the hash-verified install of the three pins into `backend/.venv` (§3.5); this downloads three wheel files from the package index | step 2 |
| B3 | ~~D1~~ **resolved (approved)**: enforcement in E2.1; transaction hooks in E2.4 (§4.2) | — |
| B4 | **G3**: approval to implement steps 3–7 | implementation |
| B5 | **G4**: approval to back up and adopt the demo DB (or keep it unadopted, in which case the post-step-4 backend cannot start on it) | step 8 |
| B6 | Whether to keep the other requirements on `>=` ranges (current) or pin everything in a separate change | none in E2.1 |
| B7 | `E2_ARCHITECTURE_DECISION_BRIEF.md` and this plan are untracked: commit them (docs only) before step 3? | housekeeping |

Assumptions checked during E2.1:

* Alembic's dependency set: **confirmed from metadata** (§3.4); still to confirm after install with
  `pip check`;
* Alembic 1.20.1 working with SQLAlchemy 2.1.10: allowed by metadata, to be confirmed by the test
  suite after install (§3.4);
* `op.create_table` DDL text equals `create_all` (§5.2);
* batch mode keeps the unnamed `UNIQUE(reference)` (§9.4);
* old code runs on an adopted database (§8.2).

---

## 13. As built (E2.1 implementation notes)

Implemented steps 3–7. Differences from the plan text above, all deliberate:

* **One transaction per run, not per revision.** Alembic's SQLite implementation reports
  non-transactional DDL, so `migrations/env.py` opens a single `BEGIN IMMEDIATE` transaction around
  the whole run (upgrade or stamp) and Alembic joins it (`transactional_ddl=True`). Failure anywhere
  rolls back the entire run. This is stricter than per-revision transactions. The per-step
  `foreign_key_check` (§4.1) still runs after every revision, through `on_version_apply`.
* **Legacy fixture.** Synthetic pre-E2.1 databases are built from the baseline revision with the
  version table removed. `FROZEN_BASELINE_DDL` (SHA-256 of each CREATE TABLE text from the pre-E2.1
  `create_all`) pins the baseline to the old schema independently of future model changes.
* **Batch mode finding (§9.4).** After a batch table copy SQLite stores a re-rendered CREATE TABLE
  (quoted name, constraint order may differ between runs). Columns, indexes, foreign keys and the
  unnamed `UNIQUE(reference)` are preserved; tests compare structure, not text, for anything after
  the baseline.
* **Bug found by the tests and fixed before completion.** A name clash when creating a backup made
  the cleanup branch delete the existing backup. Cleanup now removes only a file the same call
  created; `test_backups_are_never_overwritten` covers it.
* **Final audit corrections.** (1) `backup` of a database that does not exist left an empty
  backup file behind; it now refuses first (`database_missing`), and cleanup covers every failure
  after the file is created. (2) SQLite errors other than locking (e.g. a database folder that does
  not exist) surfaced as raw tracebacks; they now become `database_unavailable` or
  `migration_failed`, each with a next step. Both have regression tests.
* **Commands:** `status`, `check`, `backup`, `adopt-baseline`, `upgrade` (`unadopt` was not built;
  rollback is by restoring a backup, `E2_OPERATIONS.md` §6). Every writing command needs `--confirm`.
* The demo database was not opened, adopted or backed up. Its expected behaviour after E2.1 and
  the adoption procedure are in `E2_OPERATIONS.md` §2–3.
