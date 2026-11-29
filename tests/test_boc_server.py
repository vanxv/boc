"""BoC statement through the server: display only, falls back LIVE -> REPLAY -> FIXTURE."""
import json
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

import test_boc_ais as boc_tests
from guard.apilog import mask_ibans
from guard.clock import FakeClock
from guard.recorder import Recorder
from guard.server import create_app
from guard.settings import ROOT, Settings
from guard.sources.boc_ais import BocSandboxAIS

IBAN = "CY93002001000000357000410005"


@pytest.fixture
def clock():
    return FakeClock()


def server_with_bank(tmp_path, clock, bank=None, session=True):
    bank = bank or boc_tests.FakeBank()
    settings = Settings(state_dir=tmp_path / "state", replay_dir=tmp_path / "replay", root=ROOT,
                        boc_client_id="cid", boc_client_secret="csecret", boc_api_base=boc_tests.BASE,
                        boc_token_url=f"{boc_tests.BASE}/oauth2/token")
    http = httpx.Client(transport=httpx.MockTransport(bank))
    app = create_app(settings, clock)                       # real AppState first (creates apilog)
    state = app.state.guard
    state.boc = BocSandboxAIS(http, settings, clock, state.apilog, Recorder(settings.replay_dir))
    if session:
        exp = (clock.now() + timedelta(hours=1)).isoformat()
        state.boc.save_session({"subscription_id": "sub-1",
                                "user": {"token": "user-tok", "refresh_token": "r1", "expires_at": exp}})
    return TestClient(app), bank, state


def test_without_setup_the_statement_is_a_fixture(day, tmp_path, clock):
    # an empty replay dir: the repository's own recording must not leak into this test
    c = TestClient(create_app(Settings(state_dir=tmp_path, replay_dir=tmp_path / "replay"), clock))
    body = c.get("/api/boc/statement").json()
    assert body["origin"] == "FIXTURE" and body["used_in_decision"] is False
    assert 0 < len(body["rows"]) <= 50
    row = body["rows"][0]
    assert set(row) == {"date", "amount", "currency", "reference", "direction", "source"}
    assert isinstance(row["amount"], float) and row["direction"] == "DEBIT"
    dates = [r["date"] for r in body["rows"]]
    assert dates == sorted(dates, reverse=True)


def test_live_statement_and_feed(day, tmp_path, clock):
    c, bank, _ = server_with_bank(tmp_path, clock)
    body = c.get("/api/boc/statement").json()
    assert body["origin"] == "LIVE" and len(body["rows"]) == 3
    first = body["rows"][0]
    assert first == {"date": "2026-11-07", "amount": 0.1, "currency": "EUR", "reference": "",
                     "direction": None, "source": "BoC sandbox"}
    boc_events = [e for e in c.get("/api/log").json() if e["service"] == "BoC"]
    assert boc_events and {e["origin"] for e in boc_events} == {"LIVE"}
    assert any(r.headers.get("subscriptionId") == "sub-1" for r in bank.calls)


def test_outage_falls_back_to_replay(day, tmp_path, clock):
    c, bank, _ = server_with_bank(tmp_path, clock)
    assert c.get("/api/boc/statement").json()["origin"] == "LIVE"
    bank.down = True
    clock.advance(600)                                   # past the statement cache
    body = c.get("/api/boc/statement").json()
    assert body["origin"] == "REPLAY" and len(body["rows"]) == 3
    assert c.get("/api/log").json()[0]["origin"] == "REPLAY"


def test_bank_refusal_is_served_from_the_recording_without_secrets(day, tmp_path, clock):
    bank = boc_tests.FakeBank()
    c, _, _ = server_with_bank(tmp_path, clock, bank)
    assert c.get("/api/boc/statement").json()["origin"] == "LIVE"       # recorded
    bank.reject_data = True
    clock.advance(600)
    r = c.get("/api/boc/statement")
    assert r.status_code == 200 and r.json()["origin"] == "REPLAY" and len(r.json()["rows"]) == 3
    for leak in ("user-tok", "csecret"):
        assert leak not in r.text


def test_refusal_without_a_recording_falls_back_to_the_fixture(day, tmp_path, clock):
    bank = boc_tests.FakeBank()
    bank.quota = True
    c, _, _ = server_with_bank(tmp_path, clock, bank)
    r = c.get("/api/boc/statement")
    assert r.status_code == 200 and r.json()["origin"] == "FIXTURE"


def test_page_reloads_spend_one_statement_read_per_ten_minutes(day, tmp_path, clock):
    c, bank, _ = server_with_bank(tmp_path, clock)
    for _ in range(5):
        body = c.get("/api/boc/statement").json()
        c.get("/api/reconciliation")
        clock.advance(60)
    assert body["origin"] == "LIVE" and body["cached"] is True and body["fetched_at"]
    assert sum(1 for r in bank.calls if r.url.path.endswith("/statement")) == 1
    assert sum(1 for r in bank.calls if r.url.path.endswith("/v1/accounts")) == 1


def test_statement_never_changes_the_decision(day, tmp_path, clock):
    c, _, _ = server_with_bank(tmp_path, clock)
    before = c.get("/api/day").json()
    c.get("/api/boc/statement")
    assert c.get("/api/day").json() == before


def test_iban_like_text_in_descriptions_is_masked(day, tmp_path, clock, monkeypatch):
    monkeypatch.setitem(boc_tests.STATEMENT["transaction"][0], "description", f"Transfer to {IBAN} thanks")
    c, _, _ = server_with_bank(tmp_path, clock)
    body = c.get("/api/boc/statement")
    assert IBAN not in body.text and "CY93 … 0005" in body.text
    assert mask_ibans(f"x {IBAN} y") == "x CY93 … 0005 y"


def test_callback_page_is_static_and_does_not_echo_the_code(day, tmp_path, clock):
    c = TestClient(create_app(Settings(state_dir=tmp_path), clock))
    r = c.get("/boc/callback?code=SECRET-CODE-123&state=abc")
    assert r.status_code == 200 and "SECRET-CODE-123" not in r.text and "setup" in r.text


def test_demo_reset_keeps_boc_session(day, tmp_path, clock):
    c, _, state = server_with_bank(tmp_path, clock)
    assert c.post("/api/demo/reset").status_code == 200
    assert (tmp_path / "state" / "boc_session.json").exists()
    assert c.get("/api/boc/statement").json()["origin"] == "LIVE"

def test_balance_exposes_only_display_fields(day, tmp_path, clock):
    client, _, state = server_with_bank(tmp_path, clock, session=False)
    assert client.get("/api/boc/balance").json() == {"origin": "FIXTURE", "rows": []}
    state.recorder.record("BoC", "balance", [{"accountId": "private", "currency": "USD",
                           "balances": [{"balanceType": "AVAILABLE", "amount": 25}]}])
    assert client.get("/api/boc/balance").json() == {
        "origin": "REPLAY", "rows": [{"type": "AVAILABLE", "amount": 25, "currency": "USD"}]}
