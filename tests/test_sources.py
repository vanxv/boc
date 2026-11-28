"""Invoice sources: chain order, origins, IBAN rules, call feed."""
import copy
import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from guard.apilog import ApiLog
from guard.clock import FakeClock
from guard.risk import assess
from guard.server import create_app
from guard.settings import ROOT, Settings
from guard.sources import SourcesUnavailable, chain, load_day
from guard.sources.jinius import JiniusLiveSource, JiniusStubSource, map_jinius_invoice

DAY = date(2026, 11, 27)


class Failing:
    name, origin = "broken", "LIVE"

    def fetch(self, pay_day):
        raise ConnectionError("connection refused")


CLIENT = {"id": "C-001", "vat": "10000001L", "tax_id": "10000001L", "company_reg": "HE100001"}


def raw(no="NCR-715", vat="10000105L", i="JIN-X", total=100.0, status="Approved", docs=(), payments=(),
        recipient="10000001L"):
    """A Jinius Invoice Document as in the Technical Guide. 10000105L is S-NCR's VAT in the fixtures."""
    return {"kind": "Invoice", "id": i, "documentNumber": no, "status": status,
            "issueDate": "2026-11-24T09:00:00Z", "dueDate": "2026-12-24T09:00:00Z", "currency": "EUR",
            "issuerVatNumber": vat, "issuerTaxIdNumber": vat, "recipientVatNumber": recipient,
            "recipientTaxIdNumber": recipient, "totalAmount": total, "documents": list(docs),
            "payments": list(payments)}


def credit_note(no="CN-1", amount=20.0, status="Approved", cid="cn-1"):
    return {"kind": "CreditNote", "id": cid, "documentNumber": no, "status": status, "totalAmount": amount}


def stub(tmp_path, ctx, *items, notes=()):
    f = tmp_path / "jinius.json"
    f.write_text(json.dumps({"invoices": {"items": list(items)}, "creditNotes": {"items": list(notes)}}))
    return JiniusStubSource(ROOT, ctx.suppliers, path=f)


def test_live_fails_stub_answers_with_mock_origin(day):
    ctx, _ = day
    log = ApiLog(FakeClock())
    invoices, used = chain([JiniusLiveSource(), JiniusStubSource(ROOT, ctx.suppliers)], DAY, log)
    assert used.name == "jinius_stub" and invoices
    assert {i["origin"] for i in invoices} == {"MOCK"} and {i["channel"] for i in invoices} == {"jinius"}
    events = list(reversed(log.recent()))
    # the live source is not implemented, so it made no call and must not appear as LIVE
    assert [(e["origin"], e["status"]) for e in events] == [("MOCK", 200)]
    assert all(e["service"] == "Jinius" for e in events)


def test_all_sources_failing_gives_clear_error(day):
    with pytest.raises(SourcesUnavailable) as e:
        chain([JiniusLiveSource(), Failing()], DAY)
    msg = str(e.value)
    assert "jinius_live: no Jinius API access yet" in msg and "broken: connection refused" in msg


def test_first_working_source_wins_and_later_ones_are_not_called(day):
    ctx, _ = day

    class Boom:
        name, origin = "never", "LIVE"
        def fetch(self, d): raise AssertionError("must not be called")

    _, used = chain([JiniusStubSource(ROOT, ctx.suppliers), Boom()], DAY)
    assert used.name == "jinius_stub"


def test_supplier_is_found_by_tax_number_and_paid_on_its_reference_iban(day, tmp_path):
    ctx, _ = day
    inv = stub(tmp_path, ctx, raw()).fetch(DAY)[0]
    assert inv["supplier_id"] == "S-NCR" and inv["supplier_name"] == "Nicosia Coffee Roasters Ltd"
    # a Jinius document carries no IBAN: the payer pays the verified reference IBAN
    assert inv["iban"] == ctx.suppliers["S-NCR"]["confirmed_ibans"][0] and inv["iban_source"] == "reference"
    ctx2 = copy.copy(ctx)
    ctx2.today = [inv]
    assert assess(inv, ctx2).level == "green"


def test_unknown_supplier_has_no_iban_and_is_yellow(day, tmp_path):
    ctx, _ = day
    inv = stub(tmp_path, ctx, raw(vat="99999999X", no="X-1")).fetch(DAY)[0]
    assert inv["supplier_id"] == "VAT:99999999X" and inv["iban"] is None
    ctx2 = copy.copy(ctx)
    ctx2.today = [inv]
    d = assess(inv, ctx2)
    assert d.level == "yellow" and "no_iban" in d.floors


def test_supplier_without_verified_iban_is_yellow(day, tmp_path):
    ctx, _ = day
    paf_vat = ctx.suppliers["S-PAF"]["vat"]
    inv = stub(tmp_path, ctx, raw(vat=paf_vat, no="PP-1")).fetch(DAY)[0]
    assert inv["supplier_id"] == "S-PAF" and inv["iban"] is None
    ctx2 = copy.copy(ctx)
    ctx2.today = [inv]
    assert assess(inv, ctx2).level == "yellow"


def test_approved_credit_note_and_payments_reduce_the_amount_due(day):
    ctx, _ = day
    doc = raw(total=548.0, docs=[{"kind": "CreditNote", "id": "cn-1", "documentNumber": "CN-1"}],
              payments=[{"kind": "Manual", "amount": 100.0, "status": "Successful"},
                        {"kind": "OneBankB2B", "amount": 999.0, "status": "Failed"}])
    inv = map_jinius_invoice(doc, {"cn-1": credit_note(amount=48.0)}, ctx.suppliers, CLIENT)
    assert inv["invoice_total"] == 548.0 and inv["paid_before"] == 100.0
    assert inv["credit_notes"] == [{"no": "CN-1", "amount": 48.0}] and inv["amount"] == 400.0


@pytest.mark.parametrize("status", ["Created", "Voided", "Settled", "Reserved"])
def test_only_an_approved_credit_note_counts(day, status):
    ctx, _ = day
    doc = raw(total=548.0, docs=[{"kind": "CreditNote", "id": "cn-1", "documentNumber": "CN-1"}])
    inv = map_jinius_invoice(doc, {"cn-1": credit_note(amount=48.0, status=status)}, ctx.suppliers, CLIENT)
    assert inv["amount"] == 548.0 and inv["credit_notes"] == []


@pytest.mark.parametrize("doc", [
    raw(status="Paid"), raw(status="Rejected"), raw(status="Voided"),       # closed invoices
    raw(recipient="77777777Z"),                                              # addressed to someone else
    {**raw(), "kind": "CreditNote"},                                         # not an invoice
    raw(total=48.0, docs=[{"kind": "CreditNote", "id": "cn-1"}]),           # fully covered by a credit note
])
def test_documents_with_nothing_to_pay_do_not_enter_the_day(day, doc):
    ctx, _ = day
    assert map_jinius_invoice(doc, {"cn-1": credit_note(amount=48.0)}, ctx.suppliers, CLIENT) is None


def test_mapper_output_shape(day):
    ctx, _ = day
    inv = map_jinius_invoice(raw(i="JIN-9"), {}, ctx.suppliers, CLIENT)
    assert inv == {"id": "JIN-9", "client_id": "C-001", "supplier_id": "S-NCR",
                   "supplier_name": "Nicosia Coffee Roasters Ltd", "invoice_no": "NCR-715", "date": "2026-11-24",
                   "due_date": "2026-12-24", "amount": 100.0, "invoice_total": 100.0, "paid_before": 0.0,
                   "credit_notes": [], "currency": "EUR", "iban": None, "pdf": None, "email_id": None,
                   "channel": "jinius", "in_jinius": True}


def test_demo_day_has_the_coffee_credit_note(day):
    _, invoices = load_day(ROOT)
    ncr = next(i for i in invoices if i["invoice_no"] == "NCR-715")
    assert ncr["invoice_total"] == 548.0 and ncr["amount"] == 500.0
    assert ncr["credit_notes"] == [{"no": "CN-NCR-041", "amount": 48.0}]


def test_day_is_unchanged_by_the_move(day):
    ctx, invoices = load_day(ROOT)
    assert [i["id"] for i in invoices] == ["PDF-1", "PDF-2", "PDF-3", "PDF-4", "PDF-5", "JIN-6", "JIN-7",
                                          "PDF-8", "PDF-9", "PDF-10", "JIN-11", "JIN-12"]
    assert ctx.today is invoices
    pdf_file = json.loads((ROOT / "data/fixtures/invoices_today.json").read_text())
    assert all(i["channel"] == "email_pdf" for i in pdf_file["invoices"])


def test_feed_shows_jinius_attempts_with_origin(day, tmp_path):
    c = TestClient(create_app(Settings(state_dir=tmp_path), FakeClock()))
    events = list(reversed(c.get("/api/log").json()))
    assert [(e["service"], e["origin"], e["status"]) for e in events] == [("Jinius", "MOCK", 200)]
    assert not any(e["origin"] == "LIVE" and e["service"] == "Jinius" for e in events)


def test_real_live_failure_is_still_shown_in_feed(day):
    """A live source that really tried and failed (network, 5xx) stays visible as LIVE 503."""
    ctx, _ = day

    class BrokenLive:
        name, origin = "broken_live", "LIVE"

        def fetch(self, pay_day):
            raise ConnectionError("connection refused")

    log = ApiLog(FakeClock())
    _, used = chain([BrokenLive(), JiniusStubSource(ROOT, ctx.suppliers)], DAY, log)
    assert used.name == "jinius_stub"
    assert [(e["origin"], e["status"]) for e in reversed(log.recent())] == [("LIVE", 503), ("MOCK", 200)]
