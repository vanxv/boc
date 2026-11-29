"""BoC sandbox AIS on httpx.MockTransport: no network. Responses are shaped like the bank docs."""
import json
import os
import stat
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from guard.apilog import ApiLog
from guard.clock import FakeClock
from guard.recorder import Recorder
from guard.settings import ROOT, Settings
from guard.sources.boc_ais import BocError, BocSandboxAIS, parse_date, setup, statement_rows

BASE = "https://boc.test/psd2"
SECRET = "test-client-secret-VALUE"
STATEMENT = {"account": {"accountId": "acc-1", "IBAN": "CY93002001000000357000410005"},
             "transaction": [
                 {"id": "t1", "dcInd": "DEBIT", "transactionAmount": {"amount": "12.50", "currency": "EUR"},
                  "description": "Invoice 17", "postingDate": "05/11/2026", "valueDate": "06/11/2026"},
                 {"id": "t2", "transactionAmount": {"amount": "0.10", "currency": "EUR"}, "valueDate": "07/11/2026"},
                 {"id": "t3"}]}


class FakeBank:
    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.tokens = 0
        self.down = False          # data endpoints answer 503
        self.reject_data = False   # data endpoints answer 401 even with a fresh token
        self.quota = False         # data endpoints answer 429 (daily limit of reads without the user)
        self.consent = True

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        path = req.url.path.removeprefix("/psd2")
        if path == "/oauth2/token":
            form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
            self.tokens += 1
            body = {"access_token": f"tok-{self.tokens}", "expires_in": 3600}
            if form["grant_type"] != "client_credentials":
                body["refresh_token"] = "refresh-1"
            return httpx.Response(200, json=body)
        if path == "/v1/subscriptions" and req.method == "POST":
            return httpx.Response(201, json={"subscriptionId": "sub-1"})
        if path == "/v1/subscriptions/sub-1" and req.method == "GET":
            sel = [{"accountId": "acc-1"}] if self.consent else []
            return httpx.Response(200, json={"subscriptionId": "sub-1", "status": "CREATED", "description": "d",
                                             "selectedAccounts": sel, "accounts": {"balance": True},
                                             "payments": {"limit": 1}, "expirationDate": "2027-01-01"})
        if path == "/v1/subscriptions/sub-1" and req.method == "PATCH":
            body = json.loads(req.content)
            assert set(body) == {"accounts", "payments"}     # minimal body, as in the team guide
            return httpx.Response(200, json={"status": "ACTV"})
        if self.down:
            return httpx.Response(503, json={"error": "maintenance"})
        if self.reject_data:
            return httpx.Response(401, json={"error": "invalid_token"})
        if self.quota:
            return httpx.Response(429, json={"error": "too_many_requests"})
        if path == "/v1/accounts":
            return httpx.Response(200, json=[{"accountId": "acc-1", "access_token": "leak-me", "currency": "EUR"}])
        if path.endswith("/balance"):
            return httpx.Response(200, json=[{"balanceType": "CLBD", "amount": "100.00"}])
        if path.endswith("/statement"):
            return httpx.Response(200, json=STATEMENT)
        return httpx.Response(404, json={})


@pytest.fixture
def env(tmp_path):
    bank, clock = FakeBank(), FakeClock()
    settings = Settings(state_dir=tmp_path / "state", replay_dir=tmp_path / "replay", root=ROOT,
                        boc_client_id="test-client-id", boc_client_secret=SECRET, boc_api_base=BASE,
                        boc_token_url=f"{BASE}/oauth2/token", boc_authorize_url=f"{BASE}/oauth2/authorize",
                        boc_redirect_uri="http://localhost:8000/boc/callback")
    http = httpx.Client(transport=httpx.MockTransport(bank))
    log = ApiLog(clock)
    boc = BocSandboxAIS(http, settings, clock, log, Recorder(settings.replay_dir))
    return bank, clock, settings, log, boc


def run_setup(env):
    bank, clock, settings, log, boc = env
    printed: list[str] = []

    def ask(_):
        url = next(x for x in printed if "oauth2/authorize" in x)
        assert "state" not in parse_qs(urlparse(url).query)     # the sandbox answers error=badstate to it
        return "http://localhost:8000/boc/callback?code=the-code"

    setup(settings, ask=ask, out=printed.append, http=boc.http, clock=clock)
    return printed


def test_full_flow_and_headers(env):
    bank, clock, settings, log, boc = env
    printed = run_setup(env)
    assert any("Done" in x for x in printed)
    path = settings.state_dir / "boc_session.json"
    if os.name == "posix":                         # POSIX permission bits do not exist on Windows
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    sub_calls = [c for c in bank.calls if c.url.path.endswith("/subscriptions/sub-1")]
    assert [c.method for c in sub_calls] == ["GET", "PATCH"]
    create = next(c for c in bank.calls if c.url.path.endswith("/subscriptions") and c.method == "POST")
    assert sub_calls[0].headers["authorization"] == create.headers["authorization"]      # GET: app token
    assert sub_calls[1].headers["authorization"] != create.headers["authorization"]      # PATCH: user token
    code_calls = [c for c in bank.calls if c.url.path.endswith("/token") and b"grant_type=authorization_code" in c.content]
    assert code_calls and all(b"redirect_uri=http%3A%2F%2Flocalhost%3A8000%2Fboc%2Fcallback" in c.content for c in code_calls)
    assert boc.accounts().origin == "LIVE"
    st = boc.statement()
    assert st.origin == "LIVE" and st.used_in_decision is False
    data_calls = [c for c in bank.calls if c.url.path.endswith(("/accounts", "/statement"))]
    assert data_calls
    for c in data_calls:
        assert c.headers["journeyId"] and c.headers["timeStamp"].isdigit()
        assert c.headers["subscriptionId"] == "sub-1" and c.headers["authorization"].startswith("Bearer ")
    q = parse_qs(data_calls[-1].url.query.decode())
    assert q["maxCount"] == ["100"] and "startDate" in q and "endDate" in q
    assert {e["origin"] for e in log.recent(200)} == {"LIVE"}


def test_redirect_with_error_or_without_code_is_a_clear_error():
    from guard.sources.boc_ais import _code_from_input
    with pytest.raises(BocError, match="error=badstate"):
        _code_from_input("http://localhost:8000/boc/callback?state=x&error=badstate")
    with pytest.raises(BocError, match="no code="):
        _code_from_input("http://localhost:8000/boc/callback?foo=bar")
    assert _code_from_input("http://localhost:8000/boc/callback?code=abc") == "abc"
    assert _code_from_input("  abc  ") == "abc"
    with pytest.raises(BocError, match="state mismatch"):
        _code_from_input("http://x/?code=abc&state=other", expected_state="mine")


def test_subscription_answers_as_one_element_lists_are_accepted(env):
    """The real sandbox returns subscriptions wrapped in a list."""
    bank = env[0]
    original = bank.__call__

    def wrapped(req):
        resp = original(req)
        if "/v1/subscriptions" in req.url.path and resp.status_code in (200, 201):
            return httpx.Response(resp.status_code, json=[resp.json()])
        return resp

    env[4].http = httpx.Client(transport=httpx.MockTransport(wrapped))
    printed = []
    setup(env[2], ask=lambda _: "http://localhost:8000/boc/callback?code=the-code", out=printed.append,
          http=env[4].http, clock=env[1])
    assert any("Done" in x for x in printed)


def test_missing_consent_is_reported(env):
    env[0].consent = False
    with pytest.raises(BocError, match="consent"):
        run_setup(env)


def test_app_token_is_refreshed_before_expiry(env):
    bank, clock, _, _, boc = env
    first = boc.app_token()
    assert boc.app_token() == first and bank.tokens == 1
    clock.advance(3600 - 4 * 60)          # inside the 5-minute margin
    second = boc.app_token()
    assert second != first and bank.tokens == 2


def test_expired_app_token_refreshes_and_401_after_refresh_fails(env):
    bank, clock, settings, log, boc = env
    run_setup(env)
    before = sum(b"grant_type=client_credentials" in c.content for c in bank.calls if c.url.path.endswith("/token"))
    clock.advance(3600)
    assert boc.accounts().origin == "LIVE"
    after = sum(b"grant_type=client_credentials" in c.content for c in bank.calls if c.url.path.endswith("/token"))
    assert after == before + 1                                  # data calls ride on a fresh app token
    bank.reject_data = True
    res = boc.accounts()           # refused: the recording answers, the reason is kept
    assert res.origin == "REPLAY" and "unauthorized after token refresh" in res.fallback_reason
    assert [(e["status"], e["origin"]) for e in log.recent(3)][:2] == [(200, "REPLAY"), (401, "LIVE")]


def test_5xx_falls_back_to_replay_then_fixture(env):
    bank, clock, settings, log, boc = env
    run_setup(env)
    boc.accounts(); boc.statement()                    # records real-shaped responses
    bank.down = True
    assert boc.accounts().origin == "REPLAY"
    st = boc.statement(force=True)
    assert st.origin == "REPLAY" and len(st.rows) == 3
    assert log.recent(1)[0]["origin"] == "REPLAY"
    next(settings.replay_dir.rglob("statement.json")).unlink()
    st = boc.statement(force=True)
    assert st.origin == "FIXTURE" and st.rows and st.used_in_decision is False
    assert log.recent(1)[0]["origin"] == "FIXTURE"


def test_timeout_and_no_session_fall_back(env):
    bank, clock, settings, log, boc = env
    assert boc.accounts().origin == "FIXTURE"          # never set up
    run_setup(env)
    assert boc.accounts().origin == "LIVE"             # recorded
    def boom(request):
        raise httpx.ConnectTimeout("timeout")
    boc.http = httpx.Client(transport=httpx.MockTransport(boom))
    assert boc.accounts().origin == "REPLAY"
    assert log.recent(2)[1]["status"] == 0


def test_no_secrets_in_recordings_or_feed(env):
    bank, clock, settings, log, boc = env
    run_setup(env)
    boc.accounts(); boc.balance(); boc.statement()
    blob = " ".join(p.read_text() for p in settings.replay_dir.rglob("*.json"))
    blob += json.dumps(log.recent(200))
    for leak in (SECRET, "leak-me", "tok-1", "refresh-1", "the-code", "test-client-id"):
        assert leak not in blob, leak
    assert "***" in next(settings.replay_dir.rglob("accounts.json")).read_text()
    assert SECRET not in repr(settings)


def test_error_messages_hide_secrets(env):
    bank, clock, settings, log, boc = env
    boc.http = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(400, json={"error": "bad", "client_secret": SECRET})))
    with pytest.raises(BocError) as e:
        boc.app_token()
    assert SECRET not in str(e.value)


def test_statement_parsing_tolerates_missing_fields():
    rows = statement_rows(STATEMENT)
    assert rows[0] == {"date": "2026-11-05", "amount": rows[0]["amount"], "currency": "EUR",
                       "reference": "Invoice 17", "direction": "DEBIT", "source": "BoC sandbox"}
    assert str(rows[0]["amount"]) == "12.50"
    assert rows[1]["date"] == "2026-11-07" and rows[1]["direction"] is None and rows[1]["reference"] == ""
    assert rows[2]["amount"] is None and rows[2]["date"] is None
    assert parse_date("31/12/2026") == "2026-12-31" and parse_date("2026-12-31") is None


# ---------------------------------------------------------------- quota: cache and refusals

def _data_calls(bank, suffix):
    return sum(1 for c in bank.calls if c.url.path.endswith(suffix))


def test_new_consent_invalidates_statement_fallback_cache(env):
    bank, _, _, _, boc = env
    assert boc.statement().origin == "FIXTURE"
    assert boc.statement().cached
    run_setup(env)
    result = boc.statement()
    assert result.origin == "LIVE" and not result.cached
    assert _data_calls(bank, "/statement") == 1


def test_statement_is_cached_for_ten_minutes_and_the_account_id_for_good(env):
    bank, clock, settings, log, boc = env
    run_setup(env)
    first = boc.statement()
    assert first.origin == "LIVE" and not first.cached
    accounts, statements = _data_calls(bank, "/v1/accounts"), _data_calls(bank, "/statement")
    clock.advance(settings.boc_statement_cache_s - 1)
    again = boc.statement()
    assert again.cached and again.origin == "LIVE" and again.fetched_at == first.fetched_at
    assert again.rows == first.rows
    assert (_data_calls(bank, "/v1/accounts"), _data_calls(bank, "/statement")) == (accounts, statements)
    clock.advance(1)
    fresh = boc.statement()
    assert not fresh.cached and fresh.fetched_at == clock.now()
    # one more statement read, and no new accounts read: the account id is kept
    assert (_data_calls(bank, "/v1/accounts"), _data_calls(bank, "/statement")) == (accounts, statements + 1)


def test_quota_refusal_serves_the_recording_and_is_not_retried_within_the_ttl(env):
    bank, clock, settings, log, boc = env
    run_setup(env)
    boc.statement()                                     # LIVE, recorded
    clock.advance(settings.boc_statement_cache_s)
    bank.quota = True
    st = boc.statement()
    assert st.origin == "REPLAY" and len(st.rows) == 3 and "429" in st.fallback_reason
    assert [(e["status"], e["origin"]) for e in log.recent(2)] == [(200, "REPLAY"), (429, "LIVE")]
    tries = _data_calls(bank, "/statement")
    clock.advance(60)
    assert boc.statement().cached and _data_calls(bank, "/statement") == tries   # the quota is not burned again
def test_bank_rate_limit_falls_back_to_replay_and_remembers_the_account(env):
    bank, clock, settings, log, boc = env
    run_setup(env)
    assert boc.statement().origin == "LIVE"
    assert boc.load_session()["account_id"] == "acc-1"            # kept: no account-list call needed next time
    calls_before = sum(c.url.path == "/psd2/v1/accounts" for c in bank.calls)
    boc.statement()
    assert sum(c.url.path == "/psd2/v1/accounts" for c in bank.calls) == calls_before

    original = bank.__call__

    def limited(req):
        if "/v1/accounts" in req.url.path:
            return httpx.Response(400, json={"error": {"additionalDetails": [
                {"errorCode": "037", "description": "The subscriptionId has reached the max number of requests on API GET"}]}})
        return original(req)

    boc.http = httpx.Client(transport=httpx.MockTransport(limited))
    clock.advance(settings.boc_statement_cache_s)     # past the statement cache
    st = boc.statement()
    assert st.origin == "REPLAY" and len(st.rows) == 3             # served from the recording, no error


def test_replay_is_bound_to_consent_and_account(env):
    bank, _, settings, _, boc = env
    run_setup(env)
    assert boc.statement("acc-1").origin == "LIVE"
    bank.down = True
    assert boc.statement("acc-1", force=True).origin == "REPLAY"
    assert boc.statement("acc-2", force=True).origin == "FIXTURE"
    boc.save_session({"subscription_id": "another-consent"})
    assert boc.statement("acc-1").origin == "FIXTURE"
    assert not (settings.replay_dir / "BoC").exists()
