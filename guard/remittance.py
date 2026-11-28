"""Payment channel: how a remittance advice file reaches Jinius Remittance, and what Jinius answers.

Flow (Jinius API Technical Guide, "Remittance API guidelines"):
  POST /v3/remittances (multipart file)      -> 202 {processingStatusId}
  GET  /v3/remittances/{processingId}        -> remittanceStatus + allRemittancePaymentsStatus
  GET  /v3/remittances/sent/payments?batchNo -> status of each payment (by paymentReference)

  remittanceStatus      Processing -> ValidationSuccessful -> Submitted      | ValidationFailed | Failed
  payments (overall)    Unspecified -> Pending -> Completed                  | Failed
  each payment          PendingApproval (the owner approves in 1bank) -> Paid
                        | Failed | RejectedByUser | DocumentValidationFailed | Expired

The live Jinius Remittance plugs in by replacing the module behind RemittanceChannel.
MockRemittance (origin "MOCK") keeps the file and walks through the same statuses on the clock.
"""
from __future__ import annotations

import json
import re
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol

from .apilog import ApiLog
from .clock import Clock
from .remittance_file import RemittanceFile

SERVICE = "Jinius"
SUBMIT_PATH, STATUS_PATH = "/v3/remittances", "/v3/remittances/{processingId}"

# remittanceStatus
PROCESSING, VALIDATION_OK, SUBMITTED = "Processing", "ValidationSuccessful", "Submitted"
FAILED, VALIDATION_FAILED = "Failed", "ValidationFailed"
# allRemittancePaymentsStatus
UNSPECIFIED, PENDING, COMPLETED = "Unspecified", "Pending", "Completed"
# remittance payment status
PENDING_APPROVAL, PAID = "PendingApproval", "Paid"
NOT_PAID = {"Failed", "RejectedByUser", "DocumentValidationFailed", "Expired"}

# Mock timeline from the moment the file is submitted.
PROCESSING_S = 1          # Processing, nothing initiated yet
APPROVAL_S = 3            # then PendingApproval in 1bank for this long, then Paid
_SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


@dataclass
class ChannelStatus:
    remittance: str
    all_payments: str = UNSPECIFIED
    payments: dict[str, str] = field(default_factory=dict)   # paymentReference -> payment status
    errors: list[str] = field(default_factory=list)


class RemittanceChannel(Protocol):
    origin: str

    def submit(self, file: RemittanceFile) -> str: ...          # -> processing id
    def status(self, processing_id: str) -> ChannelStatus: ...  # KeyError: the channel has no record
    def reset(self) -> None: ...


class LiveRemittance:
    """Real Jinius Remittance. Waits for API access (and Mock Payment Settings on the platform)."""
    origin = "LIVE"

    def submit(self, file: RemittanceFile) -> str:
        raise NotImplementedError("no Jinius API access yet")

    def status(self, processing_id: str) -> ChannelStatus:
        raise NotImplementedError("no Jinius API access yet")

    def reset(self) -> None:
        raise NotImplementedError("no Jinius API access yet")


class MockRemittance:
    """Simulated Jinius Remittance. submit() keeps the file in <state_dir>/batches/ and answers with
    a processing id; status() walks Processing -> Submitted (PendingApproval) -> Paid on the clock.
    Like Jinius, it refuses a remittanceAdviceId already used unless all its payments failed.
    With `simulate_timeout` on, submit() raises TimeoutError and keeps nothing."""
    origin = "MOCK"

    def __init__(self, state_dir: Path, clock: Clock, apilog: ApiLog | None = None,
                 simulate_timeout: bool = False) -> None:
        self.dir = Path(state_dir) / "batches"
        self.clock, self.apilog = clock, apilog
        self.simulate_timeout = simulate_timeout

    def _path(self, name: str) -> Path:
        if not _SAFE.fullmatch(name) or ".." in name:
            raise ValueError(f"unsafe name: {name!r}")
        return self.dir / name

    def _log(self, method: str, path: str, status: int, start: datetime) -> None:
        if self.apilog:
            ms = int((self.clock.now() - start).total_seconds() * 1000)
            self.apilog.log_call(SERVICE, method, path, status, ms, self.origin)

    def _records(self) -> list[dict]:
        if not self.dir.is_dir():
            return []
        return [json.loads(p.read_text(encoding="utf-8")) for p in self.dir.glob("*.processing.json")]

    def submit(self, file: RemittanceFile) -> str:
        start = self.clock.now()
        if self.simulate_timeout:
            self._log("POST", SUBMIT_PATH, 504, start)
            raise TimeoutError("simulated: no answer from the payment channel")
        reused = any(r["advice_id"] == file.advice_id and self._compute(r).all_payments != FAILED
                     for r in self._records())
        pid = str(uuid.uuid4())
        self.dir.mkdir(parents=True, exist_ok=True)
        self._path(file.name).write_text(file.content, encoding="utf-8")
        self._path(f"{pid}.processing.json").write_text(json.dumps({
            "processing_id": pid, "advice_id": file.advice_id, "file": file.name, "submitted_at": start.isoformat(),
            "refs": sorted(file.refs), "rejected": "remittanceAdviceId already used" if reused else None}),
            encoding="utf-8")
        self._log("POST", SUBMIT_PATH, 202, start)
        return pid

    def _compute(self, rec: dict) -> ChannelStatus:
        if rec.get("rejected"):
            return ChannelStatus(VALIDATION_FAILED, UNSPECIFIED, errors=[rec["rejected"]])
        age = self.clock.now() - datetime.fromisoformat(rec["submitted_at"])
        if age < timedelta(seconds=PROCESSING_S):
            return ChannelStatus(PROCESSING)
        if age < timedelta(seconds=PROCESSING_S + APPROVAL_S):
            return ChannelStatus(SUBMITTED, PENDING, {r: PENDING_APPROVAL for r in rec["refs"]})
        return ChannelStatus(SUBMITTED, COMPLETED, {r: PAID for r in rec["refs"]})

    def status(self, processing_id: str) -> ChannelStatus:
        start = self.clock.now()
        try:
            rec = json.loads(self._path(f"{processing_id}.processing.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._log("GET", STATUS_PATH, 404, start)
            raise KeyError(processing_id) from None
        self._log("GET", STATUS_PATH, 200, start)
        return self._compute(rec)

    def reset(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)
