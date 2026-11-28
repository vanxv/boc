"""Payment batches never stay pending forever.

- /api/day settles submitted batches itself, so a page reload does not freeze them in pending;
- a batch the channel has no record of becomes unknown (we cannot tell whether money left);
- a batch Jinius never acknowledged after STUCK_AFTER_S seconds becomes unknown;
- unknown invoices are never sent again.
"""
import uuid

import pytest
from fastapi.testclient import TestClient

from guard.clock import FakeClock
from guard.server import STUCK_AFTER_S, create_app
from guard.settings import Settings


@pytest.fixture
def env(day, tmp_path):
    clock = FakeClock()
    settings = Settings(state_dir=tmp_path / "state", replay_dir=tmp_path / "replay")
    client = TestClient(create_app(settings, clock))
    return client, clock, settings


def _green_jinius(client) -> list[str]:
    return [i["id"] for i in client.get("/api/day").json()["invoices"]
            if i["channel"] == "jinius" and i["risk_level"] == "green" and i["payment_status"] == "unpaid"]


def _pay(client, ids) -> dict:
    return client.post("/api/pay", json={"ids": ids, "request_id": str(uuid.uuid4())}).json()


def _statuses(client, ids) -> set[str]:
    return {i["payment_status"] for i in client.get("/api/day").json()["invoices"] if i["id"] in ids}


def test_day_settles_batch_without_polling_batches(env):
    client, clock, _ = env
    ids = _green_jinius(client)
    assert _pay(client, ids)["status"] == "submitted"
    assert _statuses(client, ids) == {"pending"}
    clock.advance(4)                                   # nobody calls /api/batches
    assert _statuses(client, ids) == {"paid"}


def test_batch_lost_by_channel_becomes_unknown_not_pending(env):
    client, clock, settings = env
    ids = _green_jinius(client)
    bid = _pay(client, ids)["batch_id"]
    for f in (settings.state_dir / "batches").glob("*.processing.json"):   # the channel loses the batch
        f.unlink()
    assert client.get(f"/api/batches/{bid}").json()["status"] == "unknown"
    assert _statuses(client, ids) == {"unknown"}
    again = _pay(client, ids)                          # never resent automatically
    assert again["batch_id"] is None
    assert {r["reason"] for r in again["rejected"]} == {"payment_status_unknown"}


def test_batch_without_confirmation_becomes_unknown_after_limit(env, monkeypatch):
    client, clock, _ = env
    ids = _green_jinius(client)
    bid = _pay(client, ids)["batch_id"]
    # Jinius keeps answering "Processing": the file is never acknowledged
    from guard.remittance import ChannelStatus, MockRemittance
    monkeypatch.setattr(MockRemittance, "status", lambda self, pid: ChannelStatus("Processing"))
    clock.advance(STUCK_AFTER_S - 1)
    assert client.get(f"/api/batches/{bid}").json() == {"status": "submitted", "jinius_status": "Processing"}
    clock.advance(2)
    assert client.get(f"/api/batches/{bid}").json()["status"] == "unknown"
    assert _statuses(client, ids) == {"unknown"}


def test_unreachable_channel_keeps_waiting_until_limit(env, monkeypatch):
    client, clock, _ = env
    ids = _green_jinius(client)
    bid = _pay(client, ids)["batch_id"]
    from guard.remittance import MockRemittance

    def down(self, pid):
        raise ConnectionError("channel unreachable")

    monkeypatch.setattr(MockRemittance, "status", down)
    clock.advance(5)
    assert client.get(f"/api/batches/{bid}").json()["status"] == "submitted"
    assert _statuses(client, ids) == {"pending"}
    clock.advance(STUCK_AFTER_S)
    assert client.get(f"/api/batches/{bid}").json()["status"] == "unknown"
