"""Demo self-check: one round trip through every external integration, with invented answers.

Nothing leaves the machine. The real Jinius and Bank of Cyprus client code runs over an
httpx.MockTransport that answers the way the APIs do (formats from the Jinius API Technical Guide
and the BoC sandbox), with made-up values. So the check covers our OAuth handling, paging,
document mapping, supplier matching, remittance file building, Jinius status handling and the BoC
statement parsing and fallback, without spending the PSD2 quota or touching Jinius.

The demo state is never changed: the clients work on a fresh synthetic payment day, in a temporary
state directory, without the response recorder. Their calls are copied to the feed with origin
MOCK, never LIVE.
"""
from __future__ import annotations

import json
from email import policy
from email.parser import BytesParser
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Callable

import httpx

from . import payment
from . import remittance as rm
from . import remittance_file as rf
from .apilog import ApiLog
from .clock import FakeClock
from .data import load
from .settings import Settings
from .risk import assess
from .sources.boc_ais import BocSandboxAIS
from .sources.jinius import JiniusLiveSource

SIM_BASE = "https://simulated.invalid"          # never resolved: the mock transport answers first
SIM_ACCOUNT = "SIM-ACC-1"
SIM_PROCESSING_ID = "00000000-5151-4000-8000-000000000001"
SIM_BATCH_NO = "SIM-BATCH-1"


class FakeApis:
    """Answers like Jinius and the BoC sandbox, with invented values."""

    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.refs: list[str] = []         # payment references of the submitted file
        self.status_calls = 0
        self.refuse_submit = False
        self.boc_quota = False

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        # ---- Jinius
        if path == "/oauth/token":
            return httpx.Response(200, json={"access_token": "sim-jinius-token", "expires_in": 3600})
        if path == "/v3/invoices/payable":
            page = int(req.url.params.get("page", "1"))
            docs = [self._doc("SIM-NCR-1", "Approved", 600.0, paid=100.0)] if page == 1 else \
                   [self._doc("SIM-NCR-2", "WaitingApproval", 250.0)]
            return httpx.Response(200, json={"documents": docs, "pageResponse": {
                "currentPage": page, "totalPages": 2, "totalItems": 2}})
        if path in ("/v3/remittances/filevalidation", "/v3/remittances") and req.method == "POST":
            envelope = b"Content-Type: " + req.headers["content-type"].encode() + b"\r\n\r\n" + req.content
            parts = BytesParser(policy=policy.default).parsebytes(envelope).iter_parts()
            upload = next(part for part in parts if part.get_param("name", header="content-disposition") == "file")
            doc = json.loads(upload.get_payload(decode=True), parse_float=Decimal)
            payments = doc["payments"]
            if not (len(payments) == doc['groupHeader']['numberOfPayments'] == 1):
                raise AssertionError('invalid payment count')
            details = payments[0]["paymentDetails"]
            if not (details['amount'] == doc['groupHeader']['totalAmount'] == 500):
                raise AssertionError('invalid instruction amount')
            if not (details['creditorDetails']['iban'] == self.ctx.suppliers['S-NCR']['confirmed_ibans'][0]):
                raise AssertionError('wrong payee')
            if not (payments[0]['invoices'][0]['supplierInvoiceNumber'] == 'SIM-NCR-1'):
                raise AssertionError('wrong invoice')
            self.refs = [details["paymentReference"]]
        if path == "/v3/remittances/filevalidation":
            return httpx.Response(200, json={"remittanceValidationStatus": "ValidationSuccessful",
                                             "validationErrors": None})
        if path == "/v3/remittances" and req.method == "POST":
            if self.refuse_submit:
                return httpx.Response(400, json={"StatusCode": "FailedPrecondition", "Detail":
                                      "OneBank payments deactivated (simulated)"})
            return httpx.Response(202, json={"processingStatusId": SIM_PROCESSING_ID})
        if path == f"/v3/remittances/{SIM_PROCESSING_ID}":
            self.status_calls += 1
            remittance = "Processing" if self.status_calls == 1 else "Submitted"
            return httpx.Response(200, json={"batchNo": SIM_BATCH_NO, "remittanceStatus": remittance,
                                             "remittancePaymentsProgress": {"allRemittancePaymentsStatus": "Pending"},
                                             "validationErrors": []})
        if path == "/v3/remittances/sent/payments":
            status = "PendingApproval" if self.status_calls < 3 else "Paid"
            return httpx.Response(200, json={"pageResponse": {"currentPage": 1, "totalPages": 1},
                                             "payments": [{"paymentReferenceId": r, "status": status}
                                                          for r in self.refs]})
        # ---- Bank of Cyprus
        if path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "sim-boc-token", "expires_in": 3600})
        if self.boc_quota and path.startswith("/psd2/"):
            return httpx.Response(400, json={"error": {"additionalDetails": [{"errorCode": "037", "description":
                                  "The subscriptionId has reached the max number of requests on API GET"}]}})
        if path == "/psd2/v1/accounts":
            return httpx.Response(200, json=[{"accountId": SIM_ACCOUNT, "currency": "EUR",
                                              "accountName": "ANDREAS FOOD DISTRIBUTION (SIMULATED)"}])
        if path == f"/psd2/v1/accounts/{SIM_ACCOUNT}/balance":
            return httpx.Response(200, json=[{"accountId": SIM_ACCOUNT, "balances": [
                {"balanceType": "AVAILABLE", "amount": 12345.67, "currency": "EUR"}]}])
        if path == f"/psd2/v1/accounts/{SIM_ACCOUNT}/statement":
            return httpx.Response(200, json={"account": {"accountId": SIM_ACCOUNT}, "transaction": [
                {"id": "sim-1", "dcInd": "DEBIT", "transactionAmount": {"amount": 1180.0, "currency": "EUR"},
                 "description": "INV-K-0440 Kyriakou", "postingDate": "13/11/2026", "valueDate": "13/11/2026"},
                {"id": "sim-2", "dcInd": "DEBIT", "transactionAmount": {"amount": 410.0, "currency": "EUR"},
                 "description": "LBS/2026/323", "postingDate": "20/11/2026", "valueDate": "20/11/2026"},
                {"id": "sim-3", "dcInd": "CREDIT", "transactionAmount": {"amount": 2500.0, "currency": "EUR"},
                 "description": "Customer payment", "postingDate": "24/11/2026", "valueDate": "24/11/2026"}]})
        return httpx.Response(404, json={"StatusCode": "NotFound", "Detail": f"no simulated answer for {path}"})

    def _doc(self, number: str, status: str, total: float, paid: float = 0.0) -> dict:
        sup = self.ctx.suppliers["S-NCR"]
        return {"kind": "Invoice", "id": f"sim-{number}", "documentNumber": number, "currency": "EUR",
                "status": status, "issueDate": "2026-11-26T09:00:00Z", "dueDate": "2026-12-26T09:00:00Z",
                "issuerVatNumber": sup.get("vat_number"), "issuerTaxIdNumber": sup.get("tin"),
                "issuerCompanyRegistrationNumber": sup.get("company_reg_no"),
                "issuerLegalEntityDetails": {"registeredBusinessName": sup["name"]},
                "totalAmount": total,
                "payments": [{"kind": "OneBank", "id": "sim-pay", "amount": paid}] if paid else []}


def run(feed: ApiLog) -> dict:
    """Run every check. Returns {"ok", "checks": [{"name", "ok", "detail"}], "calls"}."""
    ctx, _ = load()
    clock = FakeClock()
    log = ApiLog(clock)
    checks: list[dict] = []

    def check(name: str, fn: Callable[[], str]) -> None:
        try:
            checks.append({"name": name, "ok": True, "detail": fn()})
        except Exception as exc:          # a failed check is reported, never raised
            checks.append({"name": name, "ok": False, "detail": f"{type(exc).__name__}: {exc}"[:300]})

    ctx.today = []
    fake = FakeApis(ctx)
    http = httpx.Client(transport=httpx.MockTransport(fake))
    with tempfile.TemporaryDirectory() as tmp:
        settings = Settings(state_dir=Path(tmp), replay_dir=Path(tmp) / "replay", mode="demo",
                           jinius_client_id="sim-client", jinius_client_secret="sim-secret",
                           jinius_api_base=SIM_BASE, jinius_page_size=1,
                           boc_client_id="sim-client", boc_client_secret="sim-secret",
                           boc_api_base=SIM_BASE + "/psd2", boc_token_url=SIM_BASE + "/oauth2/token")
        source = JiniusLiveSource(ctx, settings, http, clock, log)
        boc = BocSandboxAIS(http, settings, clock, log, None)
        boc.save_session({"subscription_id": "SIM-SUB-1"})

        def jinius_invoices() -> str:
            got = source.fetch(ctx.pay_day)
            if not (len(got) == 1):
                raise AssertionError(f'expected 1 approved invoice of 2 documents, got {len(got)}')
            ctx.today = got
            inv = got[0]
            if not (inv['supplier_id'] == 'S-NCR'):
                raise AssertionError(f"supplier matched as {inv['supplier_id']}")
            if not (inv['amount'] == 500.0):
                raise AssertionError(f"amount due {inv['amount']}, expected 600 - 100 paid = 500")
            if not (inv['iban'] and inv['iban_source'] == 'supplier_record'):
                raise AssertionError('IBAN not taken from the supplier record')
            level = assess(inv, ctx).level
            return (f"token, 2 pages, 1 approved invoice {inv['invoice_no']} of €600 less €100 paid = €500; "
                    f"supplier {inv['supplier_name']} matched by tax ids; IBAN from the verified record; risk {level}")

        check("Jinius: OAuth and payable invoices", jinius_invoices)

        def remittance_round_trip() -> str:
            payable = [i for i in ctx.today if i.get("channel") == "jinius" and i.get("iban")
                       and assess(i, ctx).level == "green"]
            if not payable:
                raise AssertionError('no green Jinius invoice to put into a file')
            file = rf.build(payable, ctx, "SIM-ADVICE-1", clock.now(), settings.remittance_format)
            total = sum((Decimal(str(i["amount"])) for i in payable), Decimal("0"))
            if not (file.total == total):
                raise AssertionError(f'file total {file.total} != invoices {total}')
            if not file.refs:
                raise AssertionError('missing payment references')
            live = rm.LiveRemittance(source.client)
            answer = live.validate(file)
            if not (answer.get('remittanceValidationStatus') == 'ValidationSuccessful'):
                raise AssertionError(answer)
            if not (live.submit(file) == SIM_PROCESSING_ID):
                raise AssertionError('unexpected simulated response')
            stages = [payment.jinius_stage(live.status(SIM_PROCESSING_ID)) for _ in range(3)]
            if not (stages == ['Processing', 'PendingApproval', 'Paid']):
                raise AssertionError(stages)
            return (f"{settings.remittance_format.upper()} file, {len(payable)} invoices, €{total:,.2f}; "
                    f"validation successful; statuses {' → '.join(stages)}")

        check("Jinius Remittance: file, validation, submit, statuses", remittance_round_trip)

        def remittance_refusal() -> str:
            fake.refuse_submit = True
            file = rf.build([i for i in ctx.today if i.get("channel") == "jinius" and i.get("iban")][:1],
                            ctx, "SIM-ADVICE-2", clock.now(), settings.remittance_format)
            try:
                rm.LiveRemittance(source.client).submit(file)
            except rm.RemittanceRejected as exc:
                return f"HTTP 400 is a refusal, nothing initiated: {str(exc)[:80]}"
            raise AssertionError("a 400 on submit was not treated as a refusal")

        check("Jinius Remittance: refusal handling", remittance_refusal)

        def boc_statement() -> str:
            st = boc.statement()
            if not (st.origin == 'LIVE'):
                raise AssertionError(f'origin {st.origin} ({st.fallback_reason})')
            if not (len(st.rows) == 3 and st.rows[0]['amount'] == Decimal('1180.0')):
                raise AssertionError(st.rows[:1])
            bal = boc.balance()
            if not (bal.origin == 'LIVE' and bal.data[0]['balances'][0]['amount'] == 12345.67):
                raise AssertionError('invalid balance')
            if not ([row['direction'] for row in st.rows] == ['DEBIT', 'DEBIT', 'CREDIT']):
                raise AssertionError('wrong debit/credit mapping')
            return f"token, account {SIM_ACCOUNT}, statement with 3 transactions parsed, balance read"

        check("Bank of Cyprus: accounts, statement, balance", boc_statement)

        def boc_quota_fallback() -> str:
            fake.boc_quota = True
            st = boc.statement(force=True)
            if not (st.origin in ('REPLAY', 'FIXTURE') and 'rate limited' in (st.fallback_reason or '')):
                raise AssertionError((st.origin, st.fallback_reason))
            return f"daily quota refusal (errorCode 037) answered from {st.origin}, no error shown"

        check("Bank of Cyprus: quota refusal fallback", boc_quota_fallback)
    http.close()

    calls = list(reversed(log.recent(200)))
    for e in calls:                       # simulated calls are never shown as LIVE
        feed.log_call(e["service"], e["method"], e["path"], e["status"], e["ms"], "MOCK")
    return {"ok": all(c["ok"] for c in checks), "checks": checks, "calls": len(calls)}
