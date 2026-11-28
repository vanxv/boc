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


def raw(no="NCR-715", supplier="S-NCR", iban="CY93002001000000357000410005", i="JIN-X"):
    return {"id": i, "invoiceNumber": no, "issueDate": "2026-11-24", "buyer": {"id": "C-001"},
            "supplier": {"id": supplier, "name": "Some Ltd", "iban": iban},
            "totalAmount": {"value": "100.00", "currency": "EUR"}}


def stub(tmp_path, ctx, *items):
    f = tmp_path / "jinius.json"
    f.write_text(json.dumps({"items": list(items)}))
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


def test_iban_on_the_invoice_is_kept_even_if_reference_differs(day, tmp_path):
    ctx, _ = day
    other = "CY97005001000000088000410002"
    inv = stub(tmp_path, ctx, raw(iban=other)).fetch(DAY)[0]
    assert inv["iban"] == other and "anomalies" not in inv


def test_missing_iban_taken_from_reference_with_anomaly(day, tmp_path):
    ctx, _ = day
    inv = stub(tmp_path, ctx, raw(iban=None)).fetch(DAY)[0]
    assert inv["iban"] == ctx.suppliers["S-NCR"]["confirmed_ibans"][0]
    assert inv["anomalies"] == [{"code": "iban_from_reference", "text": "IBAN taken from verified supplier record"}]
    ctx2 = copy.copy(ctx)
    ctx2.today = [inv]
    d = assess(inv, ctx2)
    assert d.level == "green"       # the reference IBAN is a verified one, the checks decide as usual


def test_no_iban_and_no_reference_is_yellow_without_exceptions(day, tmp_path):
    ctx, _ = day
    inv = stub(tmp_path, ctx, raw(iban=None, supplier="S-PAF", no="PP-1")).fetch(DAY)[0]
    assert inv["iban"] is None
    ctx2 = copy.copy(ctx)
    ctx2.today = [inv]
    d = assess(inv, ctx2)
    assert d.level == "yellow" and "no_iban" in d.floors


def test_mapper_output_shape():
    inv = map_jinius_invoice(raw(i="JIN-9"))
    assert inv == {"id": "JIN-9", "client_id": "C-001", "supplier_id": "S-NCR", "supplier_name": "Some Ltd",
                   "invoice_no": "NCR-715", "date": "2026-11-24", "amount": 100.0, "currency": "EUR",
                   "iban": "CY93002001000000357000410005", "pdf": None, "email_id": None,
                   "channel": "jinius", "in_jinius": True}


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
