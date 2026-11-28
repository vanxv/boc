"""The pitch scenario end to end through HTTP. Asserts codes, levels and statuses, not wording."""
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from guard.clock import FakeClock
from guard.server import create_app
from guard.settings import ROOT, Settings


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def client(day, clock, tmp_path):
    return TestClient(create_app(Settings(state_dir=tmp_path), clock))


def by_case(day):
    _, cases = day
    return cases


def invoice(client, inv_id):
    return next(i for i in client.get("/api/day").json()["invoices"] if i["id"] == inv_id)


def test_scenario(day, client, clock):
    ids = {c: i["id"] for c, i in by_case(day).items()}
    ids["duplicate"] = next(i["id"] for i in json.loads((ROOT / "data/fixtures/invoices_today.json").read_text())["invoices"]
                            if i["case"] == "red_duplicate")
    body = client.get("/api/day").json()
    assert {k: body["summary"][k] for k in ("green", "yellow", "red")} == {"green": 8, "yellow": 2, "red": 2}
    assert body["jinius_counter"] == {"outside": 7, "total": 11}
    assert body["summary"]["stopped_amount"] == 0.0   # nothing cancelled yet

    # 1. forged Kyriakou invoice: red, owner cancels it
    kyr = invoice(client, ids["red_forgery"])
    assert kyr["invoice_no"] == "INV-K-0471" and kyr["risk_level"] == "red"
    r = client.post(f"/api/invoices/{kyr['id']}/cancel")
    assert r.status_code == 200 and r.json()["payment_status"] == "cancelled"
    assert client.get("/api/day").json()["summary"]["stopped_amount"] == 1840.0   # the red-case finale

    # 2. Troodos: yellow, confirmed by phone, becomes green
    assert invoice(client, ids["yellow_bank_change"])["risk_level"] == "yellow"
    r = client.post(f"/api/invoices/{ids['yellow_bank_change']}/confirm")
    assert r.status_code == 200 and r.json()["risk_level"] == "green"

    # 3. pay Troodos (PDF channel) together with a green Jinius invoice
    jinius = ids["green_jinius_coffee"]
    r = client.post("/api/pay", json={"ids": [ids["yellow_bank_change"], jinius], "request_id": str(uuid.uuid4())})
    pay = r.json()
    assert r.status_code == 200 and pay["status"] == "submitted"
    assert pay["rejected"] == [{"id": ids["yellow_bank_change"], "reason": "channel_email_pdf_pay_in_1bank"}]
    assert [x["amount"] for x in pay["recipients"]] == [548.0]
    assert pay["jinius_status"] == "Processing"
    clock.advance(1)       # Jinius initiated the payment; the owner approves it in 1bank
    assert client.get(f"/api/batches/{pay['batch_id']}").json() == {"status": "submitted", "jinius_status": "PendingApproval"}
    assert invoice(client, jinius)["payment_status"] == "pending"
    clock.advance(3)
    assert client.get(f"/api/batches/{pay['batch_id']}").json() == {"status": "executed", "jinius_status": "Paid"}
    assert invoice(client, jinius)["payment_status"] == "paid"
    assert invoice(client, ids["yellow_bank_change"])["payment_status"] == "unpaid"

    # 4. the second LBS/2026/324 is red as a duplicate
    dup = invoice(client, ids["duplicate"])
    assert dup["invoice_no"] == "LBS/2026/324" and dup["risk_level"] == "red"
    assert invoice(client, ids["green_normal"])["risk_level"] == "green"
    # paying greens and confirming yellows does not change what was stopped
    assert client.get("/api/day").json()["summary"]["stopped_amount"] == 1840.0
    r = client.post(f"/api/invoices/{dup['id']}/cancel")
    assert r.status_code == 200
    assert client.get("/api/day").json()["summary"]["stopped_amount"] == 2258.0   # + LBS duplicate 418


def test_all_four_jinius_invoices_are_payable_in_one_batch(day, client):
    jinius = [i["id"] for i in client.get("/api/day").json()["invoices"] if i["channel"] == "jinius"]
    assert len(jinius) == 4
    r = client.post("/api/pay", json={"ids": jinius, "request_id": str(uuid.uuid4())}).json()
    assert r["rejected"] == [] and len(r["recipients"]) == 4
