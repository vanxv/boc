"""Persistence: restart survival, demo reset, corrupted files, IBAN hygiene."""
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from guard import iban as ib
from guard.clock import FakeClock
from guard.server import create_app
from guard.settings import ROOT, Settings
from guard.state import StateError

IBAN_FILES = ("ledger.json", "journal.jsonl")


@pytest.fixture
def clock():
    return FakeClock()


def boot(tmp_path, clock, mode="demo"):
    token = "t" if mode == "prod" else ""
    return TestClient(create_app(Settings(mode=mode, state_dir=tmp_path, api_token=token), clock),
                      headers={"Authorization": "Bearer t"} if token else None)


@pytest.fixture
def ids(day):
    _, c = day
    return {"red": c["red_forgery"]["id"], "troodos": c["yellow_bank_change"]["id"],
            "jinius": c["green_jinius_coffee"]["id"]}


def inv(client, i):
    return next(x for x in client.get("/api/day").json()["invoices"] if x["id"] == i)


def test_confirm_survives_restart(tmp_path, clock, ids):
    a = boot(tmp_path, clock)
    assert inv(a, ids["troodos"])["risk_level"] == "yellow"
    assert a.post(f"/api/invoices/{ids['troodos']}/confirm").status_code == 200
    b = boot(tmp_path, clock)                       # a fresh AppState from the same directory
    assert inv(b, ids["troodos"])["risk_level"] == "green"


def test_cancel_survives_restart(tmp_path, clock, ids):
    boot(tmp_path, clock).post(f"/api/invoices/{ids['red']}/cancel")
    assert inv(boot(tmp_path, clock), ids["red"])["payment_status"] == "cancelled"


def test_pay_survives_restart(tmp_path, clock, ids):
    a = boot(tmp_path, clock)
    payload = {"ids": [ids["jinius"]], "request_id": str(uuid.uuid4())}
    first = a.post("/api/pay", json=payload).json()
    b = boot(tmp_path, clock)
    again = b.post("/api/pay", json={"ids": [ids["jinius"]], "request_id": str(uuid.uuid4())}).json()
    assert again["rejected"] == [{"id": ids["jinius"], "reason": "payment_status_pending"}]
    assert b.post("/api/pay", json=payload).json() == first          # same request_id -> same answer
    assert len(b.app.state.guard.ledger.batches) == 1
    assert b.get(f"/api/pay/{payload['request_id']}").json() == first
    # the batch keeps its submitted_at, so it still executes on time after the restart
    assert b.get(f"/api/batches/{first['batch_id']}").json()["status"] == "submitted"
    clock.advance(4)
    assert b.get(f"/api/batches/{first['batch_id']}").json()["status"] == "executed"
    assert inv(boot(tmp_path, clock), ids["jinius"])["payment_status"] == "paid"


def test_reset_in_demo_restores_day_and_keeps_boc_session(tmp_path, clock, ids):
    a = boot(tmp_path, clock)
    (tmp_path / "boc_session.json").write_text('{"subscription_id": "s"}')
    a.post(f"/api/invoices/{ids['troodos']}/confirm")
    a.post(f"/api/invoices/{ids['red']}/cancel")
    a.post("/api/pay", json={"ids": [ids["jinius"]], "request_id": str(uuid.uuid4())})
    assert a.post("/api/demo/reset").status_code == 200
    day = a.get("/api/day").json()
    assert {k: day["summary"][k] for k in ("green", "yellow", "red")} == {"green": 8, "yellow": 2, "red": 2}
    assert all(i["payment_status"] == "unpaid" for i in day["invoices"])
    assert (tmp_path / "boc_session.json").read_text() == '{"subscription_id": "s"}'
    journal = [json.loads(x) for x in (tmp_path / "journal.jsonl").read_text().splitlines()]
    assert [e["event"] for e in journal] == ["demo_reset"]            # a fresh journal
    assert inv(boot(tmp_path, clock), ids["troodos"])["risk_level"] == "yellow"  # confirmed IBAN is gone too


def test_reset_forbidden_in_prod_and_changes_nothing(tmp_path, clock, ids):
    p = boot(tmp_path, clock, mode="prod")
    p.post(f"/api/invoices/{ids['red']}/cancel")
    r = p.post("/api/demo/reset")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "demo_only"
    assert inv(boot(tmp_path, clock, mode="prod"), ids["red"])["payment_status"] == "cancelled"


@pytest.mark.parametrize("name, content", [
    ("ledger.json", "{not json"),
    ("ledger.json", json.dumps({"schema_version": 99, "status": {}, "batches": {}, "requests": {}})),
    ("ledger.json", json.dumps({"schema_version": 1, "status": {"a|b|c": "weird"}, "batches": {}, "requests": {}})),
    ("ledger.json", json.dumps({"schema_version": 1, "status": {"nokey": "paid"}, "batches": {}, "requests": {}})),
    ("confirmed_ibans.json", "[1, 2]"),
    ("confirmed_ibans.json", "oops"),
])
def test_corrupted_state_stops_startup_with_clear_error(tmp_path, clock, day, name, content):
    (tmp_path / name).write_text(content)
    with pytest.raises(StateError) as e:
        boot(tmp_path, clock)
    assert name in str(e.value) and ("corrupted" in str(e.value) or "malformed" in str(e.value))
    assert (tmp_path / name).read_text() == content                   # never silently reset


def test_no_full_iban_outside_confirmed_ibans(tmp_path, clock, ids):
    a = boot(tmp_path, clock)
    a.post(f"/api/invoices/{ids['troodos']}/confirm")
    a.post(f"/api/invoices/{ids['red']}/cancel")
    a.post("/api/pay", json={"ids": [ids["jinius"]], "request_id": str(uuid.uuid4())})
    clock.advance(2)
    a.get(f"/api/batches/{next(iter(a.app.state.guard.ledger.batches))}")
    fixture = json.loads((ROOT / "data/fixtures/invoices_today.json").read_text())
    sup = json.loads((ROOT / "data/fixtures/suppliers.json").read_text())
    full = {ib.normalize(i["iban"]) for i in fixture["invoices"] if i.get("iban")}
    full |= {ib.normalize(x) for s in sup["suppliers"] for x in s["confirmed_ibans"]}
    for name in IBAN_FILES:
        text = (tmp_path / name).read_text().replace(" ", "")
        assert text and not any(x in text for x in full), name
    assert "<" not in (tmp_path / "ledger.json").read_text()           # no pain.001 XML
    assert json.loads((tmp_path / "confirmed_ibans.json").read_text())["S-TRO"]   # the reference lives here


def test_files_are_written_atomically_and_journal_is_timestamped(tmp_path, clock, ids):
    a = boot(tmp_path, clock)
    a.post(f"/api/invoices/{ids['red']}/cancel")
    assert not list(tmp_path.glob("*.tmp"))
    ledger = json.loads((tmp_path / "ledger.json").read_text())
    assert ledger["schema_version"] == 1
    lines = [json.loads(x) for x in (tmp_path / "journal.jsonl").read_text().splitlines()]
    assert lines[0]["event"] == "cancelled_by_owner" and lines[0]["ts"] == clock.now().isoformat()
    a.post(f"/api/invoices/{ids['troodos']}/cancel")
    assert len((tmp_path / "journal.jsonl").read_text().splitlines()) == 2   # appended, not rewritten


def _age_confirmations(tmp_path, days):
    from datetime import date, timedelta
    p = tmp_path / "confirmed_at.json"
    data = json.loads(p.read_text())
    for stamps in data.values():
        for k, d in stamps.items():
            stamps[k] = (date.fromisoformat(d) - timedelta(days=days)).isoformat()
    p.write_text(json.dumps(data))


def test_phone_confirmation_expires_and_needs_reverification(tmp_path, clock, ids):
    a = boot(tmp_path, clock)
    a.post(f"/api/invoices/{ids['troodos']}/confirm")
    assert inv(a, ids["troodos"])["risk_level"] == "green"
    _age_confirmations(tmp_path, 100)
    assert inv(boot(tmp_path, clock), ids["troodos"])["risk_level"] == "green"   # still within the TTL
    _age_confirmations(tmp_path, 100)                                            # 200 days old now
    assert inv(boot(tmp_path, clock), ids["troodos"])["risk_level"] == "yellow"  # must be confirmed again


def test_confirmed_at_holds_no_full_iban_and_bad_file_stops_startup(tmp_path, clock, ids):
    a = boot(tmp_path, clock)
    a.post(f"/api/invoices/{ids['troodos']}/confirm")
    text = (tmp_path / "confirmed_at.json").read_text()
    assert "CY" not in text
    (tmp_path / "confirmed_at.json").write_text('{"S-TRO": {"k": "not-a-date"}}')
    with pytest.raises(StateError):
        boot(tmp_path, clock)

def test_lookup_and_settlement_after_invoice_leaves_source(tmp_path, clock, ids):
    client = boot(tmp_path, clock)
    invoice_id = ids["jinius"]
    rid = str(uuid.uuid4())
    posted = client.post("/api/pay", json={"ids": [invoice_id], "request_id": rid}).json()
    restored = boot(tmp_path, clock)
    state = restored.app.state.guard
    state.invoices[:] = [inv for inv in state.invoices if inv["id"] != invoice_id]
    state.ctx.today = state.invoices
    assert restored.get(f"/api/pay/{rid}").json()["recipients"] == posted["recipients"]
    clock.advance(10)
    assert restored.get(f"/api/batches/{posted['batch_id']}").json()["status"] == "executed"
    assert inv(boot(tmp_path, clock), invoice_id)["payment_status"] == "paid"
