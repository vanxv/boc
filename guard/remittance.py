"""Payment channel: how a pain.001 batch reaches the bank.

The live Jinius Remittance plugs in by replacing the module behind RemittanceChannel.
MockRemittance (origin "MOCK") stores the XML and pretends to execute it after a short delay.
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol

from .apilog import ApiLog
from .clock import Clock

EXECUTION_DELAY_S = 2
SERVICE = "Jinius"
_BATCH_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


class RemittanceChannel(Protocol):
    origin: str

    def submit(self, batch_id: str, xml: str) -> None: ...
    def status(self, batch_id: str) -> str: ...
    def reset(self) -> None: ...


class LiveRemittance:
    """Real Jinius Remittance. Not available until we get API access."""
    origin = "LIVE"

    def submit(self, batch_id: str, xml: str) -> None:
        raise NotImplementedError("no Jinius API access yet")

    def status(self, batch_id: str) -> str:
        raise NotImplementedError("no Jinius API access yet")

    def reset(self) -> None:
        raise NotImplementedError("no Jinius API access yet")


class MockRemittance:
    """Simulated channel. submit() keeps the XML in <state_dir>/batches/; status() flips to
    "executed" once EXECUTION_DELAY_S seconds have passed on the clock. With `simulate_timeout`
    on, submit() raises TimeoutError and keeps nothing, like a request that never got an answer."""
    origin = "MOCK"

    def __init__(self, state_dir: Path, clock: Clock, apilog: ApiLog | None = None,
                 simulate_timeout: bool = False) -> None:
        self.dir = Path(state_dir) / "batches"
        self.clock, self.apilog = clock, apilog
        self.simulate_timeout = simulate_timeout

    def _path(self, batch_id: str, suffix: str) -> Path:
        if not _BATCH_ID.fullmatch(batch_id):
            raise ValueError(f"unsafe batch id: {batch_id!r}")
        return self.dir / f"{batch_id}{suffix}"

    def _log(self, method: str, path: str, status: int, start: datetime) -> None:
        if self.apilog:
            ms = int((self.clock.now() - start).total_seconds() * 1000)
            self.apilog.log_call(SERVICE, method, path, status, ms, self.origin)

    def submit(self, batch_id: str, xml: str) -> None:
        start = self.clock.now()
        if self.simulate_timeout:
            self._log("POST", "/remittance/batches", 504, start)
            raise TimeoutError("simulated: no answer from the payment channel")
        self.dir.mkdir(parents=True, exist_ok=True)
        self._path(batch_id, ".xml").write_text(xml, encoding="utf-8")
        self._path(batch_id, ".json").write_text(json.dumps({"submitted_at": start.isoformat()}), encoding="utf-8")
        self._log("POST", "/remittance/batches", 202, start)

    def status(self, batch_id: str) -> str:
        start = self.clock.now()
        try:
            meta = json.loads(self._path(batch_id, ".json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise KeyError(batch_id) from None
        done = start >= datetime.fromisoformat(meta["submitted_at"]) + timedelta(seconds=EXECUTION_DELAY_S)
        self._log("GET", "/remittance/batches/{id}", 200, start)
        return "executed" if done else "submitted"

    def reset(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)
