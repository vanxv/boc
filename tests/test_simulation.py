"""Demo control "Simulate API round-trip": every check passes, nothing is shown as LIVE, state untouched."""
import httpx
import pytest
from fastapi.testclient import TestClient

from guard.clock import FakeClock
from guard.server import create_app
from guard.settings import Settings


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def client(day, tmp_path, clock, monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("the simulation must not open a real connection")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)
    return TestClient(create_app(Settings(state_dir=tmp_path), clock))


def test_simulation_passes_every_check_and_labels_calls_mock(client):
    before = client.get("/api/day").json()
    r = client.post("/api/demo/simulate_api")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"], [c for c in body["checks"] if not c["ok"]]
    assert {c["name"].split(":")[0] for c in body["checks"]} >= {"Jinius", "Jinius Remittance", "Bank of Cyprus"}
    feed = client.get("/api/log").json()
    assert body["calls"] >= 10 and "LIVE" not in {e["origin"] for e in feed}
    assert client.get("/api/day").json() == before


def test_simulation_is_demo_only(day, tmp_path, clock):
    c = TestClient(create_app(Settings(state_dir=tmp_path, mode="prod", api_token="t"), clock))
    r = c.post("/api/demo/simulate_api", headers={"Authorization": "Bearer t"})
    assert r.status_code == 403

def test_check_is_independent_of_operating_day_and_files(client):
    from copy import deepcopy
    from pathlib import Path
    state = client.app.state.guard
    state.ctx.today.clear()
    state.ctx.suppliers.clear()
    state.ledger.requests["sentinel"] = {"status": "unknown"}
    def snapshot():
        files = {p.relative_to(state.settings.state_dir): p.read_bytes()
                 for p in Path(state.settings.state_dir).rglob("*") if p.is_file()}
        return deepcopy((state.ctx, state.ledger, state.invoices, state.cache, files))
    root = Path(state.settings.state_dir)
    root.mkdir(exist_ok=True)
    for name in ("boc_session.json", "sentinel.processing.json", "confirmed_ibans.json"):
        (root / name).write_bytes(b"synthetic QA sentinel")
    before = snapshot()
    reports = [client.post("/api/demo/simulate_api").json() for _ in range(2)]
    assert reports[0] == reports[1] and reports[0]["ok"]
    assert before == snapshot()


def test_failed_stage_keeps_independent_checks_and_feed(client, monkeypatch):
    from guard import simulation
    def unavailable(*args):
        raise ConnectionError("synthetic test failure")
    monkeypatch.setattr(simulation.JiniusLiveSource, "fetch", unavailable)
    report = client.post("/api/demo/simulate_api").json()
    assert not report["ok"] and not report["checks"][0]["ok"]
    assert all(c["ok"] for c in report["checks"] if c["name"].startswith("Bank of Cyprus"))
    assert all(e["origin"] != "LIVE" for e in client.get("/api/log").json())
