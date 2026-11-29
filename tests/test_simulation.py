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
