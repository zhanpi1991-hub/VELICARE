"""Wallet-reader interface, and a fake reader for tests.

The reader is the ONLY component that will ever read a wallet database (in a separate process
under its own OS account, Phase E3). VEILCARE talks to it through `VerificationReader` and
receives the verifier's version-1 result as JSON text, which the service parses strictly.

E1 ships no real reader. `FakeReader` returns synthetic, scripted replies and never touches a
wallet, a key, an address or the network.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol, Union

from .contract import (
    PINNED_SCHEMA_VERSION,
    REASON_CODES,
    VerificationResult,
    VerifierStatus,
    result_to_json,
)


class ReaderError(Exception):
    """The reader did not produce a reply. `code` is a stable identifier; no message details."""

    code = "reader_failed"


class ReaderUnavailable(ReaderError):
    code = "reader_unavailable"


class ReaderTimeout(ReaderError):
    code = "reader_timeout"


@dataclass(frozen=True)
class PriorObservation:
    """What VEILCARE observed for this intent before. Contract v1 carries no wallet scanned
    height, so the verifier's own `PriorObservation` cannot be fully rebuilt from it; the
    service therefore also detects disappearance itself (see state.py)."""

    txid: str
    output_pool: int
    output_index: int
    mined_height: int | None


@dataclass(frozen=True)
class ReaderRequest:
    """Everything the reader may learn about an intent. No account id, path, tip or policy:
    those are the reader's own trusted configuration."""

    reference_memo: str
    amount_zat: int
    expires_at: datetime
    created_height: int
    prior: PriorObservation | None


class VerificationReader(Protocol):
    def verify(self, request: ReaderRequest, *, timeout_s: float) -> str:
        """Return the verifier's v1 result as JSON text, or raise ReaderError."""
        ...


# --------------------------------------------------------------------------------------------
# Fake reader (tests only)

Reply = Union[str, Exception, Callable[[ReaderRequest], Union[str, Exception]]]


@dataclass
class FakeReader:
    """Scripted replies per reference memo. Each call consumes the next reply; the last reply is
    repeated. A reply is JSON text, an exception to raise, or a callable producing either.
    Records every request in `calls`."""

    script: dict[str, list[Reply]] = field(default_factory=dict)
    calls: list[ReaderRequest] = field(default_factory=list)

    def verify(self, request: ReaderRequest, *, timeout_s: float) -> str:
        self.calls.append(request)
        replies = self.script.get(request.reference_memo)
        if not replies:
            raise ReaderUnavailable()
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        if callable(reply) and not isinstance(reply, Exception):
            reply = reply(request)
        if isinstance(reply, Exception):
            raise reply
        return reply


SYNTHETIC_TXID = "5e" * 32  # synthetic; not a real transaction


def synthetic_result(
    reason: str,
    *,
    verified_at: datetime,
    txid: str | None = SYNTHETIC_TXID,
    output_pool: int | None = 4,
    output_index: int | None = 0,
    mined_height: int | None = 4_800_010,
    confirmations: int | None = 12,
    schema_version: str | None = PINNED_SCHEMA_VERSION,
) -> str:
    """A version-1 result for `reason`, shaped as the contract requires for its status.
    Fields that the status forbids are cleared automatically."""
    status, retry = REASON_CODES[reason]
    if status is VerifierStatus.NOT_FOUND or reason == "multiple_outputs_carry_reference":
        txid = output_pool = output_index = mined_height = None
    if status in (VerifierStatus.NOT_FOUND, VerifierStatus.REJECTED, VerifierStatus.ERROR):
        confirmations = None
    if status is VerifierStatus.ERROR:
        txid = output_pool = output_index = mined_height = None
    if reason == "unmined":
        mined_height = confirmations = None
    return result_to_json(
        VerificationResult(
            status=status,
            reason=reason,
            retry=retry,
            verified_at=verified_at,
            schema_version=schema_version,
            txid=txid,
            output_pool=output_pool,
            output_index=output_index,
            mined_height=mined_height,
            confirmations=confirmations,
        )
    )
