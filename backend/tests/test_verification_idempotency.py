"""Idempotency key format (Phase E2.2, decision U4). Pure checks; no database, no network."""

from __future__ import annotations

import secrets
from fractions import Fraction

from app.services.verification import idempotency as idem


def test_documented_generator_produces_the_documented_format():
    for _ in range(2_000):
        k = secrets.token_urlsafe(idem.KEY_BYTES)
        assert len(k) == idem.KEY_LENGTH and idem._FORMAT.fullmatch(k)


def test_distinct_character_rule_false_rejection_is_negligible():
    """Exact probability that a uniformly random 43-character key has fewer than MIN_DISTINCT
    distinct characters. The other rules are bounded analytically in the module docstring."""
    dist = {0: Fraction(1)}
    for _ in range(idem.KEY_LENGTH):
        nxt: dict[int, Fraction] = {}
        for d, pr in dist.items():
            nxt[d] = nxt.get(d, 0) + pr * Fraction(d, 64)
            nxt[d + 1] = nxt.get(d + 1, 0) + pr * Fraction(64 - d, 64)
        dist = nxt
    p = sum(v for d, v in dist.items() if d < idem.MIN_DISTINCT)
    assert p < Fraction(1, 10_000_000)


def test_problem_codes_never_contain_the_key():
    k = "A" * 43
    assert idem.idempotency_key_problem(k) == "low_entropy"
    assert all(idem.idempotency_key_problem(x) in (None, "missing", "wrong_length", "malformed",
                                                    "low_entropy", "predictable")
               for x in ("", "x", k, idem.new_idempotency_key()))
