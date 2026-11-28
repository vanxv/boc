"""HTTP layer: contract, error codes, idempotency, IBAN hygiene. No network, no sleeping."""
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from guard import iban as ib
from guard.clock import FakeClock
from guard.server import create_app
from guard.settings import ROOT, Settings


def rid() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def client(day, clock, tmp_path):  # `day` regenerates the fixture files first
    return TestClient(create_app(Settings(state_dir=tmp_path), clock))


@pytest.fixture
def ids(day):
    _, by_case = day
    return {
        "red": by_case["red_forgery"]["id"], "troodos": by_case["yellow_bank_change"]["id"],
        "pdf_green": by_case["green_normal"]["id"], "jinius": by_case["green_jinius_coffee"]["id"],
        "jinius2": by_case["green_jinius_cleaning"]["id"],
    }


def invoices(client):
    return {i["id"]: i for i in client.get("/api/day").json()["invoices"]}


def err(r):
    return r.json()["detail"]["code"]


def test_day_matches_fixture_and_summary(client):
    fixture = json.loads((ROOT / "data/fixtures/invoices_today.json").read_text())
    jinius = json.loads((ROOT / "data/fixtures/jinius_invoices.json").read_text())
    body = client.get("/api/day").json()
    assert len(body["invoices"]) == len(fixture["invoices"]) + len(jinius["items"])
    assert body["pay_day"] == fixture["pay_day"]
    for lvl in ("green", "yellow", "red"):
        assert body["summary"][lvl] == sum(1 for i in body["invoices"] if i["risk_level"] == lvl)
    assert body["summary"]["checks"] == 7
    suppliers = {i["supplier_id"]: False for i in fixture["invoices"]}
    suppliers.update({i["supplier"]["id"]: True for i in jinius["items"]})
    assert body["jinius_counter"] == {"outside": sum(not v for v in suppliers.values()), "total": len(suppliers)}
    inv = body["invoices"][0]
    assert {"id", "supplier", "invoice_no", "amount", "channel", "origin", "iban_masked", "risk_level",
            "payment_status", "score", "line", "action", "anomalies", "uses_mock"} <= set(inv)
    assert {i["origin"] for i in body["invoices"] if i["channel"] == "jinius"} == {"MOCK"}
    assert {i["origin"] for i in body["invoices"] if i["channel"] == "email_pdf"} == {"FIXTURE"}


def test_red_forgery_uses_mock(client):
    red = next(i for i in client.get("/api/day").json()["invoices"] if i["invoice_no"] == "INV-K-0471")
    assert red["risk_level"] == "red" and red["uses_mock"] is True and red["anomalies"]


def test_no_full_iban_in_any_response(client, ids):
    fixture = json.loads((ROOT / "data/fixtures/invoices_today.json").read_text())
    sup = json.loads((ROOT / "data/fixtures/suppliers.json").read_text())
    full = {ib.normalize(i["iban"]) for i in fixture["invoices"] if i.get("iban")}
    full |= {ib.normalize(x) for s in sup["suppliers"] for x in s.get("confirmed_ibans", [])}
    assert full
    bodies = [client.get("/api/day").text,
              client.post(f"/api/invoices/{ids['troodos']}/confirm").text,
              client.post(f"/api/invoices/{ids['red']}/cancel").text]
    r = client.post("/api/pay", json={"ids": [ids["jinius"], ids["red"]], "request_id": rid()})
    bodies += [r.text, client.get("/api/day").text]
    for text in bodies:
        for iban in full:
            assert iban not in text.replace(" ", "")


def test_confirm_yellow_becomes_green(client, ids):
    r = client.post(f"/api/invoices/{ids['troodos']}/confirm")
    assert r.status_code == 200 and r.json()["risk_level"] == "green"


def test_confirm_red_and_green_rejected(client, ids):
    r = client.post(f"/api/invoices/{ids['red']}/confirm")
    assert r.status_code == 409 and err(r) == "risk_red"
    assert "verify and pay manually in 1bank" in r.json()["detail"]["message"]
    r = client.post(f"/api/invoices/{ids['jinius']}/confirm")
    assert r.status_code == 409 and err(r) == "risk_green"


def test_confirm_after_cancel_and_unknown(client, ids):
    assert client.post(f"/api/invoices/{ids['troodos']}/cancel").status_code == 200
    r = client.post(f"/api/invoices/{ids['troodos']}/confirm")
    assert r.status_code == 409 and err(r) == "payment_status_cancelled"
    assert r.json()["detail"]["message"] == "Invoice is already cancelled"
    r = client.post("/api/invoices/NOPE/confirm")
    assert r.status_code == 404 and err(r) == "unknown_invoice"
    assert client.post("/api/invoices/NOPE/cancel").status_code == 404


def test_cancel_red_and_green(client, ids):
    r = client.post(f"/api/invoices/{ids['red']}/cancel")
    assert r.status_code == 200 and r.json()["payment_status"] == "cancelled"
    r = client.post(f"/api/invoices/{ids['jinius']}/cancel")
    assert r.status_code == 409 and err(r) == "risk_green"


def test_pay_accepts_green_jinius_rejects_red(client, ids):
    r = client.post("/api/pay", json={"ids": [ids["red"], ids["jinius"]], "request_id": rid()})
    body = r.json()
    assert r.status_code == 200 and body["status"] == "submitted" and body["batch_id"]
    assert body["rejected"] == [{"id": ids["red"], "reason": "risk_red"}]
    assert body["recipients"] == [{"supplier": invoices(client)[ids["jinius"]]["supplier"], "amount": 548.0}]
    assert body["total"] == 548.0
    assert "xml" not in body


def test_pay_pdf_channel_rejected(client, ids):
    r = client.post("/api/pay", json={"ids": [ids["pdf_green"]], "request_id": rid()})
    body = r.json()
    assert body["rejected"] == [{"id": ids["pdf_green"], "reason": "channel_email_pdf_pay_in_1bank"}]
    assert body["batch_id"] is None and body["total"] == 0.0


def test_pay_validation(client, ids):
    for payload in ({"ids": [ids["jinius"]]},
                    {"ids": [ids["jinius"]], "request_id": "not-a-uuid"},
                    {"ids": [], "request_id": rid()},
                    {"ids": [f"X{n}" for n in range(101)], "request_id": rid()}):
        r = client.post("/api/pay", json=payload)
        assert r.status_code == 422 and err(r) == "validation_error"


def test_pay_new_request_id_rejected_as_pending(client, ids):
    client.post("/api/pay", json={"ids": [ids["jinius"]], "request_id": rid()})
    r = client.post("/api/pay", json={"ids": [ids["jinius"]], "request_id": rid()})
    assert r.json()["rejected"] == [{"id": ids["jinius"], "reason": "payment_status_pending"}]
    assert r.json()["batch_id"] is None


def test_pay_same_request_id_is_idempotent(client, ids):
    state = client.app.state.guard
    payload = {"ids": [ids["jinius"], ids["jinius2"]], "request_id": rid()}
    first = client.post("/api/pay", json=payload)
    second = client.post("/api/pay", json=payload)
    assert first.json() == second.json() and first.json()["batch_id"]
    assert len(state.ledger.batches) == 1


def test_get_pay_known_and_unknown(client, ids):
    payload = {"ids": [ids["jinius"]], "request_id": rid()}
    posted = client.post("/api/pay", json=payload).json()
    r = client.get(f"/api/pay/{payload['request_id']}")
    assert r.status_code == 200 and r.json() == posted
    r = client.get(f"/api/pay/{rid()}")
    assert r.status_code == 404 and err(r) == "unknown_request"


def test_batch_executes_after_delay(client, clock, ids):
    batch = client.post("/api/pay", json={"ids": [ids["jinius"]], "request_id": rid()}).json()["batch_id"]
    assert client.get(f"/api/batches/{batch}").json() == {"status": "submitted"}
    assert invoices(client)[ids["jinius"]]["payment_status"] == "pending"
    clock.advance(1)
    assert client.get(f"/api/batches/{batch}").json() == {"status": "submitted"}
    clock.advance(1)
    assert client.get(f"/api/batches/{batch}").json() == {"status": "executed"}
    assert invoices(client)[ids["jinius"]]["payment_status"] == "paid"
    r = client.get("/api/batches/B-nope")
    assert r.status_code == 404 and err(r) == "unknown_batch"


def test_decision_cache_reset_after_mutation(client, ids):
    assert invoices(client)[ids["troodos"]]["risk_level"] == "yellow"
    client.post(f"/api/invoices/{ids['troodos']}/confirm")
    assert invoices(client)[ids["troodos"]]["risk_level"] == "green"


def test_demo_reset_and_prod_forbidden(day, clock, ids, tmp_path):
    demo = TestClient(create_app(Settings(mode="demo", state_dir=tmp_path / "a"), clock))
    demo.post(f"/api/invoices/{ids['red']}/cancel")
    assert demo.post("/api/demo/reset").status_code == 200
    assert invoices(demo)[ids["red"]]["payment_status"] == "unpaid"
    prod = TestClient(create_app(Settings(mode="prod", state_dir=tmp_path / "b"), clock))
    r = prod.post("/api/demo/reset")
    assert r.status_code == 403 and err(r) == "demo_only"


def test_log_has_only_startup_source_attempts_and_placeholder_page(client):
    # only the Jinius stub answered at startup; the unimplemented live source made no call
    assert [(e["service"], e["path"], e["origin"]) for e in client.get("/api/log").json()] == [("Jinius", "/invoices", "MOCK")]
    assert client.get("/").status_code == 200


def test_static_frontend_served_and_api_wins(day, clock, tmp_path):
    (tmp_path / "index.html").write_text("<html>built</html>")
    app = TestClient(create_app(Settings(web_dist=tmp_path, state_dir=tmp_path / "state"), clock))
    assert "built" in app.get("/").text
    assert "invoices" in app.get("/api/day").json()


def test_cors_only_for_dev_origin(client):
    ok = client.get("/api/day", headers={"Origin": "http://localhost:5173"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
    other = client.get("/api/day", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in other.headers
