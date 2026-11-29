"""Invoice sources: chain order, origins, the Jinius document format, IBAN rules, call feed."""
import copy
import json
from datetime import date
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from guard.apilog import ApiLog
from guard.clock import FakeClock
from guard.risk import assess
from guard.server import create_app
from guard.settings import ROOT, Settings
from guard.signals import duplicate
from guard.config import make_config
from guard.sources import SourcesUnavailable, chain, load_day
from guard.sources.jinius import (JiniusLiveSource, JiniusStubSource, amount_due, map_jinius_invoice,
                                  match_supplier)

DAY = date(2026, 11, 27)
BASE = "https://jinius.test"


class Failing:
    name, origin = "broken", "LIVE"

    def fetch(self, pay_day):
        raise ConnectionError("connection refused")


@pytest.fixture
def ctx(day):
    """A fresh context per test: sources may add provisional suppliers to it."""
    ctx, _ = load_day(ROOT)
    return ctx


def doc(supplier="S-NCR", no="NCR-799", status="Approved", total=100.0, issued="2026-11-24T09:00:00Z",
        i="doc-1", payments=(), ctx=None, **tax):
    sup = ctx.suppliers[supplier] if ctx and supplier in ctx.suppliers else {}
    ids = {"issuerVatNumber": sup.get("vat_number"), "issuerTaxIdNumber": sup.get("tin"),
           "issuerCompanyRegistrationNumber": sup.get("company_reg_no"), **tax}
    return {"kind": "Invoice", "id": i, "documentNumber": no, "currency": "EUR", "status": status,
            "issueDate": issued, "dueDate": "2026-12-24T09:00:00Z", **ids,
            "issuerLegalEntityDetails": {"registeredBusinessName": sup.get("name", "Some Ltd")},
            "totalAmount": total, "payments": list(payments)}


def stub(tmp_path, ctx, *docs):
    f = tmp_path / "jinius.json"
    f.write_text(json.dumps({"documents": list(docs), "pageResponse": {"currentPage": 1, "totalPages": 1}}))
    return JiniusStubSource(ctx, path=f)


# ---------------------------------------------------------------- chain

def test_live_without_credentials_makes_no_call_and_stub_answers_with_mock_origin(ctx):
    log = ApiLog(FakeClock())
    invoices, used = chain([JiniusLiveSource(ctx, Settings()), JiniusStubSource(ctx)], DAY, log)
    assert used.name == "jinius_stub" and invoices
    assert {i["origin"] for i in invoices} == {"MOCK"} and {i["channel"] for i in invoices} == {"jinius"}
    events = list(reversed(log.recent()))
    # no credentials: the live source made no call and must not appear as LIVE
    assert [(e["service"], e["path"], e["origin"], e["status"]) for e in events] == [
        ("Jinius", "/v3/invoices/payable", "MOCK", 200)]


def test_all_sources_failing_gives_clear_error(ctx):
    with pytest.raises(SourcesUnavailable) as e:
        chain([JiniusLiveSource(ctx, Settings()), Failing()], DAY)
    msg = str(e.value)
    assert "jinius_live: JINIUS_CLIENT_ID / JINIUS_CLIENT_SECRET are not set" in msg
    assert "broken: connection refused" in msg


def test_first_working_source_wins_and_later_ones_are_not_called(ctx):
    class Boom:
        name, origin = "never", "LIVE"
        def fetch(self, d): raise AssertionError("must not be called")

    _, used = chain([JiniusStubSource(ctx), Boom()], DAY)
    assert used.name == "jinius_stub"


def test_real_live_failure_is_still_shown_in_feed(ctx):
    """A live source that really tried and failed (network, 5xx) stays visible as LIVE 503."""
    class BrokenLive:
        name, origin = "broken_live", "LIVE"

        def fetch(self, pay_day):
            raise ConnectionError("connection refused")

    log = ApiLog(FakeClock())
    _, used = chain([BrokenLive(), JiniusStubSource(ctx)], DAY, log)
    assert used.name == "jinius_stub"
    assert [(e["origin"], e["status"]) for e in reversed(log.recent())] == [("LIVE", 503), ("MOCK", 200)]


# ---------------------------------------------------------------- format

def test_only_approved_invoices_enter_the_day(ctx, tmp_path):
    docs = [doc(ctx=ctx, status=s, no=f"N-{n}", i=f"d{n}") for n, s in
            enumerate(["Approved", "WaitingApproval", "Paid", "Rejected", "Voided", "InReview"])]
    assert [i["invoice_no"] for i in stub(tmp_path, ctx, *docs).fetch(DAY)] == ["N-0"]


def test_fixture_documents_not_payable_today_are_skipped(ctx):
    raw = json.loads((ROOT / "data/fixtures/jinius_invoices.json").read_text())["documents"]
    assert {d["status"] for d in raw} >= {"Approved", "WaitingApproval", "Paid"}
    got = {i["invoice_no"] for i in JiniusStubSource(ctx).fetch(DAY)}
    assert got == {d["documentNumber"] for d in raw if d["status"] == "Approved"}


def test_partly_paid_invoice_enters_with_the_amount_still_due(ctx, tmp_path):
    part = doc(ctx=ctx, total=500.0, payments=[{"kind": "OneBank", "id": "p1", "amount": 200.0}])
    assert str(amount_due(part)) == "300.00"
    assert stub(tmp_path, ctx, part).fetch(DAY)[0]["amount"] == 300.0
    paid = doc(ctx=ctx, total=500.0, payments=[{"amount": 500.0}])
    assert stub(tmp_path, ctx, paid).fetch(DAY) == []


def test_mapper_output_shape(ctx):
    inv = map_jinius_invoice(doc(ctx=ctx, i="abc-1"), "C-001")
    assert inv == {"id": "JIN-abc-1", "jinius_id": "abc-1", "client_id": "C-001", "supplier_id": None,
                   "supplier_name": "Nicosia Coffee Roasters Ltd",
                   "supplier_tax_ids": {"vat_number": ctx.suppliers["S-NCR"]["vat_number"],
                                        "tin": ctx.suppliers["S-NCR"]["tin"],
                                        "company_reg_no": ctx.suppliers["S-NCR"]["company_reg_no"]},
                   "invoice_no": "NCR-799", "date": "2026-11-24", "due_date": "2026-12-24", "amount": 100.0,
                   "currency": "EUR", "iban": None, "iban_source": None, "jinius_status": "Approved",
                   "pdf": None, "email_id": None, "channel": "jinius", "in_jinius": True}


# ---------------------------------------------------------------- supplier matching

def test_supplier_matched_by_two_of_three_tax_ids(ctx):
    s = ctx.suppliers["S-NCR"]
    assert match_supplier({"vat_number": s["vat_number"], "company_reg_no": s["company_reg_no"]}, ctx.suppliers) == "S-NCR"
    assert match_supplier({"tin": s["tin"].lower(), "company_reg_no": f' {s["company_reg_no"]} '}, ctx.suppliers) == "S-NCR"


def test_one_tax_id_or_a_conflicting_one_is_not_a_match(ctx):
    s = ctx.suppliers["S-NCR"]
    assert match_supplier({"company_reg_no": s["company_reg_no"]}, ctx.suppliers) is None
    assert match_supplier({"vat_number": s["vat_number"], "tin": s["tin"], "company_reg_no": "HE999"},
                          ctx.suppliers) is None


def test_unknown_issuer_is_a_new_supplier_without_iban_and_yellow(ctx, tmp_path):
    inv = stub(tmp_path, ctx, doc(supplier="nobody", issuerVatNumber="99999999Z", issuerTaxIdNumber="99999999Z",
                                  issuerCompanyRegistrationNumber="HE1")).fetch(DAY)[0]
    assert inv["supplier_id"] == "JIN-LE-99999999Z" and ctx.suppliers[inv["supplier_id"]]["provisional"]
    assert inv["iban"] is None
    ctx.today = [inv]
    d = assess(inv, ctx)
    assert d.level == "yellow" and "no_iban" in d.floors
    assert d.line.startswith("Jinius invoices carry no IBAN")
    assert "pay in 1bank" in d.action


# ---------------------------------------------------------------- IBAN from the supplier record

def test_iban_comes_from_the_verified_supplier_record(ctx, tmp_path):
    inv = stub(tmp_path, ctx, doc(ctx=ctx)).fetch(DAY)[0]
    assert inv["supplier_id"] == "S-NCR"
    assert inv["iban"] == ctx.suppliers["S-NCR"]["confirmed_ibans"][0] and inv["iban_source"] == "supplier_record"
    ctx.today = [inv]
    assert assess(inv, ctx).level == "green"     # the verified IBAN, the checks decide as usual


def test_an_iban_on_the_document_is_ignored(ctx, tmp_path):
    """Jinius documents have no IBAN field; a stray one must never become the payee."""
    inv = stub(tmp_path, ctx, {**doc(ctx=ctx), "iban": "LT693999000000410099"}).fetch(DAY)[0]
    assert inv["iban"] == ctx.suppliers["S-NCR"]["confirmed_ibans"][0]


def test_several_verified_ibans_use_the_one_paid_last(ctx, tmp_path):
    mes = ctx.suppliers["S-MES"]
    assert len(mes["confirmed_ibans"]) == 2
    last = max(ctx.supplier_history("S-MES"), key=lambda p: p["date"])["iban"]
    assert stub(tmp_path, ctx, doc(ctx=ctx, supplier="S-MES")).fetch(DAY)[0]["iban"] == last


def test_no_verified_iban_is_yellow_and_cannot_be_confirmed(day, tmp_path):
    c = TestClient(create_app(Settings(state_dir=tmp_path), FakeClock()))
    state = c.app.state.guard
    state.ctx.suppliers["S-NCR"]["confirmed_ibans"] = []
    state.ctx.history = [p for p in state.ctx.history if p["supplier_id"] != "S-NCR"]
    inv = next(i for i in state.invoices if i["supplier_id"] == "S-NCR")
    from guard.sources.jinius import resolve
    resolve(inv, state.ctx)
    state.invalidate()
    row = next(i for i in c.get("/api/day").json()["invoices"] if i["id"] == inv["id"])
    assert row["risk_level"] == "yellow" and row["iban_masked"] == "—" and row["iban_source"] is None
    r = c.post(f"/api/invoices/{inv['id']}/confirm")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "no_iban"


# ---------------------------------------------------------------- duplicate key: number + issue year

def test_duplicate_key_is_number_plus_issue_year(ctx):
    a = {"id": "A", "client_id": "C-001", "supplier_id": "S-NCR", "invoice_no": "X-1", "date": "2025-12-30",
         "amount": 10.0, "iban": ctx.suppliers["S-NCR"]["confirmed_ibans"][0]}
    same_year = {**a, "id": "B", "date": "2025-12-31"}
    next_year = {**a, "id": "C", "date": "2026-01-02"}
    ctx.today = [a, same_year, next_year]
    cfg = make_config()
    assert duplicate(same_year, ctx, cfg).fired
    assert not duplicate(next_year, ctx, cfg).fired


def test_paid_history_counts_only_for_the_same_issue_year(ctx):
    paid = max(ctx.supplier_history("S-NCR"), key=lambda p: p["date"])
    inv = {"id": "N", "client_id": "C-001", "supplier_id": "S-NCR", "invoice_no": paid["reference"],
           "amount": paid["amount"], "iban": paid["iban"]}
    cfg = make_config()
    ctx.today = []
    assert duplicate({**inv, "date": paid["date"]}, ctx, cfg).fired
    assert not duplicate({**inv, "date": "2028-03-01"}, ctx, cfg).fired


# ---------------------------------------------------------------- the day

def test_day_order_pdfs_then_jinius_by_issue_date():
    ctx, invoices = load_day(ROOT)
    assert [i["id"] for i in invoices if i["channel"] == "email_pdf"] == [
        "PDF-1", "PDF-2", "PDF-3", "PDF-4", "PDF-5", "PDF-8", "PDF-9", "PDF-10"]
    assert [i["invoice_no"] for i in invoices if i["channel"] == "jinius"] == ["NCR-715", "LCS-314", "LGP-315", "PPG-415"]
    assert all(i["channel"] == "email_pdf" for i in invoices[:8])
    assert ctx.today is invoices


def test_feed_shows_jinius_attempts_with_origin(day, tmp_path):
    c = TestClient(create_app(Settings(state_dir=tmp_path), FakeClock()))
    events = list(reversed(c.get("/api/log").json()))
    assert [(e["service"], e["origin"], e["status"]) for e in events] == [("Jinius", "MOCK", 200)]


# ---------------------------------------------------------------- live source (OAuth client credentials)

class FakeJinius:
    """Integration API double: /oauth/token and two pages of /v3/invoices/payable."""

    def __init__(self, ctx, fail_first_get_with=None, token_status=200, empty=False):
        self.ctx, self.calls, self.tokens, self.empty = ctx, [], 0, empty
        self.fail_first_get_with, self.token_status = fail_first_get_with, token_status

    def __call__(self, req: httpx.Request) -> httpx.Response:
        u = urlparse(str(req.url))
        self.calls.append((req.method, u.path, parse_qs(u.query), req.headers.get("authorization")))
        if u.path == "/oauth/token":
            form = parse_qs(req.content.decode())
            assert form == {"grant_type": ["client_credentials"], "client_id": ["cid"], "client_secret": ["sec"]}
            self.tokens += 1
            return httpx.Response(self.token_status, json={"access_token": f"tok{self.tokens}", "expires_in": 3600})
        if u.path == "/v3/invoices/payable":
            if self.fail_first_get_with:
                status, self.fail_first_get_with = self.fail_first_get_with, None
                return httpx.Response(status, json={"StatusCode": "Unauthenticated", "Detail": "expired"})
            page = int(parse_qs(u.query)["page"][0])
            if self.empty:                    # a fresh Integration Environment: nothing issued yet
                return httpx.Response(200, json={"documents": [], "pageResponse": {
                    "currentPage": 1, "totalPages": 1, "totalItems": 0}})
            docs = [doc(ctx=self.ctx, no=f"NCR-9{page}", i=f"live-{page}")]
            return httpx.Response(200, json={"documents": docs,
                                             "pageResponse": {"currentPage": page, "totalPages": 2, "totalItems": 2}})
        return httpx.Response(404)


def live(ctx, bank, log=None, clock=None, mode="demo"):
    s = Settings(jinius_client_id="cid", jinius_client_secret="sec", jinius_api_base=BASE, jinius_page_size=1,
                 mode=mode)
    return JiniusLiveSource(ctx, s, httpx.Client(transport=httpx.MockTransport(bank)), clock or FakeClock(), log)


def test_live_source_gets_a_token_then_all_approved_pages(ctx):
    bank, log = FakeJinius(ctx), ApiLog(FakeClock())
    invoices, used = chain([live(ctx, bank, log), JiniusStubSource(ctx)], DAY, log)
    assert used.name == "jinius_live"
    assert [(i["invoice_no"], i["origin"], i["supplier_id"]) for i in invoices] == [
        ("NCR-91", "LIVE", "S-NCR"), ("NCR-92", "LIVE", "S-NCR")]
    gets = [c for c in bank.calls if c[1] == "/v3/invoices/payable"]
    assert [c[2]["status"] for c in gets] == [["Approved"], ["Approved"]]
    assert [c[2]["page"] for c in gets] == [["1"], ["2"]] and {c[3] for c in gets} == {"Bearer tok1"}
    assert bank.tokens == 1                                   # the token is reused across pages
    assert [(e["method"], e["path"], e["status"], e["origin"]) for e in reversed(log.recent())] == [
        ("POST", "/oauth/token", 200, "LIVE"), ("GET", "/v3/invoices/payable", 200, "LIVE"),
        ("GET", "/v3/invoices/payable", 200, "LIVE")]


def test_live_source_refreshes_the_token_once_on_401(ctx):
    bank = FakeJinius(ctx, fail_first_get_with=401)
    invoices = live(ctx, bank).fetch(DAY)
    assert len(invoices) == 2 and bank.tokens == 2


def test_live_server_error_falls_back_to_the_stub_and_shows_both_in_feed(ctx):
    bank, log = FakeJinius(ctx, fail_first_get_with=503), ApiLog(FakeClock())
    _, used = chain([live(ctx, bank, log), JiniusStubSource(ctx)], DAY, log)
    assert used.name == "jinius_stub"
    assert [(e["path"], e["status"], e["origin"]) for e in reversed(log.recent())] == [
        ("/oauth/token", 200, "LIVE"), ("/v3/invoices/payable", 503, "LIVE"), ("/v3/invoices/payable", 200, "MOCK")]


def test_rejected_credentials_fall_back_to_the_stub_with_a_clear_reason(ctx):
    with pytest.raises(SourcesUnavailable, match="rejected the client credentials"):
        chain([live(ctx, FakeJinius(ctx, token_status=401))], DAY)


def test_credentials_never_reach_the_feed_or_repr(ctx):
    log = ApiLog(FakeClock())
    live(ctx, FakeJinius(ctx), log).fetch(DAY)
    s = Settings(jinius_client_id="cid", jinius_client_secret="sec")
    assert "sec" not in repr(s) and "cid" not in repr(s)
    assert "sec" not in json.dumps(log.recent()) and "tok1" not in json.dumps(log.recent())


def test_empty_live_environment_falls_back_to_the_stub_in_demo_only(ctx):
    log = ApiLog(FakeClock())
    invoices, used = chain([live(ctx, FakeJinius(ctx, empty=True), log), JiniusStubSource(ctx)], DAY, log)
    assert used.name == "jinius_stub" and {i["origin"] for i in invoices} == {"MOCK"}
    # the real call stays visible as LIVE, the stub answer as MOCK
    assert [(e["path"], e["status"], e["origin"]) for e in reversed(log.recent())] == [
        ("/oauth/token", 200, "LIVE"), ("/v3/invoices/payable", 200, "LIVE"), ("/v3/invoices/payable", 200, "MOCK")]
    prod, used = chain([live(ctx, FakeJinius(ctx, empty=True), mode="prod"), JiniusStubSource(ctx)], DAY)
    assert used.name == "jinius_live" and prod == []      # in prod an empty day is never filled with stub data


def test_mapping_preserves_cents_and_does_not_guess_currency(ctx):
    from decimal import Decimal
    from guard.payment import invalid_amount_or_currency
    raw = doc(ctx=ctx, total="90071992547409.93")
    del raw["currency"]
    invoice = map_jinius_invoice(raw, ctx.client_id)
    assert invoice["amount"] == Decimal("90071992547409.93")
    assert invalid_amount_or_currency(invoice) == "unsupported_currency"
