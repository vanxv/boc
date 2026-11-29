"""Payment channel: the Jinius remittance advice file, the Jinius statuses, timeout, call feed."""
import json
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from guard import remittance as rm
from guard import remittance_file as rf
from guard.clock import FakeClock
from guard.remittance import LiveRemittance
from guard.server import create_app
from guard.settings import Settings

NS = {"p": "urn:iso:std:iso:20022:tech:xsd:pain.001.001.03"}
NOW = datetime(2026, 11, 28, 8, 15, 0, tzinfo=timezone.utc)      # 10:15 in Nicosia (UTC+2)


@pytest.fixture
def clock():
    return FakeClock(NOW)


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


def batch(client, bid):
    return client.get(f"/api/batches/{bid}").json()


def stored_file(tmp_path, suffix):
    files = [f for f in (tmp_path / "batches").glob(f"*{suffix}") if not f.name.endswith(".processing.json")]
    assert len(files) == 1, files
    return files[0]


# ---------------------------------------------------------------- the file

def test_json_file_follows_the_jinius_format(client, tmp_path, ids, day):
    ctx, _ = day
    body = pay(client, ids["coffee"], ids["cleaning"])
    assert body["channel_origin"] == "MOCK" and body["status"] == "submitted"
    f = stored_file(tmp_path, ".json")
    assert f.name == f"20261128_{body['batch_id']}_AFD.json"          # YYYYMMDD_BatchNo_initials
    raw = f.read_text(encoding="utf-8")
    doc = json.loads(raw)
    hdr = doc["groupHeader"]
    assert hdr["remittanceAdviceId"] == body["batch_id"] and hdr["numberOfPayments"] == 2
    assert hdr["creationDateTime"] == "2026-11-28T10:15:00"
    assert hdr["executionDate"] == "2026-11-28"                        # current or future date, never the past
    assert '"totalAmount":762.00' in raw and hdr["totalAmount"] == 762.0 == body["total"]
    p = doc["payments"][0]
    assert p["paymentDetails"]["debtorDetails"] == {"accountNumber": "351012345671"}
    assert p["paymentDetails"]["creditorDetails"]["iban"] == ctx.suppliers["S-NCR"]["confirmed_ibans"][0]
    assert p["paymentDetails"]["currency"] == "EUR" and '"amount":548.00' in raw
    sup = ctx.suppliers["S-NCR"]
    assert p["supplier"] == {"taxIdentificationNumber": sup["tin"], "vatNumber": sup["vat_number"],
                             "companyRegistrationNumber": sup["company_reg_no"], "companyName": sup["name"],
                             "email": sup["email"]}
    assert [(i["supplierInvoiceNumber"], i["issueDate"]) for i in p["invoices"]] == [("NCR-715", "2026-11-24")]
    refs = [x["paymentDetails"]["paymentReference"] for x in doc["payments"]]
    assert len(set(refs)) == 2 and all(r.startswith(body["batch_id"] + "-") and len(r) <= 35 for r in refs)


def test_one_payment_per_supplier_with_all_its_invoices(day):
    ctx, cases = day
    a = cases["green_jinius_coffee"]
    b = {**a, "id": "JIN-extra", "invoice_no": "NCR-716", "amount": 12.5}
    f = rf.build([a, b, cases["green_jinius_paper"]], ctx, "B-T", NOW)
    doc = json.loads(f.content)
    assert [len(p["invoices"]) for p in doc["payments"]] == [2, 1]
    assert doc["payments"][0]["paymentDetails"]["amount"] == 560.5
    assert f.refs == {"B-T-101": [a["id"], "JIN-extra"], "B-T-102": [cases["green_jinius_paper"]["id"]]}


def test_xml_file_is_pain001_with_jinius_fields(day, tmp_path, clock, ids):
    c = TestClient(create_app(Settings(state_dir=tmp_path, remittance_format="xml"), clock))
    body = pay(c, ids["coffee"], ids["cleaning"])
    f = stored_file(tmp_path, ".xml")
    root = ET.fromstring(f.read_text(encoding="utf-8"))
    amounts = [Decimal(e.text) for e in root.iter("{%s}InstdAmt" % NS["p"])]
    assert sorted(amounts) == [Decimal("214.00"), Decimal("548.00")]
    assert Decimal(root.find(".//p:GrpHdr/p:CtrlSum", NS).text) == sum(amounts) == Decimal(str(body["total"]))
    assert root.find(".//p:GrpHdr/p:MsgId", NS).text == body["batch_id"]
    assert root.find(".//p:GrpHdr/p:CreDtTm", NS).text == "2026-11-28T10:15:00"
    assert root.find(".//p:PmtInf/p:PmtMtd", NS).text == "TRF"
    assert root.find(".//p:PmtInf/p:ReqdExctnDt", NS).text == "2026-11-28"
    assert root.find(".//p:DbtrAgt/p:FinInstnId/p:BIC", NS).text == "BCYPCY2N"
    tx = root.find(".//p:CdtTrfTxInf", NS)
    keys = [o.find("p:Id", NS).text for o in tx.findall("p:Cdtr/p:Id/p:OrgId/p:Othr", NS)]
    assert keys == ["taxIdentificationNumber", "vatNumber", "companyRegistrationNumber"]
    assert tx.find("p:Cdtr/p:CtctDtls/p:EmailAdr", NS).text.endswith(".example")
    strd = tx.find("p:RmtInf/p:Strd", NS)
    assert strd.find("p:CdtrRefInf/p:Ref", NS).text == "NCR-715"
    assert strd.find("p:RfrdDocInf/p:RltdDt", NS).text == "2026-11-24"
    assert len(strd.find("p:RfrdDocInf/p:Nb", NS).text) <= 35


def test_missing_values_are_left_out_not_sent_empty(day):
    ctx, cases = day
    inv = cases["green_jinius_coffee"]
    sup = ctx.suppliers[inv["supplier_id"]]
    saved = sup.pop("company_reg_no")
    try:
        doc = json.loads(rf.build([inv], ctx, "B-T", NOW).content)
        assert "companyRegistrationNumber" not in doc["payments"][0]["supplier"]
        xml = rf.build([inv], ctx, "B-T", NOW, "xml").content
        assert "companyRegistrationNumber" not in xml and "<EmailAdr />" not in xml
    finally:
        sup["company_reg_no"] = saved


def test_supplier_without_two_tax_ids_or_email_is_not_sent(client, ids):
    state = client.app.state.guard
    inv = next(i for i in state.invoices if i["id"] == ids["coffee"])
    sup = state.ctx.suppliers[inv["supplier_id"]]
    sup["tin"], sup["vat_number"] = "", ""
    assert pay(client, ids["coffee"])["rejected"] == [{"id": ids["coffee"], "reason": "supplier_tax_ids_missing"}]
    state.ctx.suppliers[state.find(ids["paper"])["supplier_id"]]["email"] = None
    assert pay(client, ids["paper"])["rejected"] == [{"id": ids["paper"], "reason": "supplier_email_missing"}]


def test_initials_and_reference_rules():
    assert rf.initials("Andreas Food Distribution Ltd") == "AFD"
    assert rf.initials("Kyriakou Fresh Dairy & Co Limited") == "KFD"
    assert rf.initials("Polis Ltd") == "PX"
    with pytest.raises(ValueError):
        rf.payment_reference("B_bad id", 1, 1)


# ---------------------------------------------------------------- statuses

def test_processing_then_pending_approval_then_paid(client, clock, ids):
    body = pay(client, ids["coffee"])
    bid = body["batch_id"]
    assert body["jinius_status"] == "Processing"
    assert batch(client, bid) == {"status": "submitted", "jinius_status": "Processing"}
    clock.advance(rm.PROCESSING_S)
    assert batch(client, bid) == {"status": "submitted", "jinius_status": "PendingApproval"}
    assert status_of(client, ids["coffee"]) == "pending"
    clock.advance(rm.APPROVAL_S - 0.1)
    assert batch(client, bid)["jinius_status"] == "PendingApproval"
    clock.advance(0.1)
    assert batch(client, bid) == {"status": "executed", "jinius_status": "Paid"}
    assert status_of(client, ids["coffee"]) == "paid"


class Scripted:
    """A channel that answers whatever the test sets in `answer` (by processing id)."""
    origin = "MOCK"

    def __init__(self):
        self.answer, self.files = None, []

    def submit(self, file):
        self.files.append(file)
        return f"proc-{len(self.files)}"

    def status(self, pid):
        return self.answer(self.files[int(pid.split("-")[1]) - 1])

    def reset(self):
        self.files.clear()


@pytest.fixture
def scripted(day, clock, tmp_path):
    ch = Scripted()
    return TestClient(create_app(Settings(state_dir=tmp_path), clock, channel=ch)), ch


def test_all_payments_failed_makes_invoices_payable_again_with_the_same_advice_id(scripted, ids):
    c, ch = scripted
    first = pay(c, ids["coffee"])
    ch.answer = lambda f: rm.ChannelStatus(rm.SUBMITTED, rm.FAILED, {r: "Failed" for r in f.refs})
    assert batch(c, first["batch_id"]) == {"status": "failed", "jinius_status": "Failed"}
    assert status_of(c, ids["coffee"]) == "unpaid"          # Jinius says no money moved
    again = pay(c, ids["coffee"])
    assert again["batch_id"] != first["batch_id"]
    assert batch(c, first["batch_id"])["status"] == "failed"
    assert ch.files[1].advice_id == first["batch_id"]
    assert set(ch.files[0].refs).isdisjoint(ch.files[1].refs)   # payment references stay unique


def test_validation_failed_never_reuses_the_advice_id(scripted, ids):
    c, ch = scripted
    first = pay(c, ids["coffee"])
    ch.answer = lambda f: rm.ChannelStatus(rm.VALIDATION_FAILED, rm.UNSPECIFIED, errors=["InvalidDebitAccount"])
    assert batch(c, first["batch_id"])["status"] == "failed"
    assert status_of(c, ids["coffee"]) == "unpaid"
    again = pay(c, ids["coffee"])
    assert again["batch_id"] == first["batch_id"] + "-2"


def test_rejected_or_expired_payment_is_unpaid_and_the_rest_is_paid(scripted, ids):
    c, ch = scripted
    body = pay(c, ids["coffee"], ids["paper"])
    refs = sorted(ch.files[0].refs)
    ch.answer = lambda f: rm.ChannelStatus(rm.SUBMITTED, rm.COMPLETED, {refs[0]: "Paid", refs[1]: "RejectedByUser"})
    assert batch(c, body["batch_id"]) == {"status": "partial", "jinius_status": "RejectedByUser",
                                           "unpaid_ids": ch.files[0].refs[refs[1]]}
    paid_id, back_id = ch.files[0].refs[refs[0]][0], ch.files[0].refs[refs[1]][0]
    assert status_of(c, paid_id) == "paid" and status_of(c, back_id) == "unpaid"
    second = pay(c, back_id)
    assert second["batch_id"] != body["batch_id"]           # a different set of invoices, a new file


def test_pending_approval_is_waiting_not_lost(scripted, clock, ids):
    """Acknowledged by Jinius, waiting for the owner in 1bank: never turned into unknown by time."""
    from guard.server import STUCK_AFTER_S
    c, ch = scripted
    bid = pay(c, ids["coffee"])["batch_id"]
    ch.answer = lambda f: rm.ChannelStatus(rm.SUBMITTED, rm.PENDING, {r: "PendingApproval" for r in f.refs})
    assert batch(c, bid)["jinius_status"] == "PendingApproval"
    clock.advance(STUCK_AFTER_S * 100)
    assert batch(c, bid) == {"status": "submitted", "jinius_status": "PendingApproval"}
    ch.answer = lambda f: rm.ChannelStatus(rm.SUBMITTED, rm.COMPLETED, {r: "Expired" for r in f.refs})
    assert batch(c, bid) == {"status": "failed", "jinius_status": "Expired"}
    assert status_of(c, ids["coffee"]) == "unpaid"


def test_mock_refuses_a_reused_advice_id_unless_all_payments_failed(day, clock, tmp_path):
    ctx, cases = day
    ch = rm.MockRemittance(tmp_path, clock)
    f = rf.build([cases["green_jinius_coffee"]], ctx, "B-SAME", NOW)
    first = ch.submit(f)
    second = ch.submit(f)
    assert ch.status(first).remittance == rm.PROCESSING
    assert ch.status(second).remittance == rm.VALIDATION_FAILED


# ---------------------------------------------------------------- timeout and unknown

def test_timeout_marks_batch_and_invoices_unknown_and_blocks_resend(client, clock, tmp_path, ids):
    assert client.post("/api/demo/simulate_timeout", json={"on": True}).json() == {"simulate_timeout": True}
    body = pay(client, ids["coffee"])
    assert body["batch_id"] and body["status"] == "unknown" and body["channel_origin"] == "MOCK"
    assert batch(client, body["batch_id"])["status"] == "unknown"
    assert status_of(client, ids["coffee"]) == "unknown"
    assert not (tmp_path / "batches").exists() or not list((tmp_path / "batches").iterdir())
    again = pay(client, ids["coffee"])
    assert again["rejected"] == [{"id": ids["coffee"], "reason": "payment_status_unknown"}]
    clock.advance(60)                                         # time does not heal unknown
    assert batch(client, body["batch_id"])["status"] == "unknown"
    assert status_of(client, ids["coffee"]) == "unknown"
    # switching the failure off: new payments work again, the unknown one stays untouched
    client.post("/api/demo/simulate_timeout", json={"on": False})
    ok = pay(client, ids["paper"])
    clock.advance(rm.PROCESSING_S + rm.APPROVAL_S)
    assert batch(client, ok["batch_id"])["status"] == "executed"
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
        def submit(self, file): raise ConnectionResetError("reset by peer")
        def status(self, pid): raise AssertionError("never asked: there is no processing id")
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


# ---------------------------------------------------------------- feed and reset

def test_feed_shows_the_jinius_remittance_endpoints_as_mock(client, clock, ids):
    bid = pay(client, ids["coffee"])["batch_id"]
    clock.advance(rm.PROCESSING_S + rm.APPROVAL_S)
    batch(client, bid)
    client.post("/api/demo/simulate_timeout", json={"on": True})
    pay(client, ids["paper"])
    log = [e for e in client.get("/api/log").json() if e["path"].startswith("/v3/remittances")]
    assert {e["service"] for e in log} == {"Jinius"} and {e["origin"] for e in log} == {"MOCK"}
    assert [(e["method"], e["path"], e["status"]) for e in reversed(log)] == [
        ("POST", "/v3/remittances", 202), ("GET", "/v3/remittances/{processingId}", 200),
        ("POST", "/v3/remittances", 504)]


def test_reset_forgets_batches_and_files(client, tmp_path, ids):
    pay(client, ids["coffee"])
    client.post("/api/demo/simulate_timeout", json={"on": True})
    assert list((tmp_path / "batches").glob("*.json"))
    assert client.post("/api/demo/reset").status_code == 200
    assert not (tmp_path / "batches").exists()
    assert pay(client, ids["coffee"])["status"] == "submitted"        # flag restored, invoice unpaid again


def test_live_channel_is_not_available(day):
    ctx, cases = day
    live = LiveRemittance()
    f = rf.build([cases["green_jinius_coffee"]], ctx, "B-1", NOW)
    for call in (lambda: live.submit(f), lambda: live.status("p-1"), live.reset):
        with pytest.raises(NotImplementedError, match="no Jinius API access yet"):
            call()


def test_file_times_and_execution_date_are_nicosia_local(day):
    """22:30 UTC is already the next day in Nicosia: an execution date in the past would be rejected."""
    ctx, cases = day
    late = datetime(2026, 11, 28, 22, 30, tzinfo=timezone.utc)
    f = rf.build([cases["green_jinius_coffee"]], ctx, "B-T", late)
    hdr = json.loads(f.content)["groupHeader"]
    assert hdr["creationDateTime"] == "2026-11-29T00:30:00" and hdr["executionDate"] == "2026-11-29"
    assert f.name.startswith("20261129_")
