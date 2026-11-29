"""Single configuration object. Read from .env / environment once, at startup."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
MODES = ("demo", "prod")


@dataclass(frozen=True)
class Settings:
    port: int = 8000
    host: str = "127.0.0.1"                 # GUARD_HOST=0.0.0.0 on a hosting platform (Render, Docker)
    mode: str = "demo"                      # "demo" | "prod"
    state_dir: Path = ROOT / "data" / "state"
    web_dist: Path = ROOT / "web" / "dist"
    replay_dir: Path = ROOT / "data" / "replay"
    root: Path = ROOT
    cors_origin: str = "http://localhost:5173"
    api_token: str = field(default="", repr=False)   # GUARD_API_TOKEN: required Bearer token for /api/*; mandatory in prod
    simulate_timeout: bool = False          # GUARD_SIMULATE_TIMEOUT=1: the payment channel never answers
    # Bank of Cyprus sandbox (PSD2 AIS). Secrets are hidden from repr so they never reach logs.
    boc_client_id: str = field(default="", repr=False)
    boc_client_secret: str = field(default="", repr=False)
    boc_api_base: str = ""
    boc_token_url: str = ""
    boc_authorize_url: str = ""
    boc_redirect_uri: str = ""
    boc_scope_app: str = "TPPOAuth2Security"
    boc_scope_user: str = "UserOAuth2Security"
    boc_statement_days: int = 90
    boc_statement_max_count: int = 100
    boc_statement_cache_s: int = 600        # 10 min: PSD2 allows ~4 statement reads a day without the user
    # Jinius Integrations API (OAuth 2.0 client credentials). Empty id/secret -> the MOCK stub is used.
    jinius_client_id: str = field(default="", repr=False)
    jinius_client_secret: str = field(default="", repr=False)
    jinius_api_base: str = "https://api.integration.platform.cy"
    jinius_page_size: int = 50
    remittance_format: str = "json"         # Jinius remittance advice file: "json" or "xml" (pain.001.001.03)
    remittance_channel: str = "mock"        # JINIUS_REMITTANCE: "mock" (simulated) or "live" (Jinius Remittance)
    jinius_debtor_account: str = ""         # BoC account Jinius pays from (digits); empty -> the fixture client's


def load_settings(env_file: Path | None = None) -> Settings:
    """Environment variables override the .env file; empty values fall back to defaults."""
    values = {**dotenv_values(env_file or ROOT / ".env"), **os.environ}
    mode = (values.get("GUARD_MODE") or "demo").strip().lower()
    if mode not in MODES:
        raise ValueError(f"GUARD_MODE must be one of {MODES}, got {mode!r}")
    # GUARD_PORT wins; PORT is what hosting platforms such as Render assign.
    port = (values.get("GUARD_PORT") or values.get("PORT") or "").strip()
    def get(name: str, default: str = "") -> str:
        return (values.get(name) or default).strip()

    return Settings(
        port=int(port) if port else 8000, mode=mode, host=get("GUARD_HOST", "127.0.0.1"),
        replay_dir=Path(get("GUARD_REPLAY_DIR")).resolve() if get("GUARD_REPLAY_DIR") else ROOT / "data" / "replay",
        api_token=get("GUARD_API_TOKEN"),
        simulate_timeout=get("GUARD_SIMULATE_TIMEOUT").lower() in ("1", "true", "yes"),
        boc_client_id=get("BOC_CLIENT_ID"), boc_client_secret=get("BOC_CLIENT_SECRET"),
        boc_api_base=get("BOC_API_BASE").rstrip("/"), boc_token_url=get("BOC_TOKEN_URL"),
        boc_authorize_url=get("BOC_AUTHORIZE_URL"), boc_redirect_uri=get("BOC_REDIRECT_URI"),
        boc_scope_app=get("BOC_SCOPE_APP", "TPPOAuth2Security"),
        boc_scope_user=get("BOC_SCOPE_USER", "UserOAuth2Security"),
        boc_statement_days=int(get("BOC_STATEMENT_DAYS", "90")),
        boc_statement_max_count=int(get("BOC_STATEMENT_MAX_COUNT", "100")),
        boc_statement_cache_s=int(get("BOC_STATEMENT_CACHE_S", "600")),
        jinius_client_id=get("JINIUS_CLIENT_ID"), jinius_client_secret=get("JINIUS_CLIENT_SECRET"),
        jinius_api_base=get("JINIUS_API_BASE", "https://api.integration.platform.cy").rstrip("/"),
        jinius_page_size=int(get("JINIUS_PAGE_SIZE", "50")),
        remittance_format=_choice(get("JINIUS_REMITTANCE_FORMAT", "json").lower(), ("json", "xml"),
                                  "JINIUS_REMITTANCE_FORMAT"),
        remittance_channel=_choice(get("JINIUS_REMITTANCE", "mock").lower(), ("mock", "live"), "JINIUS_REMITTANCE"),
        jinius_debtor_account=get("JINIUS_DEBTOR_ACCOUNT"))


def _choice(value: str, allowed: tuple[str, ...], name: str) -> str:
    if value not in allowed:
        raise ValueError(f"{name} must be one of {allowed}, got {value!r}")
    return value
