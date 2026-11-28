"""Single configuration object. Read from .env / environment once, at startup."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
MODES = ("demo", "prod")


@dataclass(frozen=True)
class Settings:
    port: int = 8000
    mode: str = "demo"                      # "demo" | "prod"
    state_dir: Path = ROOT / "data" / "state"
    web_dist: Path = ROOT / "web" / "dist"
    replay_dir: Path = ROOT / "data" / "replay"
    root: Path = ROOT
    cors_origin: str = "http://localhost:5173"


def load_settings(env_file: Path | None = None) -> Settings:
    """Environment variables override the .env file; empty values fall back to defaults."""
    values = {**dotenv_values(env_file or ROOT / ".env"), **os.environ}
    mode = (values.get("GUARD_MODE") or "demo").strip().lower()
    if mode not in MODES:
        raise ValueError(f"GUARD_MODE must be one of {MODES}, got {mode!r}")
    port = (values.get("GUARD_PORT") or "").strip()
    return Settings(port=int(port) if port else 8000, mode=mode)
