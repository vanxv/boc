"""Call feed: a ring buffer of the last external API calls, shown on the dashboard.

Only templates and masked values go in: no query strings, no real identifiers, no full IBANs.
"""
from __future__ import annotations

import re
import threading
from collections import deque

from . import iban as ib
from .clock import Clock

CAPACITY = 200
_IBAN = re.compile(r"\b[A-Za-z]{2}\d{2}[A-Za-z0-9]{11,30}\b")


def mask_ibans(text: str) -> str:
    """Replace anything that looks like an IBAN with its masked form."""
    return _IBAN.sub(lambda m: ib.masked(m.group(0)), text)


def clean_path(path: str) -> str:
    """Drop the query string and mask anything that looks like an IBAN."""
    return mask_ibans(path.split("?", 1)[0])


class ApiLog:
    def __init__(self, clock: Clock, capacity: int = CAPACITY) -> None:
        self._clock = clock
        self._events: deque[dict] = deque(maxlen=capacity)
        self._lock = threading.Lock()

    def log_call(self, service: str, method: str, path: str, status: int, ms: int, origin: str) -> None:
        event = {"ts": self._clock.now().isoformat(), "service": service, "method": method.upper(),
                 "path": clean_path(path), "status": status, "ms": ms, "origin": origin}
        with self._lock:
            self._events.append(event)

    def recent(self, limit: int = 50) -> list[dict]:
        """Newest first."""
        with self._lock:
            return list(reversed(self._events))[:limit]

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
