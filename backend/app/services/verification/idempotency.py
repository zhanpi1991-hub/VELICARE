"""Operator idempotency keys (Phase E2.2, decision U4).

Format (the only accepted one)
------------------------------
An idempotency key is exactly 32 bytes from a cryptographically secure random generator, encoded
as unpadded base64url: 43 characters from `A-Z a-z 0-9 - _`. Because 256 bits fill 42 characters
and 4 bits of the 43rd, the last character is always one of `AEIMQUYcgkosw048`. Generate one with

    secrets.token_urlsafe(32)        # Python; or `new_idempotency_key()` below

The key identifies one operator decision. Retrying the same decision reuses the same key; a new
decision needs a new key.

What the checks can and cannot do
---------------------------------
`idempotency_key_problem` rejects anything not in the format above and a set of obviously
non-random values that fit the format (few distinct characters, long runs of one character,
alphabet sequences, repeated blocks, one character dominating). These are HEURISTICS: no test of a
single string can prove it was randomly generated, so a predictable key that happens to pass them
is still predictable. The thresholds are set so that a genuinely random key is rejected with a
probability of roughly 3 in 10 million (a union bound over the rules; the exact figure for the
distinct-character rule is computed in `tests/test_verification_idempotency.py`). A client whose
fresh key is rejected simply generates another one.

Only the SHA-256 of a key is ever stored (`verification_operator_requests.key_hash`). Hashing does
not make a weak key strong: a guessable key has a guessable hash. Its purpose is that the database
never holds the key itself.
"""

from __future__ import annotations

import re
import secrets

KEY_BYTES = 32
KEY_LENGTH = 43
ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
_FORMAT = re.compile(r"[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]")
_POSITION = {c: i for i, c in enumerate(ALPHABET)}

MIN_DISTINCT = 20  # a random key has about 31 distinct characters
MAX_RUN = 5  # longest run of one character
MAX_SEQUENCE = 5  # longest run of consecutive alphabet characters, either direction
MAX_SAME_CHAR = 9  # most occurrences of any one character (about 0.7 expected)
REPEAT_BLOCK = 8  # no block of this length may occur twice


def new_idempotency_key() -> str:
    """A fresh key in the accepted format, from the operating system's secure generator."""
    return secrets.token_urlsafe(KEY_BYTES)


def _longest(key: str, step) -> int:
    best = run = 1
    for a, b in zip(key, key[1:]):
        run = run + 1 if step(a, b) else 1
        best = max(best, run)
    return best


def idempotency_key_problem(key: object) -> str | None:
    """None if `key` is acceptable, otherwise a short code saying why not. Never echoes the key."""
    if type(key) is not str or not key:
        return "missing"
    if len(key) != KEY_LENGTH:
        return "wrong_length"
    if not _FORMAT.fullmatch(key):
        return "malformed"
    if len(set(key)) < MIN_DISTINCT:
        return "low_entropy"
    if max(key.count(c) for c in set(key)) > MAX_SAME_CHAR:
        return "low_entropy"
    if _longest(key, lambda a, b: a == b) > MAX_RUN:
        return "low_entropy"
    if _longest(key, lambda a, b: _POSITION[b] - _POSITION[a] == 1) > MAX_SEQUENCE:
        return "predictable"
    if _longest(key, lambda a, b: _POSITION[a] - _POSITION[b] == 1) > MAX_SEQUENCE:
        return "predictable"
    blocks = [key[i:i + REPEAT_BLOCK] for i in range(KEY_LENGTH - REPEAT_BLOCK + 1)]
    if len(set(blocks)) != len(blocks):
        return "predictable"
    return None
