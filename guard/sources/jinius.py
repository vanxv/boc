"""Jinius invoice sources: the live Integrations API and a stub that answers in the same format.

Format: GET /v3/invoices/payable from the Jinius API Technical Guide (Postman collection
"Jinius Integrations API", 07.10.2026). What the guide fixes and this module relies on:

  * a Jinius invoice has NO IBAN. The issuer is known only by its tax ids (issuerVatNumber,
    issuerTaxIdNumber, issuerCompanyRegistrationNumber); a supplier is matched by 2 of the 3,
    the same rule Jinius uses for remittance files. The IBAN to pay comes from our verified
    supplier record, never from the invoice: an invoice cannot smuggle in new payment details.
    No verified IBAN -> the invoice has none and the checks floor it at yellow;
  * statuses: WaitingApproval, Approved, Paid, Rejected, Voided, InReview. Only Approved invoices
    enter the payment day (the owner already accepted them in Jinius and they are not paid);
  * an invoice is unique by documentNumber + the year of issueDate (the duplicate key);
  * OneBank and manual payments can be partial: the amount due is totalAmount minus `payments`;
  * pages: page / pageSize, the answer carries pageResponse {currentPage, totalPages, totalItems};
  * auth: OAuth 2.0 client credentials, POST {base}/oauth/token, then a Bearer token.

Every dependency on that format lives in this module. The checks see only Herkos invoices.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx

from ..apilog import ApiLog
from ..clock import Clock, SystemClock
from ..data import Context
from ..money import D, q
from ..settings import Settings
from ..signals import active_confirmed_ibans
from . import NotConfigured

SERVICE = "Jinius"
PAYABLE = "Approved"
INVOICES_PATH = "/v3/invoices/payable"
TOKEN_PATH = "/oauth/token"
TAX_FIELDS = (("vat_number", "issuerVatNumber"), ("tin", "issuerTaxIdNumber"),
              ("company_reg_no", "issuerCompanyRegistrationNumber"))
MAX_PAGES = 20                       # 20 x 50 invoices: far above a micro-business payment day
TOKEN_MARGIN = timedelta(seconds=60)


# ---------------------------------------------------------------- format

def _day(value: str | None) -> str | None:
    """'2026-11-24T09:00:00Z' or '2026-11-24' -> '2026-11-24'."""
    return value[:10] if value else None


def _norm_id(value: str | None) -> str:
    return "".join((value or "").split()).upper()


def amount_due(doc: dict) -> Decimal:
    """totalAmount minus what was already paid on the invoice (partial OneBank / manual payments)."""
    paid = sum((D(p.get("amount") or 0) for p in doc.get("payments") or []), Decimal("0"))
    return q(D(doc.get("totalAmount") or 0) - paid)


def is_payable(doc: dict) -> bool:
    """Only an Approved invoice with something left to pay enters the day."""
    return (doc.get("kind") in (None, "", "Invoice") and doc.get("status") == PAYABLE
            and amount_due(doc) > 0)


def issuer_tax_ids(doc: dict) -> dict[str, str]:
    return {ours: _norm_id(doc.get(theirs)) for ours, theirs in TAX_FIELDS if _norm_id(doc.get(theirs))}


def match_supplier(tax_ids: dict[str, str], suppliers: dict[str, dict]) -> str | None:
    """Supplier whose reference agrees with the invoice issuer on at least 2 of VAT / TIN / company
    registration number and contradicts it on none. Several candidates -> None (never guess)."""
    found = []
    for sid, sup in suppliers.items():
        same = conflict = 0
        for field, value in tax_ids.items():
            ref, value = _norm_id(sup.get(field)), _norm_id(value)
            if ref and value:
                same += ref == value
                conflict += ref != value
        if same >= 2 and not conflict:
            found.append(sid)
    return found[0] if len(found) == 1 else None


def map_jinius_invoice(doc: dict, client_id: str) -> dict:
    """One Jinius document -> a Herkos invoice. supplier_id and iban are resolved later (resolve())."""
    issuer = doc.get("issuerLegalEntityDetails") or {}
    inv = {
        "id": f"JIN-{doc['id']}",
        "jinius_id": doc["id"],
        "client_id": client_id,
        "supplier_id": None,
        "supplier_name": issuer.get("registeredBusinessName") or "Unknown supplier",
        "supplier_tax_ids": issuer_tax_ids(doc),
        "invoice_no": doc["documentNumber"],
        "date": _day(doc.get("issueDate")),
        "due_date": _day(doc.get("dueDate")),
        "amount": amount_due(doc),
        "currency": doc.get("currency") or "",
        "iban": None,
        "iban_source": None,
        "jinius_status": doc.get("status"),
        "pdf": None, "email_id": None, "channel": "jinius", "in_jinius": True,
    }
    if doc.get("_fixture_case"):
        inv["case"] = doc["_fixture_case"]
    return inv


def reference_iban(supplier_id: str, ctx: Context) -> str | None:
    """The verified IBAN to pay this supplier: the only active confirmed one, or, with several, the
    one we paid last. Nothing verified -> None (the checks then floor the invoice at yellow)."""
    sup = ctx.suppliers.get(supplier_id) or {}
    confirmed = active_confirmed_ibans(sup, ctx.pay_day)
    if len(confirmed) <= 1:
        return confirmed[0] if confirmed else None
    norm = {"".join(x.split()).upper(): x for x in confirmed}
    for p in sorted(ctx.supplier_history(supplier_id), key=lambda p: p["date"], reverse=True):
        hit = norm.get("".join((p.get("iban") or "").split()).upper())
        if hit:
            return hit
    return None


def resolve(inv: dict, ctx: Context) -> dict:
    """Attach our supplier record and its verified IBAN. An issuer we do not know gets a provisional
    supplier record (no history, no IBAN), so every check treats it as a new supplier."""
    sid = match_supplier(inv["supplier_tax_ids"], ctx.suppliers)
    if sid is None:
        ids = inv["supplier_tax_ids"]
        sid = "JIN-LE-" + (ids.get("tin") or ids.get("vat_number") or ids.get("company_reg_no") or inv["jinius_id"])
        ctx.suppliers.setdefault(sid, {"id": sid, "name": inv["supplier_name"], "phone": None, "phone_source": None,
                                       "in_jinius": True, "confirmed_ibans": [], "provisional": True, **ids})
    else:
        inv["supplier_name"] = ctx.suppliers[sid]["name"]
    inv["supplier_id"] = sid
    inv["iban"] = reference_iban(sid, ctx)
    inv["iban_source"] = "supplier_record" if inv["iban"] else None
    return inv


def to_guard(docs: list[dict], ctx: Context, origin: str) -> list[dict]:
    return [{**resolve(map_jinius_invoice(d, ctx.client_id), ctx), "origin": origin} for d in docs if is_payable(d)]


# ---------------------------------------------------------------- stub

class JiniusStubSource:
    """Responses modelled by us (origin MOCK) in the documented format, not a recording of the service."""
    name, origin = "jinius_stub", "MOCK"
    path_template = INVOICES_PATH

    def __init__(self, ctx: Context, path: Path | None = None) -> None:
        self.ctx = ctx
        self.path = Path(path) if path else Path(ctx.root) / "data" / "fixtures" / "jinius_invoices.json"

    def fetch(self, pay_day: date) -> list[dict]:
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        return to_guard(raw.get("documents") or [], self.ctx, self.origin)


# ---------------------------------------------------------------- live

@dataclass
class _Token:
    value: str
    expires_at: datetime


class JiniusClient:
    """OAuth 2.0 client credentials + GET with one retry on 401. Every request goes to the call feed."""

    def __init__(self, settings: Settings, http: httpx.Client | None = None, clock: Clock | None = None,
                 apilog: ApiLog | None = None) -> None:
        if not (settings.jinius_client_id and settings.jinius_client_secret):
            raise NotConfigured("JINIUS_CLIENT_ID / JINIUS_CLIENT_SECRET are not set in .env")
        self.cfg, self.clock, self.apilog = settings, clock or SystemClock(), apilog
        self.http = http or httpx.Client(timeout=httpx.Timeout(10.0, connect=3.0))
        self._token: _Token | None = None

    def _send(self, method: str, template: str, url: str, **kw) -> httpx.Response:
        start = self.clock.now()
        try:
            resp = self.http.request(method, url, **kw)
        except httpx.HTTPError as exc:
            self._log(method, template, 0, start)
            raise ConnectionError(f"Jinius {template}: {type(exc).__name__}") from exc
        self._log(method, template, resp.status_code, start)
        return resp

    def _log(self, method: str, template: str, status: int, start: datetime) -> None:
        if self.apilog:
            ms = int((self.clock.now() - start).total_seconds() * 1000)
            self.apilog.log_call(SERVICE, method, template, status, ms, "LIVE")

    def token(self, force: bool = False) -> str:
        if not force and self._token and self.clock.now() < self._token.expires_at - TOKEN_MARGIN:
            return self._token.value
        resp = self._send("POST", TOKEN_PATH, self.cfg.jinius_api_base + TOKEN_PATH, data={
            "grant_type": "client_credentials", "client_id": self.cfg.jinius_client_id,
            "client_secret": self.cfg.jinius_client_secret})
        if resp.status_code >= 500:
            raise ConnectionError(f"Jinius token endpoint: HTTP {resp.status_code}")
        if resp.status_code != 200:
            raise PermissionError(f"Jinius rejected the client credentials: HTTP {resp.status_code}")
        body = resp.json()
        ttl = int(body.get("expires_in") or 3600)
        self._token = _Token(body["access_token"], self.clock.now() + timedelta(seconds=ttl))
        return self._token.value

    def get(self, template: str, params: dict | None = None, path: str | None = None) -> dict:
        """GET {base}{path or template}. `template` is what the feed shows (ids stay out of it)."""
        return self._call("GET", template, path, params=params)

    def post_file(self, template: str, name: str, content: str, media_type: str, fields: dict | None = None) -> dict:
        """multipart/form-data upload, as the Remittance endpoints take the advice file."""
        return self._call("POST", template, None, files={"file": (name, content.encode("utf-8"), media_type)},
                          data=fields or {})

    def _call(self, method: str, template: str, path: str | None, **kw) -> dict:
        for attempt in (0, 1):
            resp = self._send(method, template, self.cfg.jinius_api_base + (path or template),
                              headers={"Authorization": f"Bearer {self.token(force=attempt == 1)}",
                                       "Accept": "application/json"}, **kw)
            if resp.status_code != 401:
                break
        if resp.is_redirect or resp.status_code >= 500 or resp.status_code in (401, 408, 409, 429):
            raise ConnectionError(f"Jinius {template}: HTTP {resp.status_code}")
        if 200 <= resp.status_code < 300 and resp.status_code not in (200, 201, 202):
            raise ConnectionError(f"Jinius {template}: unexpected HTTP {resp.status_code}")
        if resp.status_code >= 400:
            # error body is {"StatusCode": ..., "Detail": ...}; Detail never holds our secrets
            detail = ""
            try:
                detail = str(resp.json().get("Detail", ""))[:200]
            except (ValueError, AttributeError):
                pass
            raise ValueError(f"Jinius {template}: HTTP {resp.status_code} {detail}".strip())
        try:
            body = resp.json(parse_float=Decimal)
        except ValueError as exc:
            raise ConnectionError(f"Jinius {template}: unreadable response") from exc
        if not isinstance(body, dict):
            raise ConnectionError(f"Jinius {template}: incomplete response")
        return body


class EmptyInDemo(LookupError):
    """Demo mode only: the live environment answered but has no payable invoices (the Jinius
    Integration Environment starts empty and only a supplier can issue invoices). The chain moves
    on to the stub; the feed shows both the real LIVE call and the MOCK answer."""


class JiniusLiveSource:
    """Jinius Integrations API (origin LIVE). Without JINIUS_CLIENT_ID / _SECRET in .env it raises
    NotConfigured before any call, so the chain moves on to the stub and the feed shows nothing.
    In prod an empty answer is an empty day; in demo it falls through to the stub (EmptyInDemo)."""
    name, origin = "jinius_live", "LIVE"
    logs_own_calls = True            # JiniusClient writes each HTTP call to the feed itself

    def __init__(self, ctx: Context, settings: Settings, http: httpx.Client | None = None,
                 clock: Clock | None = None, apilog: ApiLog | None = None) -> None:
        self.ctx, self.settings = ctx, settings
        self.http, self.clock, self.apilog = http, clock, apilog
        self.client: JiniusClient | None = None

    def fetch(self, pay_day: date) -> list[dict]:
        self.client = self.client or JiniusClient(self.settings, self.http, self.clock, self.apilog)
        docs, page = [], 1
        while page <= MAX_PAGES:
            body = self.client.get(INVOICES_PATH, {"status": PAYABLE, "page": page,
                                                   "pageSize": self.settings.jinius_page_size})
            docs += body.get("documents") or []
            pages = int((body.get("pageResponse") or {}).get("totalPages") or 1)
            if page >= pages:
                break
            page += 1
        invoices = to_guard(docs, self.ctx, self.origin)
        if not invoices and self.settings.mode == "demo":
            raise EmptyInDemo(f"the Jinius environment has no payable invoices ({len(docs)} documents)")
        return invoices


# ---------------------------------------------------------------- CLI

def validate_cli(kind: str = "json") -> int:
    """Ask Jinius to validate today's remittance file (POST /v3/remittances/filevalidation).
    Initiates no payment. Usage: python -m guard.sources.jinius validate [json|xml]"""
    from datetime import datetime, timezone

    from .. import remittance_file as rf
    from ..remittance import LiveRemittance
    from ..settings import ROOT, load_settings
    from . import load_day

    settings = load_settings()
    ctx, invoices = load_day(ROOT, settings=settings)
    payable = [i for i in invoices if i["channel"] == "jinius" and i.get("iban") and i.get("origin") == "LIVE"]
    if not settings.jinius_debtor_account.isascii() or not settings.jinius_debtor_account.isdigit():
        print("Set JINIUS_DEBTOR_ACCOUNT before remote validation")
        return 1
    if not payable:
        print("no Jinius invoices with a verified IBAN today")
        return 1
    f = rf.build(payable, ctx, "GUARD-VALIDATE", datetime.now(timezone.utc), kind)
    try:
        answer = LiveRemittance(JiniusClient(settings)).validate(f)
    except (ValueError, PermissionError, ConnectionError, NotConfigured) as exc:
        print(f"Jinius refused the request: {exc}")
        return 1
    print(json.dumps(answer, indent=2, ensure_ascii=False))
    return 0 if not answer.get("validationErrors") else 1


if __name__ == "__main__":
    import sys
    if sys.argv[1:2] != ["validate"]:
        print("usage: python -m guard.sources.jinius validate [json|xml]", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(validate_cli(sys.argv[2] if len(sys.argv) > 2 else "json"))
