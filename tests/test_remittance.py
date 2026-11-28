"""Payment channel: XML hand-over, mock execution, timeout simulation, call feed."""
import uuid
from decimal import Decimal
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from guard.clock import FakeClock
from guard.remittance import LiveRemittance
from guard.server import create_app
from guard.settings import Settings

NS = {"p": "urn:iso:std:iso:20022:tech:xsd:pain.001.001.03"}


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def client(day, clock, tmp_path):
    return TestClient(create_app(Settings(state_dir=tmp_path), clock))


@pytest.fixture
def ids(day):
    _, c = day
    return {k: c[v]["id"] for k, v in {"coffee": "green_jinius_coffee", "cleaning": "green_jinius_cleaning",
                                        "produce": "green_jinius_produce", "paper": "green_jinius_paper"}.items()}


def pay(client, *invoice_ids):
    return client.post("/api/pay", json={"ids": list(invoice_ids), "request_id": str(uuid.uuid4())}).json()


def status_of(client, inv_id):
    return next(i for i in client.get("/api/day").json()["invoices"] if i["id"] == inv_id)["payment_status"]


def test_xml_is_stored_valid_and_totals_match(client, tmp_path, ids):
    body = pay(client, ids["coffee"], ids["cleaning"])
    assert body["channel_origin"] == "MOCK" and body["status"] == "submitted"
    xml_file = tmp_path / "batches" / f"{body['batch_id']}.xml"
    root = ET.fromstring(xml_file.read_text(encoding="utf-8"))
    amounts = [Decimal(e.text) for e in root.iter("{%s}InstdAmt" % NS["p"])]
    assert sorted(amounts) == [Decimal("214.00"), Decimal("500.00")]   # NCR-715 less its credit note
    assert Decimal(root.find(".//p:GrpHdr/p:CtrlSum", NS).text) == sum(amounts) == Decimal(str(body["total"]))
    assert int(root.find(".//p:GrpHdr/p:NbOfTxs", NS).text) == 2 == len(amounts)


def test_submitted_then_executed_then_paid(client, clock, ids):
    bid = pay(client, ids["coffee"])["batch_id"]
    assert client.get(f"/api/batches/{bid}").json() == {"status": "submitted"}
    clock.advance(1.9)
    assert client.get(f"/api/batches/{bid}").json() == {"status": "submitted"}
    clock.advance(0.1)
    assert client.get(f"/api/batches/{bid}").json() == {"status": "executed"}
    assert status_of(client, ids["coffee"]) == "paid"


def test_timeout_marks_batch_and_invoices_unknown_and_blocks_resend(client, clock, tmp_path, ids):
    assert client.post("/api/demo/simulate_timeout", json={"on": True}).json() == {"simulate_timeout": True}
    body = pay(client, ids["coffee"])
    assert body["batch_id"] and body["status"] == "unknown" and body["channel_origin"] == "MOCK"
    assert client.get(f"/api/batches/{body['batch_id']}").json() == {"status": "unknown"}
    assert status_of(client, ids["coffee"]) == "unknown"
    assert not (tmp_path / "batches" / f"{body['batch_id']}.xml").exists()
    again = pay(client, ids["coffee"])
    assert again["rejected"] == [{"id": ids["coffee"], "reason": "payment_status_unknown"}]
    clock.advance(60)                                         # time does not heal unknown
    assert client.get(f"/api/batches/{body['batch_id']}").json() == {"status": "unknown"}
    assert status_of(client, ids["coffee"]) == "unknown"
    # switching the failure off: new payments work again, the unknown one stays untouched
    client.post("/api/demo/simulate_timeout", json={"on": False})
    ok = pay(client, ids["paper"])
    clock.advance(2)
    assert client.get(f"/api/batches/{ok['batch_id']}").json() == {"status": "executed"}
    assert status_of(client, ids["coffee"]) == "unknown"


def test_unknown_survives_restart(day, clock, tmp_path, ids):
    a = TestClient(create_app(Settings(state_dir=tmp_path), clock))
    a.post("/api/demo/simulate_timeout", json={"on": True})
    pay(a, ids["coffee"])
    b = TestClient(create_app(Settings(state_dir=tmp_path), clock))
    assert status_of(b, ids["coffee"]) == "unknown"
    assert pay(b, ids["coffee"])["rejected"][0]["reason"] == "payment_status_unknown"


def test_connection_error_is_also_unknown(day, clock, tmp_path, ids):
    class Broken:
        origin = "MOCK"
        def submit(self, batch_id, xml): raise ConnectionResetError("reset by peer")
        def status(self, batch_id): return "submitted"
        def reset(self): pass
    c = TestClient(create_app(Settings(state_dir=tmp_path), clock, channel=Broken()))
    assert pay(c, ids["coffee"])["status"] == "unknown"
    assert status_of(c, ids["coffee"]) == "unknown"


def test_simulate_timeout_forbidden_in_prod(day, clock, tmp_path):
    c = TestClient(create_app(Settings(mode="prod", state_dir=tmp_path, api_token="t"), clock),
                   headers={"Authorization": "Bearer t"})
    r = c.post("/api/demo/simulate_timeout", json={"on": True})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "demo_only"


def test_setting_enables_simulation_from_the_start(day, clock, tmp_path, ids):
    c = TestClient(create_app(Settings(state_dir=tmp_path, simulate_timeout=True), clock))
    assert pay(c, ids["coffee"])["status"] == "unknown"


def test_feed_has_mock_events(client, clock, ids):
    bid = pay(client, ids["coffee"])["batch_id"]
    clock.advance(2)
    client.get(f"/api/batches/{bid}")
    client.post("/api/demo/simulate_timeout", json={"on": True})
    pay(client, ids["paper"])
    log = [e for e in client.get("/api/log").json() if e["path"].startswith("/remittance")]
    assert {e["service"] for e in log} == {"Jinius"} and {e["origin"] for e in log} == {"MOCK"}
    assert [(e["method"], e["path"], e["status"]) for e in reversed(log)] == [
        ("POST", "/remittance/batches", 202), ("GET", "/remittance/batches/{id}", 200),
        ("POST", "/remittance/batches", 504)]


def test_reset_forgets_batches_and_xml(client, tmp_path, ids):
    bid = pay(client, ids["coffee"])["batch_id"]
    client.post("/api/demo/simulate_timeout", json={"on": True})
    assert (tmp_path / "batches" / f"{bid}.xml").exists()
    assert client.post("/api/demo/reset").status_code == 200
    assert not (tmp_path / "batches").exists()
    assert pay(client, ids["coffee"])["status"] == "submitted"        # flag restored, invoice unpaid again


def test_live_channel_is_not_available():
    live = LiveRemittance()
    for call in (lambda: live.submit("B-1", "<x/>"), lambda: live.status("B-1"), live.reset):
        with pytest.raises(NotImplementedError, match="no Jinius API access yet"):
            call()


def test_credit_note_is_stated_in_the_remittance_information(client, tmp_path, ids):
    """NCR-715: €548 invoice less credit note CN-NCR-041 €48. The transfer is €500 and the file says why."""
    body = pay(client, ids["coffee"])
    root = ET.fromstring((tmp_path / "batches" / f"{body['batch_id']}.xml").read_text(encoding="utf-8"))
    tx = root.find(".//p:CdtTrfTxInf", NS)
    assert tx.find("p:Amt/p:InstdAmt", NS).text == "500.00"
    strd = tx.find("p:RmtInf/p:Strd", NS)
    # ISO 20022 order inside Strd: RfrdDocAmt before CdtrRefInf
    assert [c.tag.split("}")[1] for c in strd] == ["RfrdDocAmt", "CdtrRefInf"]
    amt = {c.tag.split("}")[1]: c.text for c in strd.find("p:RfrdDocAmt", NS)}
    assert amt == {"DuePyblAmt": "548.00", "CdtNoteAmt": "48.00", "RmtdAmt": "500.00"}
    assert strd.find("p:CdtrRefInf/p:Ref", NS).text == "NCR-715"


def test_invoice_without_credit_note_has_no_referred_amounts(client, tmp_path, ids):
    body = pay(client, ids["cleaning"])
    root = ET.fromstring((tmp_path / "batches" / f"{body['batch_id']}.xml").read_text(encoding="utf-8"))
    assert root.find(".//p:RfrdDocAmt", NS) is None
