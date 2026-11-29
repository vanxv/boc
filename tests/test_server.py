"""HTTP layer: contract, error codes, idempotency, IBAN hygiene. No network, no sleeping."""
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from guard import iban as ib
from guard.clock import FakeClock
from guard.server import create_app
from guard.settings import ROOT, Settings
from guard.sources import load_day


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
    jinius = json.loads((ROOT / "data/fixtures/jinius_invoices.json").read_text())["documents"]
    approved = [d for d in jinius if d["status"] == "Approved"]
    body = client.get("/api/day").json()
    assert len(body["invoices"]) == len(fixture["invoices"]) + len(approved)
    assert body["pay_day"] == fixture["pay_day"]
    for lvl in ("green", "yellow", "red"):
        assert body["summary"][lvl] == sum(1 for i in body["invoices"] if i["risk_level"] == lvl)
    assert body["summary"]["checks"] == 8
    suppliers = {i["supplier_id"]: False for i in fixture["invoices"]}
    sup_by_tin = {x["tin"]: x["id"] for x in json.loads((ROOT / "data/fixtures/suppliers.json").read_text())["suppliers"]}
    suppliers.update({sup_by_tin[d["issuerTaxIdNumber"]]: True for d in approved})
    assert body["jinius_counter"] == {"outside": sum(not v for v in suppliers.values()), "total": len(suppliers)}
    inv = body["invoices"][0]
    assert {"id", "supplier", "invoice_no", "amount", "channel", "origin", "iban_masked", "risk_level",
            "payment_status", "score", "line", "action", "anomalies", "uses_mock"} <= set(inv)
    assert {i["origin"] for i in body["invoices"] if i["channel"] == "jinius"} == {"MOCK"}
    assert {i["origin"] for i in body["invoices"] if i["channel"] == "email_pdf"} == {"FIXTURE"}
    assert next(i for i in body["invoices"] if i["invoice_no"] == "NCR-715")["due_date"] == "2026-12-24"
    assert next(i for i in body["invoices"] if i["id"] == "PDF-8")["original_invoice_id"] == "PDF-2"


def test_red_forgery_uses_mock(client):
    red = next(i for i in client.get("/api/day").json()["invoices"] if i["invoice_no"] == "INV-K-0471")
    assert red["risk_level"] == "red" and red["uses_mock"] is True and red["anomalies"]


def test_no_full_iban_in_dashboard_or_mutation_responses(client, ids):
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


def test_manual_payment_details_and_owner_outcome(client, ids, clock, tmp_path):
    rows = invoices(client)
    manual = rows[ids["pdf_green"]]
    path = f"/api/invoices/{manual['id']}"
    revision = manual["revision"]
    assert manual["manual_details_available"]
    details = client.get(f"{path}/manual-details", params={"revision": revision})
    assert details.status_code == 200
    assert details.headers["cache-control"] == "no-store"
    assert ib.masked(details.json()["iban"]) == manual["iban_masked"]
    assert err(client.get(f"{path}/manual-details", params={"revision": "stale"})) == "invoice_changed"
    red = rows[ids["red"]]
    assert client.get(f"/api/invoices/{red['id']}/manual-details", params={"revision": red["revision"]}).status_code == 409
    jinius = rows[ids["jinius"]]
    assert err(client.post(f"/api/invoices/{jinius['id']}/manual-payment",
                           json={"revision": jinius["revision"], "outcome": "reported"})) == "manual_channel_required"

    unknown = client.post(f"{path}/manual-payment", json={"revision": revision, "outcome": "unknown"})
    assert unknown.json()["payment_status"] == "unknown"
    assert client.get(f"{path}/manual-details", params={"revision": revision}).status_code == 409
    reported = client.post(f"{path}/manual-payment", json={"revision": revision, "outcome": "reported"})
    assert reported.json()["payment_status"] == "reported"
    assert details.json()["iban"] not in reported.text
    retry = client.post(f"{path}/manual-payment", json={"revision": revision, "outcome": "reported"})
    assert retry.status_code == 200
    restarted = TestClient(create_app(Settings(state_dir=tmp_path), clock))
    assert invoices(restarted)[manual["id"]]["payment_status"] == "reported"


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
    assert client.get(f"/api/batches/{batch}").json() == {"status": "submitted", "jinius_status": "Processing"}
    assert invoices(client)[ids["jinius"]]["payment_status"] == "pending"
    clock.advance(1)
    assert client.get(f"/api/batches/{batch}").json() == {"status": "submitted", "jinius_status": "PendingApproval"}
    clock.advance(3)
    assert client.get(f"/api/batches/{batch}").json() == {"status": "executed", "jinius_status": "Paid"}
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
    prod = TestClient(create_app(Settings(mode="prod", state_dir=tmp_path / "b", api_token="t"), clock),
                      headers={"Authorization": "Bearer t"})
    r = prod.post("/api/demo/reset")
    assert r.status_code == 403 and err(r) == "demo_only"


def test_log_has_only_startup_source_attempts_and_placeholder_page(client):
    # only the Jinius stub answered at startup; the live source has no credentials and made no call
    assert [(e["service"], e["path"], e["origin"]) for e in client.get("/api/log").json()] == [
        ("Jinius", "/v3/invoices/payable", "MOCK")]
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


# ---------------------------------------------------------------- hardening

def test_api_token_required_when_configured(day, clock, tmp_path):
    c = TestClient(create_app(Settings(state_dir=tmp_path, api_token="s3cret"), clock))
    assert c.get("/api/day").status_code == 401
    assert c.get("/api/day", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.get("/api/day", headers={"Authorization": "Bearer s3cret"}).status_code == 200


def test_prod_mode_refuses_to_start_without_token(day, clock, tmp_path):
    with pytest.raises(RuntimeError):
        create_app(Settings(state_dir=tmp_path, mode="prod"), clock)


@pytest.mark.parametrize("amount,currency,reason", [
    (0, "EUR", "invalid_amount"), (-5, "EUR", "invalid_amount"),
    (float("nan"), "EUR", "invalid_amount"), (100, "USD", "unsupported_currency")])
def test_pay_rejects_bad_amount_or_currency(day, amount, currency, reason):
    from guard import payment
    ctx, by_case = day
    inv = {**by_case["green_jinius_coffee"], "amount": amount, "currency": currency}
    assert payment.invalid_amount_or_currency(inv) == reason


def test_pending_state_is_on_disk_before_the_channel_is_called(day, clock, tmp_path, ids):
    from guard import state as store
    from guard.remittance import MockRemittance
    seen = {}

    class Spy(MockRemittance):
        def submit(self, file):
            seen["ledger"] = json.loads((tmp_path / store.LEDGER).read_text())
            return super().submit(file)

    app = create_app(Settings(state_dir=tmp_path), clock,
                     channel=Spy(tmp_path, clock, None, False))
    c = TestClient(app)
    assert c.post("/api/pay", json={"ids": [ids["jinius"]], "request_id": rid()}).status_code == 200
    assert "pending" in seen["ledger"]["status"].values()


# ---------------------------------------------------------------- reconciliation, duplicates, history

def test_reconcile_matches_manual_payment_and_flags_paid_but_missing():
    from decimal import Decimal
    from guard.payment import Ledger, status_key
    from guard.reconcile import reconcile
    a = {"id": "A", "invoice_no": "LBS/2026/324", "amount": 100, "currency": "EUR", "client_id": "c", "supplier_id": "s"}
    b = {**a, "id": "B", "invoice_no": "X-1", "amount": 50}
    led = Ledger()
    led.status[status_key(b)] = "paid"
    rows = [{"direction": "DEBIT", "amount": Decimal("100.00"), "currency": "EUR", "date": "2026-11-20",
             "reference": "Pay lbs 2026 324"},
            {"direction": "CREDIT", "amount": Decimal("50"), "currency": "EUR", "date": "x", "reference": "X-1"},
            {"direction": "DEBIT", "amount": Decimal("9"), "currency": "EUR", "date": "y", "reference": "rent"}]
    out = reconcile([a, b], led, rows)
    by = {i["id"]: i for i in out["items"]}
    assert by["A"]["match"] == "matched" and not by["A"]["alert"]
    assert by["B"]["match"] == "unmatched" and by["B"]["alert"]      # a credit never counts as payment
    assert out["unexplained_debits"] == 1


def test_reconciliation_endpoint(client):
    r = client.get("/api/reconciliation")
    assert r.status_code == 200 and r.json()["origin"] and r.json()["items"]


def test_cancelling_duplicate_does_not_cancel_original(client, day):
    _, by_case = day
    orig, dup = by_case["green_normal"]["id"], by_case["red_duplicate"]["id"]
    assert client.post(f"/api/invoices/{dup}/cancel").status_code == 200
    inv = invoices(client)
    assert inv[dup]["payment_status"] == "cancelled" and inv[orig]["payment_status"] == "unpaid"


def test_executed_payment_enters_history_without_flagging_itself(client, ids):
    before = invoices(client)[ids["jinius"]]["risk_level"]
    r = client.post("/api/pay", json={"ids": [ids["jinius"]], "request_id": rid()})
    assert r.status_code == 200
    client.get("/api/day")
    after = invoices(client)[ids["jinius"]]
    assert before == "green" and after["risk_level"] == "green"
    assert not any(a["code"].startswith("duplicate") for a in after["anomalies"])

def test_protected_local_dashboard_session(tmp_path):
    cfg = Settings(api_token="local-test", state_dir=tmp_path)
    client = TestClient(create_app(cfg, browser_code="one-use"), base_url="http://127.0.0.1:8000")
    headers = {"Origin": "http://127.0.0.1:8000", "X-Guard-Login": "one-use"}
    assert client.get("/api/day").status_code == 401
    assert client.post("/local-session", headers={**headers, "Origin": "http://elsewhere.test"}).status_code == 401
    response = client.post("/local-session", headers=headers)
    assert response.status_code == 204 and "HttpOnly" in response.headers["set-cookie"]
    assert client.post("/local-session", headers=headers).status_code == 401
    assert client.get("/api/day").status_code == 200
    assert client.post("/api/demo/simulate_timeout", json={"on": True}).status_code == 401
    assert client.post("/api/demo/simulate_timeout", headers=headers, json={"on": True}).status_code == 200

def test_refresh_preserves_decisions_payments_and_demo_mode(client, ids):
    client.post(f"/api/invoices/{ids['red']}/cancel")
    client.post("/api/pay", json={"request_id": rid(), "ids": [ids["jinius"]]})
    client.post("/api/demo/simulate_timeout", json={"on": True})
    body = client.post("/api/day/refresh").json()
    assert body["demo"] == {"enabled": True, "simulate_timeout": True}
    statuses = {i["id"]: i["payment_status"] for i in body["invoices"]}
    assert statuses[ids["red"]] == "cancelled" and statuses[ids["jinius"]] == "pending"

def test_submit_uses_reviewed_invoice_revision(client, ids):
    item = invoices(client)[ids["jinius"]]
    data = {"ids": [item["id"]], "request_id": rid(), "revisions": {item["id"]: "older"}}
    assert client.post("/api/pay", json=data).json()["rejected"] == [{"id": item["id"], "reason": "invoice_changed"}]
    data.update(request_id=rid(), revisions={item["id"]: item["revision"]})
    assert client.post("/api/pay", json=data).json()["status"] == "submitted"


def test_statement_requires_a_whole_reference_and_unique_invoice():
    from guard.payment import Ledger
    from guard.reconcile import reconcile
    a = {"id": "a", "invoice_no": "INV-1", "client_id": "c", "supplier_id": "s", "currency": "EUR", "amount": 10}
    row = {"direction": "DEBIT", "reference": "pay INV-10", "amount": 10, "currency": "EUR", "date": "2026-11-20"}
    assert reconcile([a], Ledger(), [row])["items"][0]["match"] == "unmatched"
    result = reconcile([a, {**a, "id": "b", "supplier_id": "other"}], Ledger(), [{**row, "reference": "INV1"}])
    assert [i["match"] for i in result["items"]] == ["ambiguous", "ambiguous"]


def test_demo_changes_require_trusted_browser_origin(client):
    assert client.post("/api/demo/reset", headers={"Origin": "https://unrelated.invalid"}).status_code == 403
    assert client.post("/api/demo/simulate_api", headers={"Origin": "http://localhost:5173"}).status_code == 200


def test_invoice_pdf_is_served_inline(client, ids):
    inv = invoices(client)[ids["red"]]
    assert inv["pdf_url"] == f"/api/invoices/{ids['red']}/pdf"
    r = client.get(inv["pdf_url"])
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"] == 'inline; filename="INV-K-0471.pdf"'   # not the "forged" file name
    assert r.content.startswith(b"%PDF") and r.content.count(b"%%EOF") == 2   # the forged, appended file


def test_jinius_invoice_has_no_pdf(client, ids):
    assert invoices(client)[ids["jinius"]]["pdf_url"] is None
    r = client.get(f"/api/invoices/{ids['jinius']}/pdf")
    assert r.status_code == 404 and err(r) == "no_pdf"


def test_pdf_of_unknown_invoice_is_404(client):
    r = client.get("/api/invoices/nope/pdf")
    assert r.status_code == 404 and err(r) == "unknown_invoice"


def test_pdf_outside_the_pdf_folder_is_never_served(client, ids):
    state = client.app.state.guard
    state.find(ids["red"])["pdf"] = "data/fixtures/emails.json"   # inside the repo, outside data/pdfs
    r = client.get(f"/api/invoices/{ids['red']}/pdf")
    assert r.status_code == 404 and err(r) == "no_pdf"
