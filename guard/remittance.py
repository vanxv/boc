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
PAYMENTS_PATH = "/v3/remittances/sent/payments"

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


class RemittanceRejected(Exception):
    """Jinius refused the file outright (HTTP 4xx on submit): nothing was initiated, no money moved."""


class RemittanceChannel(Protocol):
    origin: str

    def submit(self, file: RemittanceFile) -> str: ...          # -> processing id
    def status(self, processing_id: str) -> ChannelStatus: ...  # KeyError: the channel has no record
    def reset(self) -> None: ...


class LiveRemittance:
    """Jinius Remittance over the Integrations API (origin LIVE; JINIUS_REMITTANCE=live).

    The platform must have "Pay others with 1bank" connected (Settings -> Payments), otherwise Jinius
    answers 400 "OneBank payments deactivated" and the batch fails without any money moving.
    Every HTTP call goes to the feed through JiniusClient."""
    origin = "LIVE"

    def __init__(self, client) -> None:
        self.client = client                     # guard.sources.jinius.JiniusClient

    def validate(self, file: RemittanceFile) -> dict:
        """POST /v3/remittances/filevalidation: Jinius checks the file, initiates nothing."""
        return self.client.post_file("/v3/remittances/filevalidation", file.name, file.content, file.media_type,
                                     {"remittanceExecutionMethod": "Unspecified"})

    def submit(self, file: RemittanceFile) -> str:
        try:
            body = self.client.post_file(SUBMIT_PATH, file.name, file.content, file.media_type,
                                         {"RemittanceExecutionMethod": "Unspecified"})
        except (ValueError, PermissionError) as exc:      # 4xx: refused, nothing initiated
            raise RemittanceRejected(str(exc)) from exc
        pid = body.get("processingStatusId")
        if not pid:
            raise ConnectionError("Jinius accepted the file but returned no processingStatusId")
        return pid

    def status(self, processing_id: str) -> ChannelStatus:
        try:
            body = self.client.get(STATUS_PATH, path=f"{SUBMIT_PATH}/{processing_id}")
        except ValueError as exc:
            if "HTTP 404" in str(exc):
                raise KeyError(processing_id) from None
            raise ConnectionError(str(exc)) from exc
        st = ChannelStatus(body.get("remittanceStatus") or PROCESSING,
                           (body.get("remittancePaymentsProgress") or {}).get("allRemittancePaymentsStatus")
                           or UNSPECIFIED,
                           errors=[e.get("errorDescription") or e.get("errorCode") or ""
                                   for e in body.get("validationErrors") or []][:5])
        if body.get("failedDescription"):
            st.errors.append(body["failedDescription"])
        if st.remittance == SUBMITTED and body.get("batchNo"):
            st.payments = self._payments(body["batchNo"])
        return st

    def _payments(self, batch_no: str) -> dict[str, str]:
        out, page = {}, 1
        while page <= 10:
            body = self.client.get(PAYMENTS_PATH, {"batchNo": batch_no, "page": page, "pageSize": 50})
            for p in body.get("payments") or []:
                if p.get("paymentReferenceId"):
                    out[p["paymentReferenceId"]] = p.get("status") or PENDING_APPROVAL
            if page >= int((body.get("pageResponse") or {}).get("totalPages") or 1):
                break
            page += 1
        return out

    def reset(self) -> None:
        """Nothing to wipe on the Jinius side: a demo reset only forgets our own ledger."""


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
