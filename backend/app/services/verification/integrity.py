"""Translate SQLite integrity failures of the verification store into typed domain errors
(Phase E2.3.2).

`classify(exc)` turns a refused write into one of:

| kind | error (code) | when |
|---|---|---|
| output_already_claimed | `OutputClaimConflict` (`output_already_claimed`) | the claims table's primary key: the output already has a claim |
| state_conflict | `VerificationStateConflict` (`verification_state_conflict`) | any other primary key / unique key of a verification table |
| invalid_state | `VerificationStateInvalid` (`verification_state_invalid`) | a named CHECK, a NOT NULL column or a foreign key of a verification table, or a known verification trigger |
| unexpected | `VerificationIntegrityViolation` (`verification_integrity_violation`) | anything else, including unknown tables, unnamed checks and unknown trigger text |

Only exact matches against names taken from the models (and the fixed trigger messages of
revisions 0002 and 0003) are classified; nothing is guessed from partial text, so an unrelated
failure is never reported as a business conflict. The returned error carries a label from that
fixed set, never the driver message, SQL, parameters, identities or paths.

Only integrity failures come here. Locked / busy and other operational errors are handled by
the store's own mapping (`verification_busy`, `verification_store_unavailable`).
"""

from __future__ import annotations

import sqlite3
from functools import cache

from sqlalchemy import CheckConstraint, PrimaryKeyConstraint, UniqueConstraint

from .service import (
    OutputClaimConflict,
    VerificationIntegrityViolation,
    VerificationStateConflict,
    VerificationStateInvalid,
)

VERIFICATION_TABLES = (
    "donation_verifications",
    "verification_attempts",
    "verification_events",
    "verification_operator_requests",
    "verification_output_claims",
    "verification_operator_acceptances",
)
CLAIMS_TABLE = "verification_output_claims"

# RAISE(ABORT, ...) messages of the verification triggers (revisions 0002 and 0003) -> label.
TRIGGER_MESSAGES = {
    "created_height is immutable": "tg_dv_created_height_fixed",
    "output claim provenance invalid": "tg_voc_provenance",
    "output claims are immutable": "tg_voc_no_update",
    "output claims are never deleted": "tg_voc_no_delete",
    "operator acceptance invalid": "tg_voa_insert",
    "operator acceptances are immutable": "tg_voa_no_update",
    "operator acceptances are never deleted": "tg_voa_no_delete",
    "operator request invalid": "tg_vor_insert",
    "operator requests are immutable": "tg_vor_no_update",
    "operator requests are never deleted": "tg_vor_no_delete",
    "attempt is the provenance of an output claim": "tg_va_claim_frozen_or_kept",
    "verification record and output claim disagree": "tg_dv_claim",
    "verification identity malformed": "tg_dv_identity",
}


@cache
def _catalog() -> tuple[dict[str, tuple[str, str]], dict[str, str], dict[str, str]]:
    """From the models: unique column lists -> (kind, label); CHECK names -> label; NOT NULL
    columns -> label."""
    from ...models import Base

    uniques: dict[str, tuple[str, str]] = {}
    checks: dict[str, str] = {}
    not_null: dict[str, str] = {}
    for name in VERIFICATION_TABLES:
        table = Base.metadata.tables[name]
        keys = [c for c in table.constraints if isinstance(c, (PrimaryKeyConstraint, UniqueConstraint))]
        keys += [i for i in table.indexes if i.unique]
        for key in keys:
            cols = ", ".join(f"{name}.{c.name}" for c in key.columns)
            if isinstance(key, PrimaryKeyConstraint):
                label = f"{name}.primary_key"
                kind = "output_already_claimed" if name == CLAIMS_TABLE else "state_conflict"
                if name == CLAIMS_TABLE:
                    label = f"{name}.output"
            else:
                label, kind = f"{name}.{key.name}", "state_conflict"
            # The same column list can be both a key and an index; the primary key wins.
            if cols not in uniques or uniques[cols][0] == "state_conflict" and kind != "state_conflict":
                uniques[cols] = (kind, label)
        for constraint in table.constraints:
            if isinstance(constraint, CheckConstraint) and isinstance(constraint.name, str):
                checks[constraint.name] = constraint.name
        for column in table.columns:
            if not column.nullable:
                not_null[f"{name}.{column.name}"] = f"{name}.{column.name}.not_null"
    return uniques, checks, not_null


_ERROR_BY_KIND = {
    "output_already_claimed": OutputClaimConflict,
    "state_conflict": VerificationStateConflict,
    "invalid_state": VerificationStateInvalid,
}


def _driver_error(exc: BaseException) -> BaseException:
    return getattr(exc, "orig", None) or exc


def classify(exc: BaseException) -> VerificationIntegrityViolation:
    """The typed error for an integrity failure. Never raises; never includes driver text."""
    orig = _driver_error(exc)
    if not isinstance(orig, sqlite3.IntegrityError):
        return VerificationIntegrityViolation("not_an_sqlite_integrity_error")
    message = str(orig.args[0]) if orig.args else ""
    errorname = getattr(orig, "sqlite_errorname", "") or ""
    uniques, checks, not_null = _catalog()

    def typed(kind: str, label: str) -> VerificationIntegrityViolation:
        return _ERROR_BY_KIND[kind](label)

    family = errorname.removeprefix("SQLITE_CONSTRAINT_") if errorname.startswith("SQLITE_CONSTRAINT_") else ""
    if message.startswith("UNIQUE constraint failed: ") and family in ("", "PRIMARYKEY", "UNIQUE"):
        found = uniques.get(message.removeprefix("UNIQUE constraint failed: "))
        return typed(*found) if found else VerificationIntegrityViolation("unique.unknown")
    if message.startswith("CHECK constraint failed: ") and family in ("", "CHECK"):
        label = checks.get(message.removeprefix("CHECK constraint failed: "))
        return typed("invalid_state", label) if label else VerificationIntegrityViolation("check.unknown")
    if message.startswith("NOT NULL constraint failed: ") and family in ("", "NOTNULL"):
        label = not_null.get(message.removeprefix("NOT NULL constraint failed: "))
        return typed("invalid_state", label) if label else VerificationIntegrityViolation("not_null.unknown")
    if message == "FOREIGN KEY constraint failed" and family in ("", "FOREIGNKEY"):
        return typed("invalid_state", "foreign_key")
    if family in ("", "TRIGGER") and message in TRIGGER_MESSAGES:
        return typed("invalid_state", TRIGGER_MESSAGES[message])
    return VerificationIntegrityViolation("unrecognised")


def sqlite_code(exc: BaseException) -> str:
    """The SQLite extended result code name (e.g. `SQLITE_CONSTRAINT_TRIGGER`) for internal logs.
    A fixed identifier, never message text."""
    name = getattr(_driver_error(exc), "sqlite_errorname", None)
    return name if isinstance(name, str) and name.startswith("SQLITE_") else "unknown"
