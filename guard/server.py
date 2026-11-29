"""HTTP transport only: validation, status codes, serialization.

All business rules live in guard.payment and guard.risk; this module calls them and maps
their outcomes to HTTP. Run with: .venv/bin/python -m guard.server
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Literal

import hmac
import secrets
import threading
import time
import uuid
from contextlib import asynccontextmanager
from decimal import Decimal
from urllib.parse import quote

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import iban as ib
from . import payment
from . import simulation
from . import state as store
from .apilog import ApiLog, mask_ibans
from .clock import Clock, SystemClock
from .config import make_config
from .data import Context
from .money import D, q
from .recorder import Recorder
from .reconcile import reconcile
from .remittance import ChannelStatus, LiveRemittance, MockRemittance, RemittanceChannel, RemittanceRejected
from .remittance import VALIDATION_FAILED
from .risk import Decision, assess
from .settings import Settings, load_settings
from .sources import load_day
from .sources.boc_ais import BocError, BocSandboxAIS, make_client

DEFAULT_ORIGIN = "FIXTURE"       # PDF invoices from tools/synthetic_data; Jinius stub invoices say MOCK

CONFIRM_MESSAGES = {
    "risk_red": "Red cannot be cleared by confirmation: verify and pay manually in 1bank",
    "risk_green": "Only yellow invoices need confirmation",
    "no_iban": "The invoice has no IBAN to confirm: get the details from the supplier and pay in 1bank",
}
CANCEL_MESSAGES = {
    "risk_green": "Green invoices do not need to be cancelled",
}

PLACEHOLDER_HTML = (
    "<!doctype html><meta charset=utf-8><title>Herkos</title>"
    "<body style='font-family:sans-serif;padding:2rem'><h1>Herkos</h1>"
    "<p>Frontend is not built: run <code>npm run build</code> in <code>web/</code>.</p></body>"
)


def make_channel(settings: Settings, clock: Clock, apilog: ApiLog) -> RemittanceChannel:
    """JINIUS_REMITTANCE=live -> the real Jinius Remittance (needs Jinius credentials); else simulated."""
    if settings.remittance_channel == "live":
        from .sources.jinius import JiniusClient
        return LiveRemittance(JiniusClient(settings, clock=clock, apilog=apilog))
    return MockRemittance(settings.state_dir, clock, apilog, settings.simulate_timeout)


class AppState:
    """All mutable server state. Every mutation happens under `lock`."""

    def __init__(self, settings: Settings, clock: Clock, channel: RemittanceChannel | None = None,
                 boc: BocSandboxAIS | None = None) -> None:
        self.settings = settings
        self.clock = clock
        self.lock = threading.Lock()
        self.cfg = make_config()
        self.apilog = ApiLog(clock)
        self.recorder = Recorder(settings.replay_dir)
        self.channel: RemittanceChannel = channel or make_channel(settings, clock, self.apilog)
        self.cache: dict[str, Decision] = {}
        # Bank of Cyprus sandbox: display only, never an input to the decision. Own lock: the calls are slow.
        self.boc_lock = threading.Lock()
        self.boc_http = None if boc else make_client()
        self.boc = boc or BocSandboxAIS(self.boc_http, settings, clock, self.apilog, self.recorder)
        self.ctx: Context
        self.invoices: list[dict]
        self.ctx, self.invoices = load_day(settings.root, self.apilog, clock, settings)
        self.ledger = store.load_state(self.ctx, settings.state_dir)

    def reset(self) -> None:
        """Demo reset: wipe the state directory (except the BoC session) and start the day over."""
        self.channel.reset()
        if isinstance(self.channel, MockRemittance):
            self.channel.simulate_timeout = self.settings.simulate_timeout
        store.clear_state(self.settings.state_dir)
        self.ctx, self.invoices = load_day(self.settings.root, self.apilog, self.clock, self.settings)
        self.ledger = payment.Ledger()
        self.ledger.journal.append({"event": "demo_reset"})
        self.invalidate()

    def invalidate(self) -> None:
        self.cache.clear()

    def decision(self, inv: dict) -> Decision:
        d = self.cache.get(inv["id"])
        if d is None:
            d = self.cache[inv["id"]] = assess(inv, self.ctx, self.cfg)
        return d

    def find(self, invoice_id: str) -> dict:
        for inv in self.invoices:
            if inv["id"] == invoice_id:
                return inv
        raise api_error(404, "unknown_invoice", f"Invoice {invoice_id} not found")


# A submitted batch that Jinius has not acknowledged (no Submitted or final status) after this many
# seconds becomes "unknown": the money may or may not have left, so a human checks 1bank. Never resent.
# Once Jinius has acknowledged it, PendingApproval may last until the owner approves in 1bank or
# Jinius reports Expired: that is waiting, not a lost batch.
STUCK_AFTER_S = 30


def settle_batch(state: AppState, batch_id: str) -> None:
    """Ask the channel about one submitted batch and record the outcome. Call under state.lock.

    Jinius status                    → see payment.apply_status (Paid, not paid, still pending)
    channel has no record of it      → unknown (we cannot tell whether the money left)
    not acknowledged in STUCK_AFTER_S→ unknown
    channel unreachable for now      → stays submitted (until STUCK_AFTER_S if never acknowledged)
    """
    batch = state.ledger.batches[batch_id]
    if batch["status"] != payment.B_SUBMITTED:
        return
    if payment.batch_origin(batch_id, state.ledger) != state.channel.origin:
        payment.mark_unknown(batch_id, state.ctx, state.ledger, reason="channel_changed")
        _settled(state)
        return
    pid = batch.get("processing_id")
    if not pid:      # the submit call itself never answered: only the time limit can settle it
        st = None
    else:
        try:
            st = state.channel.status(pid)
        except KeyError:
            payment.mark_unknown(batch_id, state.ctx, state.ledger, reason="channel_has_no_record")
            _settled(state)
            return
        except (TimeoutError, ConnectionError, NotImplementedError):
            st = None
    if st is not None and payment.apply_status(batch_id, st, state.ctx, state.ledger):
        _settled(state)
    if batch["status"] != payment.B_SUBMITTED or batch.get("acknowledged"):
        return
    sent = batch.get("submitted_at")
    if sent and state.clock.now() - datetime.fromisoformat(sent) > timedelta(seconds=STUCK_AFTER_S):
        payment.mark_unknown(batch_id, state.ctx, state.ledger, reason="no_confirmation")
        _settled(state)


def settle_all(state: AppState) -> None:
    """Settle every submitted batch. Call under state.lock."""
    for batch_id, batch in list(state.ledger.batches.items()):
        if batch["status"] == payment.B_SUBMITTED:
            settle_batch(state, batch_id)


def _settled(state: AppState) -> None:
    state.invalidate()
    save_state(state)


def save_state(state: AppState) -> None:
    """Persist after every successful mutation, under the same lock as the mutation."""
    store.save_state(state.ledger, state.ctx, state.settings.state_dir, state.clock.now())


def api_error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def money(x) -> float:
    """JSON money: a number rounded to 2 decimals. All arithmetic stays in Decimal."""
    return float(q(x))


# ---------------------------------------------------------------- serialization

def serialize_invoice(state: AppState, inv: dict) -> dict:
    d = state.decision(inv)
    status = state.ledger.of(inv)
    due = inv.get("due_date")
    try:
        due_date = date.fromisoformat(str(due)).isoformat() if due else None
    except ValueError:
        due_date = None
    return {
        "id": inv["id"],
        "supplier": inv["supplier_name"],
        "invoice_no": inv["invoice_no"],
        "revision": payment.invoice_revision(inv),
        "amount": money(inv["amount"]),
        "currency": inv["currency"],
        "due_date": due_date,
        "remittance_problem": ((payment.invalid_amount_or_currency(inv) or payment.remittance_problem(inv, state.ctx, state.channel.origin))
                               if inv.get("channel") == "jinius" else None),
        "channel": inv.get("channel", "email_pdf"),
        "origin": inv.get("origin", DEFAULT_ORIGIN),
        "iban_masked": ib.masked(inv.get("iban") or ""),
        "iban_source": inv.get("iban_source", "invoice" if inv.get("iban") else None),
        "manual_details_available": d.level == "green" and status == payment.UNPAID
        and bool(payment.manual_account(state.ctx, inv)),
        "original_invoice_id": next((s.facts.get("original_id") for s in d.signals
                                     if s.id == "duplicate" and s.fired), None),
        "risk_level": d.level,
        "payment_status": status,
        "execution_origin": payment.execution_origin(inv, state.ledger),
        "score": d.score,
        "line": d.line,
        "action": d.action,
        "anomalies": [{k: v for k, v in a.items() if k in ("code", "text", "detail")}
                      for a in [*inv.get("anomalies", []), *d.anomalies]],
        "uses_mock": d.uses_mock,
        "pdf_url": f"/api/invoices/{quote(inv['id'], safe='')}/pdf" if inv.get("pdf") else None,
    }


def in_jinius(inv: dict) -> bool:
    return bool(inv.get("in_jinius", inv.get("channel") == "jinius"))


def is_stopped(item: dict) -> bool:
    """Money the owner stopped today: invoices cancelled with "Do not pay"."""
    return item["payment_status"] == payment.CANCELLED


def day_payload(state: AppState) -> dict:
    items = [serialize_invoice(state, inv) for inv in state.invoices]
    summary = {lvl: sum(1 for i in items if i["risk_level"] == lvl) for lvl in ("green", "yellow", "red")}
    summary["checks"] = sum(1 for s in state.cfg["signals"].values() if s["enabled"])
    stopped = {}
    for item in items:
        if is_stopped(item):
            currency = item["currency"]
            stopped[currency] = stopped.get(currency, Decimal("0")) + D(item["amount"])
    summary["stopped_amount"] = money(stopped.get("EUR", Decimal("0")))
    summary["stopped_by_currency"] = {ccy: money(value) for ccy, value in stopped.items()}
    suppliers: dict[str, bool] = {}
    for inv in state.invoices:
        suppliers[inv["supplier_id"]] = suppliers.get(inv["supplier_id"], True) and in_jinius(inv)
    return {
        "channel_origin": state.channel.origin,
        "demo": {"enabled": state.settings.mode == "demo",
                 "simulate_timeout": bool(getattr(state.channel, "simulate_timeout", False))},
        "jinius_origin": state.ctx.jinius_origin,
        "pay_day": state.ctx.pay_day.isoformat(),
        "summary": summary,
        "jinius_counter": {"outside": sum(1 for v in suppliers.values() if not v), "total": len(suppliers)},
        "invoices": items,
    }


def batch_view(batch: dict | None) -> dict:
    """Ledger status plus the Jinius stage (Processing, PendingApproval, Paid, Failed, ...)."""
    if batch is None:
        return {"status": "rejected", "jinius_status": None}
    jinius = batch.get("jinius") or {}
    view = {"status": batch["status"], "jinius_status": jinius.get("stage")}
    if "unpaid_ids" in batch:
        view["unpaid_ids"] = batch["unpaid_ids"]
    if jinius.get("errors"):
        view["jinius_errors"] = jinius["errors"]      # why Jinius refused (e.g. 1bank not connected)
    return view


def receipt(state: AppState, result: dict) -> dict:
    by_id = {x["id"]: x for x in state.invoices}
    per_supplier: dict[str, Decimal] = {}
    for i in result["accepted"]:
        inv = by_id.get(i)
        if inv is None:
            raise api_error(409, "receipt_unavailable", "Historical invoice details unavailable. Check the ledger.")
        per_supplier[inv["supplier_name"]] = per_supplier.get(inv["supplier_name"], Decimal("0")) + D(inv["amount"])
    return {"total": money(sum(per_supplier.values(), Decimal("0"))),
            "recipients": [{"supplier": name, "amount": money(value)} for name, value in per_supplier.items()],
            "channel_origin": state.channel.origin}


def pay_payload(state: AppState, result: dict) -> dict:
    """Public shape of a pay() result. The remittance file never leaves the server (full IBANs)."""
    batch = state.ledger.batches.get(result["batch_id"] or "")
    view = batch_view(batch)
    return {
        "batch_id": result["batch_id"],
        "status": "rejected" if not batch else "unknown" if batch["status"] == payment.UNKNOWN else "submitted",
        "jinius_status": view["jinius_status"],
        **(result.get("receipt") or receipt(state, result)),
        "rejected": result["rejected"],
    }


# ---------------------------------------------------------------- request models

class PayRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=100)
    request_id: str
    revisions: dict[str, str] | None = None

    @field_validator("request_id")
    @classmethod
    def _uuid(cls, v: str) -> str:
        return str(uuid.UUID(v))  # ValueError -> 422


class SimulateTimeout(BaseModel):
    on: bool


class ManualPaymentRequest(BaseModel):
    revision: str
    outcome: Literal["reported", "unknown"]


# ---------------------------------------------------------------- app

STATEMENT_ROWS = 50
CALLBACK_HTML = (
    "<!doctype html><meta charset=utf-8><title>Herkos</title>"
    "<body style='font-family:sans-serif;padding:2rem'><h1>Bank consent received</h1>"
    "<p>Copy the full address of this page from the browser bar and paste it into the "
    "<code>python -m guard.sources.boc_ais setup</code> console.</p></body>"
)


def statement_payload(res) -> dict:
    """Display shape of a statement. No recipient IBANs exist in it; any IBAN-like text is masked anyway."""
    rows = sorted(res.rows, key=lambda r: r["date"] or "", reverse=True)[:STATEMENT_ROWS]
    return {
        "origin": res.origin,
        "used_in_decision": res.used_in_decision,
        "fetched_at": res.fetched_at.isoformat() if res.fetched_at else None,
        "cached": res.cached,
        "rows": [{"date": r["date"], "amount": None if r["amount"] is None else money(r["amount"]),
                  "currency": r["currency"], "reference": mask_ibans(r["reference"] or ""),
                  "direction": r["direction"], "source": r["source"]} for r in rows],
    }


def create_app(settings: Settings | None = None, clock: Clock | None = None,
               channel: RemittanceChannel | None = None, boc: BocSandboxAIS | None = None,
               browser_code: str | None = None) -> FastAPI:
    settings = settings or load_settings()
    if settings.mode == "prod" and not settings.api_token:
        raise RuntimeError("GUARD_API_TOKEN must be set when GUARD_MODE=prod")
    state = AppState(settings, clock or SystemClock(), channel, boc)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        if state.boc_http is not None:
            state.boc_http.close()

    app = FastAPI(title="Herkos", lifespan=lifespan)
    app.state.guard = state

    # Only the loopback CLI opts in. The console link can be redeemed once and never enters access logs.
    browser_origin = f"http://127.0.0.1:{settings.port}"
    login_deadline = time.monotonic() + 600
    browser_session = secrets.token_urlsafe(32)
    session_deadline = 0.0

    if settings.api_token and browser_code:
        @app.post("/local-session", include_in_schema=False)
        async def local_session(request: Request) -> Response:
            nonlocal browser_code, session_deadline
            code = request.headers.get("x-guard-login", "")
            if (request.headers.get("origin") != browser_origin or not browser_code
                    or time.monotonic() >= login_deadline
                    or not hmac.compare_digest(code.encode(), browser_code.encode())):
                raise api_error(401, "unauthorized", "Open a fresh link from the Herkos console")
            browser_code = None
            session_deadline = time.monotonic() + 8 * 3600
            response = Response(status_code=204, headers={"Cache-Control": "no-store"})
            response.set_cookie("guard_local", browser_session, httponly=True, samesite="strict",
                                max_age=8 * 3600, path="/api")
            return response

    @app.middleware("http")
    async def _auth(request: Request, call_next):
        """Bearer-token gate for /api/*. Off only in demo mode without a token. Preflight passes."""
        origin = request.headers.get("origin")
        if (request.url.path.startswith("/api/") and request.method not in ("GET", "HEAD", "OPTIONS")
                and origin and origin not in (browser_origin, f"http://localhost:{settings.port}", settings.cors_origin)):
            return JSONResponse(status_code=403, content={"detail": {
                "code": "untrusted_origin", "message": "Browser origin is not allowed to change this payment day"}})
        if (settings.api_token and request.url.path.startswith("/api/") and request.method != "OPTIONS"):
            given = request.headers.get("authorization", "")
            expected = f"Bearer {settings.api_token}"
            local = (session_deadline > time.monotonic()
                     and request.headers.get("host") == f"127.0.0.1:{settings.port}"
                     and (request.method == "GET" or request.headers.get("origin") == browser_origin)
                     and hmac.compare_digest(request.cookies.get("guard_local", "").encode(), browser_session.encode()))
            if not local and not hmac.compare_digest(given.encode(), expected.encode()):
                return JSONResponse(status_code=401, content={"detail": {
                    "code": "unauthorized", "message": "Missing or invalid API token"}})
        return await call_next(request)

    app.add_middleware(CORSMiddleware, allow_origins=[settings.cors_origin],
                       allow_methods=["*"], allow_headers=["*"])

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
        msg = f"{where}: {first.get('msg', 'invalid request')}" if where else "invalid request"
        return JSONResponse(status_code=422, content={"detail": {"code": "validation_error", "message": msg}})

    @app.get("/api/day")
    def get_day() -> dict:
        with state.lock:
            settle_all(state)   # a page reload must not leave invoices pending forever
            return day_payload(state)

    @app.post("/api/day/refresh")
    def refresh_day() -> dict:
        with state.lock:
            settle_all(state)
            ctx, invoices = load_day(settings.root, state.apilog, state.clock, settings)
            ledger = store.load_state(ctx, settings.state_dir)
            state.ctx, state.invoices, state.ledger = ctx, invoices, ledger
            state.invalidate()
            return day_payload(state)

    @app.get("/api/invoices/{invoice_id}/pdf")
    def invoice_pdf(invoice_id: str) -> FileResponse:
        """The invoice's own PDF file, shown inline, so the owner can see what the forensic check read."""
        with state.lock:
            inv = state.find(invoice_id)
            rel, number = inv.get("pdf"), str(inv.get("invoice_no") or invoice_id)
            path = state.ctx.pdf_path(rel).resolve() if rel else None
        pdfs = (settings.root / "data" / "pdfs").resolve()
        if path is None or not path.is_relative_to(pdfs) or not path.is_file():
            raise api_error(404, "no_pdf", f"Invoice {invoice_id} has no PDF file")
        # Named after the invoice number, as the owner received it: the file name on disk says "forged".
        name = "".join(c if c.isalnum() or c in "-_." else "-" for c in number) + ".pdf"
        return FileResponse(path, media_type="application/pdf", headers={
            "Content-Disposition": f'inline; filename="{name}"', "Cache-Control": "no-store"})

    @app.post("/api/invoices/{invoice_id}/confirm")
    def confirm(invoice_id: str) -> dict:
        return _mutate_invoice(state, invoice_id, payment.confirm, CONFIRM_MESSAGES)

    @app.post("/api/invoices/{invoice_id}/cancel")
    def cancel(invoice_id: str) -> dict:
        return _mutate_invoice(state, invoice_id, payment.cancel, CANCEL_MESSAGES)

    @app.get("/api/invoices/{invoice_id}/manual-details")
    def manual_details(invoice_id: str, revision: str, response: Response) -> dict:
        with state.lock:
            inv = state.find(invoice_id)
            if payment.invoice_revision(inv) != revision:
                raise api_error(409, "invoice_changed", "Invoice details changed. Refresh invoices.")
            iban = payment.manual_account(state.ctx, inv)
            if (not iban or state.decision(inv).level != "green"
                    or state.ledger.of(inv) != payment.UNPAID):
                raise api_error(409, "manual_details_unavailable", "Verified details are unavailable for this invoice.")
            response.headers["Cache-Control"] = "no-store"
            return {"iban": iban}

    @app.post("/api/invoices/{invoice_id}/manual-payment")
    def manual_payment(invoice_id: str, req: ManualPaymentRequest) -> dict:
        with state.lock:
            inv = state.find(invoice_id)
            if payment.invoice_revision(inv) != req.revision:
                raise api_error(409, "invoice_changed", "Invoice details changed. Refresh invoices.")
            try:
                payment.record_manual_payment(state.ctx, inv, state.ledger, req.outcome)
            except ValueError as exc:
                raise api_error(409, str(exc), "This invoice is unavailable for manual payment recording.") from exc
            save_state(state)
            return serialize_invoice(state, inv)

    @app.post("/api/pay")
    def pay(req: PayRequest) -> dict:
        with state.lock:
            known = req.request_id in state.ledger.requests
            result = payment.pay(req.ids, state.ctx, state.ledger, request_id=req.request_id,
                                 now=state.clock.now(), kind=settings.remittance_format, revisions=req.revisions,
                                 channel_origin=state.channel.origin)
            if not known:
                result["receipt"] = receipt(state, result)
            if not known and result["batch_id"]:
                bid = result["batch_id"]
                batch = state.ledger.batches[bid]
                batch["submitted_at"] = state.clock.now().isoformat()
                # Write the intent BEFORE calling the bank: a crash after the call must leave a
                # pending batch on disk (settled to "unknown" on restart), never a free-to-repay invoice.
                save_state(state)
                try:
                    batch["processing_id"] = state.channel.submit(result["file"])
                    batch["jinius"] = {"remittance": "Processing", "all_payments": "Unspecified", "stage": "Processing"}
                except RemittanceRejected as exc:
                    # Refused outright: nothing was initiated, the invoices are payable again.
                    payment.apply_status(bid, ChannelStatus(VALIDATION_FAILED, errors=[str(exc)[:200]]),
                                         state.ctx, state.ledger)
                except (TimeoutError, ConnectionError):
                    # The money may or may not have left. Never resend automatically: needs a human in 1bank.
                    payment.mark_unknown(bid, state.ctx, state.ledger, reason="timeout")
            state.invalidate()
            save_state(state)
            return pay_payload(state, result)

    @app.get("/api/pay/{request_id}")
    def get_pay(request_id: str) -> dict:
        with state.lock:
            result = payment.lookup_request(request_id, state.ledger)
            if result is None:
                raise api_error(404, "unknown_request", "No payment request with this id reached the server")
            return pay_payload(state, result)

    @app.get("/api/batches/{batch_id}")
    def get_batch(batch_id: str) -> dict:
        with state.lock:
            batch = state.ledger.batches.get(batch_id)
            if batch is None:
                raise api_error(404, "unknown_batch", f"Batch {batch_id} not found")
            settle_batch(state, batch_id)
            return batch_view(batch)

    @app.get("/api/log")
    def get_log() -> list:
        return state.apilog.recent(50)

    @app.get("/api/boc/balance")
    def boc_balance() -> dict:
        with state.boc_lock:
            try:
                result = state.boc.balance()
            except BocError as exc:
                raise api_error(502, "boc_error", str(exc)) from exc
        accounts = result.data if isinstance(result.data, list) else [result.data]
        rows = []
        for account in accounts:
            if not isinstance(account, dict):
                continue
            balances = [account] if "balanceType" in account else account.get("balances") or []
            for row in balances:
                rows.append({"type": row.get("balanceType"), "amount": row.get("amount"),
                             "currency": row.get("currency") or account.get("currency")})
        return {"origin": result.origin, "rows": rows}

    @app.get("/api/boc/statement")
    def boc_statement() -> dict:
        """Bank of Cyprus sandbox statement (LIVE, else REPLAY, else FIXTURE). Display only."""
        with state.boc_lock:
            try:
                return statement_payload(state.boc.statement())
            except BocError as exc:
                raise api_error(502, "boc_error", str(exc)) from exc

    @app.get("/api/reconciliation")
    def get_reconciliation() -> dict:
        """Invoices vs the bank statement. Display only; never changes a payment status."""
        with state.boc_lock:
            try:
                st = state.boc.statement()
            except BocError as exc:
                raise api_error(502, "boc_error", str(exc)) from exc
        with state.lock:
            return {"origin": st.origin, **reconcile(state.invoices, state.ledger, st.rows)}

    @app.get("/boc/callback", response_class=HTMLResponse, include_in_schema=False)
    def boc_callback() -> str:
        return CALLBACK_HTML  # static on purpose: the authorization code is never echoed

    @app.post("/api/demo/simulate_timeout")
    def simulate_timeout(req: SimulateTimeout) -> dict:
        if settings.mode != "demo":
            raise api_error(403, "demo_only", "Failure simulation is available only in demo mode")
        with state.lock:
            if not isinstance(state.channel, MockRemittance):
                raise api_error(403, "mock_only", "Timeout simulation requires the simulated channel")
            state.channel.simulate_timeout = req.on
        return {"simulate_timeout": req.on}

    @app.post("/api/demo/simulate_api")
    def simulate_api() -> dict:
        """Self-check of every integration with invented answers; no network, demo state untouched."""
        if settings.mode != "demo":
            raise api_error(403, "demo_only", "API simulation is available only in demo mode")
        with state.lock:
            return simulation.run(state.apilog)

    @app.post("/api/demo/reset")
    def demo_reset() -> dict:
        if settings.mode != "demo":
            raise api_error(403, "demo_only", "Reset is available only in demo mode")
        with state.lock:
            if (state.channel.origin == "LIVE"
                    or any(payment.batch_origin(bid, state.ledger) != "MOCK" for bid in state.ledger.batches)):
                raise api_error(403, "live_channel", "Reset requires a demonstrably simulated payment history")
            state.apilog.clear()
            state.reset()
            save_state(state)
        return {"status": "reset"}

    _mount_frontend(app, settings)
    return app


def _mutate_invoice(state: AppState, invoice_id: str, action, messages: dict[str, str]) -> dict:
    with state.lock:
        inv = state.find(invoice_id)
        try:
            action(state.ctx, inv, state.ledger)
        except ValueError as exc:
            code = str(exc)
            if code.startswith("payment_status_"):
                message = f"Invoice is already {code.removeprefix('payment_status_')}"
            else:
                message = messages.get(code, code)
            raise api_error(409, code, message) from exc
        state.invalidate()
        save_state(state)
        return serialize_invoice(state, inv)


def _mount_frontend(app: FastAPI, settings: Settings) -> None:
    """Static frontend at "/". Registered last, so /api/* and /boc/* routes win."""
    if (settings.web_dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=settings.web_dist, html=True), name="web")
    else:
        @app.get("/", response_class=HTMLResponse, include_in_schema=False)
        def placeholder() -> str:
            return PLACEHOLDER_HTML


def main() -> None:
    settings = load_settings()
    try:
        code = secrets.token_urlsafe(32) if settings.api_token else None
        app = create_app(settings, browser_code=code)
        if code:
            print(f"Local dashboard (single use, 10 minutes): http://127.0.0.1:{settings.port}/#login={code}", flush=True)
    except store.StateError as exc:
        raise SystemExit(f"Cannot start: {exc}") from exc
    uvicorn.run(app, host=settings.host, port=settings.port, workers=1, proxy_headers=True)


if __name__ == "__main__":
    main()
