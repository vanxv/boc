"""Call feed, recorder and sanitizer. No network; files go to tmp_path."""
import copy
import json
import threading

import pytest
from fastapi.testclient import TestClient

from guard.apilog import ApiLog
from guard.clock import FakeClock
from guard.recorder import Recorder, sanitize
from guard.server import create_app
from guard.settings import Settings

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.c2lnbmF0dXJl"
IBAN = "CY93002001000000357000410005"


def test_sanitize_masks_nested_secrets_and_leaves_original_untouched():
    src = {"Access_Token": "abc", "data": [{"client_secret": "s", "ok": 1, "deep": {"JWS": "x", "id": 7}}],
           "headers": {"Authorization": "Bearer abc.def", "x-jws-signature": "sig"},
           "subscriptionId": "sub", "note": f"token {JWT} and Bearer abc123 end", "n": 3}
    before = copy.deepcopy(src)
    out = sanitize(src)
    assert src == before
    text = json.dumps(out)
    for leak in ("abc123", JWT, "\"sig\"", "\"sub\"", "\"s\""):
        assert leak not in text, leak
    assert out["Access_Token"] == "***" and out["data"][0]["client_secret"] == "***"
    assert out["data"][0]["deep"] == {"JWS": "***", "id": 7}
    assert out["headers"] == {"Authorization": "***", "x-jws-signature": "***"}
    assert out["subscriptionId"] == "***"
    assert out["note"] == "token *** and *** end" and out["n"] == 3


def test_every_secret_key_is_masked_case_insensitively():
    from guard.recorder import SECRET_KEYS
    out = sanitize({k.upper(): "v" for k in SECRET_KEYS})
    assert set(out.values()) == {"***"}


def test_record_load_roundtrip_keeps_iban_but_not_secrets(tmp_path):
    rec = Recorder(tmp_path)
    path = rec.record("BoC", "accounts", {"account": {"IBAN": IBAN}, "access_token": "t0k", "x": JWT})
    assert path == tmp_path / "BoC" / "accounts.json"
    loaded = rec.load("BoC", "accounts")
    assert loaded == {"account": {"IBAN": IBAN}, "access_token": "***", "x": "***"}
    assert "t0k" not in path.read_text() and IBAN in path.read_text()
    assert rec.load("BoC", "missing") is None


@pytest.mark.parametrize("service, key", [("BoC", "../x"), ("BoC", "a/b"), ("..", "k"), ("BoC", ""),
                                          ("BoC", ".hidden"), ("BoC", "a..b"), ("a/b", "k")])
def test_unsafe_names_rejected(tmp_path, service, key):
    rec = Recorder(tmp_path)
    with pytest.raises(ValueError):
        rec.record(service, key, {})
    with pytest.raises(ValueError):
        rec.load(service, key)


def test_apilog_ring_buffer_order_and_limits():
    log = ApiLog(FakeClock(), capacity=200)
    for i in range(250):
        log.log_call("BoC", "get", f"/v1/accounts/{{id}}", 200, i, "LIVE")
    recent = log.recent(1000)
    assert len(recent) == 200 and recent[0]["ms"] == 249 and recent[-1]["ms"] == 50
    assert len(log.recent()) == 50
    log.clear()
    assert log.recent() == []


def test_apilog_masks_iban_and_drops_query():
    log = ApiLog(FakeClock())
    log.log_call("BoC", "GET", f"/v1/accounts/{IBAN}/statement?code=secret&startDate=01/01/2026", 200, 5, "LIVE")
    ev = log.recent()[0]
    assert ev["path"] == "/v1/accounts/CY93 … 0005/statement" and ev["method"] == "GET"
    assert IBAN not in json.dumps(ev) and "secret" not in json.dumps(ev)
    assert set(ev) == {"ts", "service", "method", "path", "status", "ms", "origin"}


def test_apilog_is_thread_safe():
    log = ApiLog(FakeClock())
    ts = [threading.Thread(target=lambda: [log.log_call("Jinius", "GET", "/x", 200, 1, "MOCK") for _ in range(100)])
          for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(log.recent(1000)) == 200


def test_api_log_endpoint_order_limit_and_reset(day, tmp_path):
    app = create_app(Settings(mode="demo", state_dir=tmp_path), FakeClock())
    client = TestClient(app)
    log = app.state.guard.apilog
    for i in range(60):
        log.log_call("BoC", "GET", f"/v1/accounts/{IBAN}", 200, i, "LIVE")
    body = client.get("/api/log").json()
    assert len(body) == 50 and body[0]["ms"] == 59 and body[1]["ms"] == 58
    assert IBAN not in client.get("/api/log").text
    assert client.post("/api/demo/reset").status_code == 200
    assert [(entry["path"], entry["origin"]) for entry in client.get("/api/log").json()] == [
        ("/v3/invoices/payable", "MOCK")]
