"""Zcash shielded address format checks.

Implements the Bech32 / Bech32m checksum exactly as specified in BIP-173 / BIP-350
(the encodings Zcash uses for Sapling addresses — ZIP-173 — and Unified Addresses — ZIP-316).
This is a *format and network* check only: it does not prove that anyone controls the address.

Accepted:
  * Unified Addresses  — HRP "u" (mainnet) / "utest" (testnet), Bech32m
  * Sapling addresses  — HRP "zs" (mainnet) / "ztestsapling" (testnet), Bech32
Transparent addresses are deliberately rejected: VEILCARE only requests shielded payments.
"""

from __future__ import annotations

from dataclasses import dataclass

CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
BECH32_CONST = 1
BECH32M_CONST = 0x2BC830A3

_HRPS = {
    "u": ("mainnet", "unified", BECH32M_CONST),
    "utest": ("testnet", "unified", BECH32M_CONST),
    "zs": ("mainnet", "sapling", BECH32_CONST),
    "ztestsapling": ("testnet", "sapling", BECH32_CONST),
}


def _polymod(values: list[int]) -> int:
    gen = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if ((top >> i) & 1) else 0
    return chk


def _hrp_expand(hrp: str) -> list[int]:
    return [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]


def bech32_decode(text: str) -> tuple[str, list[int], int] | None:
    """Return (hrp, data_without_checksum, const) or None if invalid. No 90-char limit (ZIP-316)."""
    if any(ord(c) < 33 or ord(c) > 126 for c in text):
        return None
    if text.lower() != text and text.upper() != text:
        return None
    text = text.lower()
    pos = text.rfind("1")
    if pos < 1 or pos + 7 > len(text):
        return None
    hrp = text[:pos]
    if not all(c in CHARSET for c in text[pos + 1 :]):
        return None
    data = [CHARSET.find(c) for c in text[pos + 1 :]]
    const = _polymod(_hrp_expand(hrp) + data)
    if const not in (BECH32_CONST, BECH32M_CONST):
        return None
    return hrp, data[:-6], const


def bech32_encode(hrp: str, data: list[int], const: int) -> str:
    values = _hrp_expand(hrp) + data
    polymod = _polymod(values + [0] * 6) ^ const
    checksum = [(polymod >> 5 * (5 - i)) & 31 for i in range(6)]
    return hrp + "1" + "".join(CHARSET[d] for d in data + checksum)


@dataclass(frozen=True)
class AddressInfo:
    valid: bool
    network: str | None = None
    kind: str | None = None
    reason: str | None = None


def inspect_address(address: str) -> AddressInfo:
    address = (address or "").strip()
    if not address:
        return AddressInfo(False, reason="empty address")
    if address.startswith(("t1", "t3", "tm", "t2")):
        return AddressInfo(False, reason="transparent addresses are not accepted; use a shielded address")
    decoded = bech32_decode(address)
    if decoded is None:
        return AddressInfo(False, reason="invalid Bech32/Bech32m encoding or checksum")
    hrp, _data, const = decoded
    if hrp not in _HRPS:
        return AddressInfo(False, reason=f"unsupported address prefix '{hrp}'")
    network, kind, expected_const = _HRPS[hrp]
    if const != expected_const:
        return AddressInfo(False, reason=f"{kind} addresses must use {'Bech32m' if expected_const == BECH32M_CONST else 'Bech32'}")
    return AddressInfo(True, network=network, kind=kind)
