"""ZIP-321 payment request URIs (https://zips.z.cash/zip-0321).

Format used: zcash:<address>?amount=<ZEC decimal>&memo=<base64url, no padding>&message=<pct-encoded>
Any ZIP-321-aware wallet can open the link or scan it as a QR code. The donor's wallet
builds and signs the transaction locally — VEILCARE never sees keys.
"""

from __future__ import annotations

import base64
from decimal import Decimal
from urllib.parse import quote

ZAT_PER_ZEC = 100_000_000
MAX_MEMO_BYTES = 512


def format_zec(amount_zat: int) -> str:
    if amount_zat <= 0:
        raise ValueError("amount must be positive")
    value = (Decimal(amount_zat) / ZAT_PER_ZEC).quantize(Decimal("0.00000001"))
    text = format(value, "f").rstrip("0").rstrip(".")
    return text


def encode_memo(memo: str) -> str:
    raw = memo.encode("utf-8")
    if len(raw) > MAX_MEMO_BYTES:
        raise ValueError("memo exceeds 512 bytes")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def build_payment_uri(address: str, amount_zat: int, memo: str | None = None, message: str | None = None) -> str:
    params = [f"amount={format_zec(amount_zat)}"]
    if memo:
        params.append(f"memo={encode_memo(memo)}")
    if message:
        params.append(f"message={quote(message, safe='')}")
    return f"zcash:{address}?{'&'.join(params)}"
