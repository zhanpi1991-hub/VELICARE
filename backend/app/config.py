"""Runtime configuration loaded from environment variables (see .env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BACKEND_DIR / ".data"


def _load_dotenv() -> None:
    """Minimal .env loader (no extra dependency). Existing env vars win."""
    env_file = BACKEND_DIR / ".env"
    if not env_file.exists():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    database_url: str
    cors_origins: list[str]
    testnet_receive_address: str
    operator_token: str
    allow_simulation: bool
    data_dir: Path = field(default=DATA_DIR)
    issuer_id: str = "https://veilcare.local/issuer/demo"
    verifier_audience: str = "https://veilcare.local/verifier"
    credential_ttl_days: int = 30
    payment_intent_ttl_minutes: int = 60
    # Phase E1 automatic wallet verification. OFF by default. Even when on, E1 has no real
    # reader and no persistent verification state; see docs/architecture/E1_VERIFICATION_SERVICE.md.
    wallet_verification_enabled: bool = False


def get_settings() -> Settings:
    _load_dotenv()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    default_db = f"sqlite:///{(DATA_DIR / 'veilcare.db').as_posix()}"
    return Settings(
        database_url=os.getenv("VEILCARE_DATABASE_URL") or default_db,
        cors_origins=[
            o.strip()
            for o in (os.getenv("VEILCARE_CORS_ORIGINS") or "http://localhost:5173,http://127.0.0.1:5173").split(",")
            if o.strip()
        ],
        testnet_receive_address=(os.getenv("VEILCARE_TESTNET_RECEIVE_ADDRESS") or "").strip(),
        operator_token=(os.getenv("VEILCARE_OPERATOR_TOKEN") or "").strip(),
        allow_simulation=_bool("VEILCARE_ALLOW_SIMULATION", True),
        wallet_verification_enabled=_bool("VEILCARE_WALLET_VERIFICATION", False),
    )
