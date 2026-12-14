"""Explicit database administration commands (Phase E2.1). SQLite only.

    python -m app.db_admin status                    read-only: schema state of the database
    python -m app.db_admin check                     read-only: adoption preflight (unversioned) or
                                                     claim foreign-key integrity (versioned)
    python -m app.db_admin backup --confirm          verified copy into <db folder>/backups/
    python -m app.db_admin adopt-baseline            read-only dry run of adoption
    python -m app.db_admin adopt-baseline --confirm  backup, then mark as 0001_baseline
    python -m app.db_admin upgrade                   read-only: upgrade preflight (lists refused data)
    python -m app.db_admin upgrade --confirm         preflight, backup, then apply pending migrations
    python -m app.db_admin downgrade --to REV        read-only dry run of a downgrade (E2.2)
    python -m app.db_admin downgrade --to REV --confirm
                                                     backup, then undo migrations down to REV;
                                                     refused if any table it would drop has rows
    python -m app.db_admin prune-verification        read-only: list prunable verification attempts
    python -m app.db_admin prune-verification --confirm --digest D
                                                     backup, then delete exactly that selection

The database is the one the backend uses (VEILCARE_DATABASE_URL, default backend/.data/veilcare.db).
Commands that write anything require --confirm; without it they explain what they would do and
change nothing. Stop the backend before running a --confirm command. Output names the database by
file name only. Procedure: docs/architecture/E2_OPERATIONS.md.
"""

from __future__ import annotations

import argparse
import sys

from . import migrations as m

EXIT_OK, EXIT_REFUSED, EXIT_USAGE = 0, 1, 2


def _say(text: str) -> None:
    print(text, flush=True)


def _status(url: str) -> int:
    state = m.inspect_state(url)
    _say(f"database: {state.name}")
    _say(f"state: {state.kind}")
    _say(f"revision: {state.revision or '-'} (code head: {state.head})")
    refusal = m.refusal_for(state)
    if state.fresh:
        _say("The backend will create a new database from the migrations on start.")
    elif refusal:
        _say(f"The backend will refuse to start: {refusal}")
    else:
        _say("The backend can start on this database.")
    return EXIT_OK


def _check(url: str) -> int:
    state = m.inspect_state(url)
    if state.kind in ("current", "behind"):
        # Claim integrity (E2.3.1): orphan claims or acceptances that a writer without
        # foreign-key enforcement could have committed. Counts only, never row contents.
        _say(f"database: {state.name}; state: {state.kind} ({state.revision}).")
        m.check_claim_integrity(url)  # raises claim_integrity_violation (exit 1) when found
        _say("claim integrity: no foreign-key violations in output claims or operator acceptances.")
        return EXIT_OK
    if state.kind != "unversioned":
        _say(f"database: {state.name}; state: {state.kind}. The adoption preflight applies only to "
             "unversioned databases; use `status`.")
        return EXIT_OK
    report = m.preflight(url)
    _say(f"database: {report.name}")
    _say(f"integrity: {report.integrity_detail}")
    _say(f"foreign-key violations: {len(report.fk_violations)}")
    _say(f"schema differences from {m.BASELINE_REVISION}: {len(report.schema_differences)}")
    for problem in report.problems():
        _say(f"  - {problem}")
    _say("Preflight passed: the database can be adopted." if report.ok else "Preflight failed: adoption would be refused.")
    return EXIT_OK if report.ok else EXIT_REFUSED


def _backup(url: str, confirm: bool) -> int:
    path = m.sqlite_path(url)
    name = m.display_name(path)
    if not path.is_file():
        raise m.SchemaError("database_missing", f"Database '{name}' does not exist; there is nothing to back up.",
                            "Check VEILCARE_DATABASE_URL.")
    if not confirm:
        _say(f"Would create a verified copy of '{name}' in its backups folder. Re-run with --confirm.")
        return EXIT_OK
    record = m.backup_database(url, label="manual")
    _say(f"backup: {record.file_name}")
    _say(f"sha256: {record.sha256}")
    _say(f"rows: {sum(record.row_counts.values())} in {len(record.row_counts)} tables")
    return EXIT_OK


def _adopt(url: str, confirm: bool) -> int:
    result = m.adopt_baseline(url, confirm=confirm)
    if not result.performed:
        _say(f"database: {result.name}")
        _say("Preflight passed (integrity, foreign keys, schema identical to 0001_baseline). Nothing was changed.")
        _say("To adopt: stop the backend, then re-run with --confirm. A verified backup is made first; "
             "the only change is a new alembic_version table with one row.")
        return EXIT_OK
    _say(f"database: {result.name}")
    _say(f"backup: {result.backup.file_name} (sha256 {result.backup.sha256})")
    _say(f"adopted at revision {m.BASELINE_REVISION}; existing tables and rows unchanged (verified).")
    return EXIT_OK


def _upgrade(url: str, confirm: bool) -> int:
    state = m.inspect_state(url)
    if state.kind == "current":
        _say(f"database: {state.name} is already at {state.head}. Nothing to do.")
        return EXIT_OK
    if state.kind != "behind":
        raise m.refusal_for(state) or m.SchemaError(
            "nothing_to_upgrade", f"Database '{state.name}' does not exist or has no tables.",
            "Start the backend: it creates a new database from the migrations.")
    check = m.upgrade_preflight(url)
    if not check.ok:
        _say(f"database: {state.name} is at {state.revision}; the upgrade to {check.revision} is refused. "
             "Nothing was changed.")
        for category, items in sorted(check.problems.items()):
            _say(f"  - {check.descriptions.get(category, category)} ({len(items)}):")
            for item in items:
                _say(f"      {item}")
        raise check.refusal
    if not confirm:
        _say(f"database: {state.name} is at {state.revision}; preflight passed; would back it up and upgrade it "
             f"to {state.head}. Stop the backend, then re-run with --confirm.")
        return EXIT_OK
    record = m.backup_database(url, label=f"pre-upgrade-{state.revision}")
    m.upgrade_database(url, "head")
    _say(f"backup: {record.file_name} (sha256 {record.sha256})")
    _say(f"upgraded {state.name} from {state.revision} to {m.inspect_state(url).revision}.")
    return EXIT_OK


def _downgrade(url: str, target: str | None, confirm: bool) -> int:
    if not target:
        _say("downgrade needs --to <revision>, e.g. --to 0001_baseline.")
        return EXIT_USAGE
    result = m.downgrade_database(url, target, confirm=confirm)
    plan = result.plan
    if not plan.steps:
        _say(f"database: {plan.name} is already at {plan.target}. Nothing to do.")
        return EXIT_OK
    if not result.performed:
        _say(f"database: {plan.name} is at {plan.current}; would undo {', '.join(plan.steps)} to reach {plan.target}.")
        _say(f"tables that would be dropped (all empty, checked): {', '.join(plan.tables)}")
        _say("Nothing was changed. Stop the backend, then re-run with --confirm. A verified backup is made first.")
        return EXIT_OK
    _say(f"backup: {result.backup.file_name} (sha256 {result.backup.sha256})")
    _say(f"downgraded {plan.name} from {plan.current} to {plan.target}; dropped empty tables: {', '.join(plan.tables)}; "
         "all other tables and rows unchanged (verified).")
    return EXIT_OK


def _prune(url: str, confirm: bool, digest: str | None) -> int:
    from .services.verification.retention import prune_verification

    if digest is not None and not confirm:
        _say("--digest is only used with --confirm. Run without either option for the dry run.")
        return EXIT_USAGE
    result = prune_verification(url, confirm=confirm, digest=digest)
    sel = result.selection
    if result.performed:
        _say(f"backup: {result.backup.file_name} (sha256 {result.backup.sha256})")
        _say(f"deleted {result.deleted} verification attempt(s) from {sel.name}; "
             f"verification events kept: {result.events_kept}; operator requests kept: {result.operator_requests_kept}.")
        return EXIT_OK
    _say(f"database: {sel.name}")
    _say(f"policy: unchanged attempts finished (or superseded) before {sel.cutoff.isoformat()} on intents that are "
         "confirmed or expired, not referenced by their record and with nothing in flight.")
    _say(f"attempts: {sel.total_attempts}; eligible for deletion: {len(sel.attempt_ids)}")
    for attempt_id in sel.attempt_ids:
        _say(f"  attempt {attempt_id}")
    if not sel.attempt_ids:
        _say("Nothing to prune. Nothing was changed.")
        return EXIT_OK
    _say(f"selection digest: {sel.digest}")
    _say("Nothing was changed. Verification events and operator requests are never deleted. To delete exactly "
         "this selection: stop the backend, then re-run with --confirm --digest <selection digest>.")
    return EXIT_OK


def main(argv: list[str] | None = None, *, database_url: str | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.db_admin", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["status", "check", "backup", "adopt-baseline", "upgrade",
                                            "downgrade", "prune-verification"])
    parser.add_argument("--confirm", action="store_true", help="actually perform a command that writes")
    parser.add_argument("--to", dest="target", help="downgrade: the revision to go back to")
    parser.add_argument("--digest", help="prune-verification --confirm: the selection digest of the dry run")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return EXIT_USAGE if exc.code else EXIT_OK
    if args.target is not None and args.command != "downgrade":
        _say("--to is only used with downgrade.")
        return EXIT_USAGE
    if args.digest is not None and args.command != "prune-verification":
        _say("--digest is only used with prune-verification.")
        return EXIT_USAGE
    if database_url is None:
        from .config import get_settings

        database_url = get_settings().database_url
    try:
        if args.command == "status":
            return _status(database_url)
        if args.command == "check":
            return _check(database_url)
        if args.command == "backup":
            return _backup(database_url, args.confirm)
        if args.command == "adopt-baseline":
            return _adopt(database_url, args.confirm)
        if args.command == "downgrade":
            return _downgrade(database_url, args.target, args.confirm)
        if args.command == "prune-verification":
            return _prune(database_url, args.confirm, args.digest)
        return _upgrade(database_url, args.confirm)
    except m.SchemaError as exc:
        _say(f"REFUSED {exc}")
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
