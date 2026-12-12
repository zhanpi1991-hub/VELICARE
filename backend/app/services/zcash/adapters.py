"""Payment adapters.

PaymentAdapter is the seam between VEILCARE and Zcash infrastructure.

* SimulatedAdapter     — no blockchain involved. Produces NO payment URI and can be "confirmed" by a
                          button. Every response is labelled simulated. Allowed only on demonstration
                          campaigns.
* TestnetManualAdapter — real Zcash TESTNET request: ZIP-321 URI to the operator's own shielded
                          testnet address with an encrypted memo reference. Confirmation is attested
                          by the operator after checking the receiving wallet (which holds the viewing
                          capability) and recording the txid. No automated chain scanning yet.

Planned (not implemented — see research/ZCASH_INTEGRATION.md): an automated adapter that scans
compact blocks from a lightwalletd/Zaino testnet endpoint with the operator's UFVK.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ...config import Settings
from .address import inspect_address
from .zip321 import build_payment_uri


class PaymentUnavailable(Exception):
    pass


@dataclass(frozen=True)
class PaymentRequest:
    mode: str
    network: str
    recipient_address: str | None
    payment_uri: str | None
    confirmation_method: str


class PaymentAdapter(Protocol):
    mode: str

    def create_request(self, *, amount_zat: int, reference: str, campaign_title: str) -> PaymentRequest: ...


class SimulatedAdapter:
    mode = "simulated"

    def create_request(self, *, amount_zat: int, reference: str, campaign_title: str) -> PaymentRequest:
        return PaymentRequest(
            mode=self.mode,
            network="testnet",
            recipient_address=None,
            payment_uri=None,
            confirmation_method="simulation",
        )


class TestnetManualAdapter:
    mode = "testnet_manual"

    def __init__(self, receive_address: str):
        info = inspect_address(receive_address)
        if not receive_address:
            raise PaymentUnavailable(
                "Testnet payments are disabled: VEILCARE_TESTNET_RECEIVE_ADDRESS is not configured on the server."
            )
        if not info.valid:
            raise PaymentUnavailable(f"Configured testnet address is invalid: {info.reason}.")
        if info.network != "testnet":
            raise PaymentUnavailable("Configured address is a MAINNET address; the MVP only accepts testnet.")
        self.receive_address = receive_address

    def create_request(self, *, amount_zat: int, reference: str, campaign_title: str) -> PaymentRequest:
        uri = build_payment_uri(
            self.receive_address,
            amount_zat,
            memo=f"VEILCARE testnet ref {reference}",
            message=f"VEILCARE testnet donation - {campaign_title}"[:120],
        )
        return PaymentRequest(
            mode=self.mode,
            network="testnet",
            recipient_address=self.receive_address,
            payment_uri=uri,
            confirmation_method="operator_attested",
        )


def get_adapter(mode: str, settings: Settings) -> PaymentAdapter:
    if mode == "simulated":
        if not settings.allow_simulation:
            raise PaymentUnavailable("Simulated donations are disabled on this server.")
        return SimulatedAdapter()
    if mode == "testnet_manual":
        return TestnetManualAdapter(settings.testnet_receive_address)
    raise PaymentUnavailable(f"Unknown payment mode '{mode}'.")
