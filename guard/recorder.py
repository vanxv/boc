"""Record real API responses so they can be replayed later (origin REPLAY).

Raw responses never reach the disk: record() sanitizes first. Secrets are always masked.
Full IBANs are kept on purpose: sandbox test data is needed for IBAN matching, and the replay
directory is the one place besides pain.001 where a full IBAN may live.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

MASK = "***"
SECRET_KEYS = {
    "authorization", "access_token", "refresh_token", "id_token", "client_secret", "client_id",
    "subscriptionid", "subscription_id", "code", "jws", "payload", "signature", "x-jws-signature",
    "password", "passcode", "apikey",
}
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]*\.[A-Za-z0-9_-]*")
_BEARER = re.compile(r"Bearer\s+\S+", re.IGNORECASE)
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


def sanitize(obj: Any) -> Any:
    """Return a cleaned deep copy; the input is not modified."""
    if isinstance(obj, dict):
        return {k: MASK if isinstance(k, str) and k.lower() in SECRET_KEYS else sanitize(v)
                for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize(v) for v in obj]
    if isinstance(obj, str):
        return _BEARER.sub(MASK, _JWT.sub(MASK, obj))
    return obj


def _safe_name(value: str, what: str) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value) or ".." in value:
        raise ValueError(f"unsafe {what}: {value!r}")
    return value


class Recorder:
    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir)

    def _path(self, service: str, key: str) -> Path:
        return self.base_dir / _safe_name(service, "service") / f"{_safe_name(key, 'key')}.json"

    def record(self, service: str, key: str, obj: Any) -> Path:
        path = self._path(service, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(sanitize(obj), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return path

    def load(self, service: str, key: str) -> Any | None:
        path = self._path(service, key)
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
