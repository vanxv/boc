"""Bank of Cyprus sandbox, PSD2 Account Information (AIS).

Flow (developer.bankofcyprus.com, "How to test our APIs"):
  1. app token (client_credentials)      2. POST /v1/subscriptions
  3. human consent in the browser        4. user token (authorization_code)
  5. GET + PATCH the subscription -> ACTV   6. accounts, balance, statement

Data chain per call: LIVE -> REPLAY (sanitized recording of a real response) -> FIXTURE.
Every attempt goes to the call feed with its origin. A refusal by the bank (4xx, e.g. the daily quota)
is served from the recording too: the statement is display only, so an old answer beats an error.

Quota: PSD2 lets a TPP read account data without the user present about 4 times a day. The statement
is therefore cached for BOC_STATEMENT_CACHE_S (10 min) whatever its origin, and the account id is
resolved once per process: page reloads and the reconciliation view spend no extra bank calls.

IMPORTANT: the statement is for DISPLAY ONLY. A statement row has no recipient IBAN, so it cannot
be a reference for payment details. The Herkos decision is still built on the synthetic payment
history (data/fixtures/payments_history.json); `Statement.used_in_decision` is always False.

Setup (steps 1-5):  .venv/bin/python -m guard.sources.boc_ais setup
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from ..apilog import ApiLog
from ..clock import Clock, SystemClock
from ..money import D
from ..recorder import Recorder, sanitize
from ..settings import Settings, load_settings

SERVICE = "BoC"
REFRESH_MARGIN = timedelta(minutes=5)     # refresh the app token this long before it expires
SESSION_FILE = "boc_session.json"
DEFAULT_TTL_S = 3600
DEFAULT_ACCOUNTS = {"transactionHistory": True, "balance": True, "details": True, "checkFundsAvailability": True}
DEFAULT_PAYMENTS = {"limit": 99999999, "currency": "EUR", "amount": 999999999}


class BocError(Exception):
    """A definitive failure (bad credentials, rejected request). Messages never contain secrets."""


class _Unavailable(Exception):
    """5xx, timeout, no network or no session: the caller falls back to REPLAY / FIXTURE."""


@dataclass
class Statement:
    rows: list[dict]
    origin: str                       # LIVE | REPLAY | FIXTURE
    used_in_decision: bool = False    # display only, see module docstring
    fetched_at: datetime | None = None
    cached: bool = False              # served from the in-process cache, no bank call made
    fallback_reason: str | None = None   # why LIVE was not used (outage, refusal, not set up)


@dataclass
class Result:
    data: object
    origin: str
    fallback_reason: str | None = None


def _object(body) -> dict:
    """The sandbox returns subscriptions as a one-element list; the docs show a bare object. Accept both."""
    if isinstance(body, list):
        return body[0] if body and isinstance(body[0], dict) else {}
    return body if isinstance(body, dict) else {}


def make_client() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(10.0, connect=3.0))


# ---------------------------------------------------------------- parsing

def parse_date(value: str | None) -> str | None:
    """dd/mm/yyyy -> ISO. Missing or malformed -> None (not an error)."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%d/%m/%Y").date().isoformat()
    except ValueError:
        return None


def parse_amount(value) -> Decimal | None:
    if value is None:
        return None
    try:
        return D(value)
    except (InvalidOperation, ValueError):
        return None


def statement_rows(body: dict) -> list[dict]:
    """Statement response -> payments_history-like rows. Absent fields are None, never errors."""
    rows = []
    for t in (body or {}).get("transaction") or []:
        amt = t.get("transactionAmount") or {}
        rows.append({
            "date": parse_date(t.get("postingDate")) or parse_date(t.get("valueDate")),
            "amount": parse_amount(amt.get("amount")),
            "currency": amt.get("currency"),
            "reference": t.get("description") or "",
            "direction": t.get("dcInd"),
            "source": "BoC sandbox",
        })
    return rows


# ---------------------------------------------------------------- client

class BocSandboxAIS:
    def __init__(self, http: httpx.Client, settings: Settings, clock: Clock | None = None,
                 apilog: ApiLog | None = None, recorder: Recorder | None = None) -> None:
        self.http, self.cfg = http, settings
        self.clock = clock or SystemClock()
        self.apilog, self.recorder = apilog, recorder
        self.session_path = Path(settings.state_dir) / SESSION_FILE
        self._subscription_id: str | None = None
        self._account_id: str | None = None                       # resolved once per process
        self._statements: dict[str, Statement] = {}               # account id -> last statement

    # ---- session file (0600, never logged)
    def load_session(self) -> dict:
        try:
            return json.loads(self.session_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def save_session(self, session: dict) -> None:
        self.session_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.session_path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(session, f)
        os.replace(tmp, self.session_path)

    # ---- low-level send with feed entry
    def _send(self, method: str, template: str, path: str, *, headers=None, params=None, data=None,
              json_body=None) -> httpx.Response:
        start = self.clock.now()
        try:
            resp = self.http.request(method, self.cfg.boc_api_base + path if path.startswith("/") else path,
                                     headers=headers, params=params, data=data, json=json_body)
        except httpx.HTTPError as exc:
            self._log(method, template, 0, start, "LIVE")
            raise _Unavailable(type(exc).__name__) from exc
        self._log(method, template, resp.status_code, start, "LIVE")
        return resp

    def _log(self, method: str, template: str, status: int, start: datetime, origin: str) -> None:
        if self.apilog:
            ms = int((self.clock.now() - start).total_seconds() * 1000)
            self.apilog.log_call(SERVICE, method, template, status, ms, origin)

    @staticmethod
    def _fail(resp: httpx.Response, what: str) -> BocError:
        try:
            body = json.dumps(sanitize(resp.json()))
        except ValueError:
            body = "<non-JSON body>"
        return BocError(f"{what}: HTTP {resp.status_code} {body[:300]}")

    # ---- tokens
    def _token_request(self, grant: dict, template: str) -> dict:
        form = {"client_id": self.cfg.boc_client_id, "client_secret": self.cfg.boc_client_secret, **grant}
        resp = self._send("POST", template, self.cfg.boc_token_url, data=form)
        if resp.status_code >= 500:
            raise _Unavailable(f"token endpoint {resp.status_code}")
        if resp.status_code != 200:
            raise self._fail(resp, "token request rejected")
        body = resp.json()
        ttl = int(body.get("expires_in") or DEFAULT_TTL_S)
        return {"token": body["access_token"], "refresh_token": body.get("refresh_token"),
                "expires_at": (self.clock.now() + timedelta(seconds=ttl)).isoformat()}

    def _fresh(self, tok: dict | None) -> bool:
        return bool(tok) and self.clock.now() < datetime.fromisoformat(tok["expires_at"]) - REFRESH_MARGIN

    def app_token(self, force: bool = False) -> str:
        session = self.load_session()
        if not force and self._fresh(session.get("app")):
            return session["app"]["token"]
        tok = self._token_request({"grant_type": "client_credentials", "scope": self.cfg.boc_scope_app}, "/oauth2/token")
        session["app"] = tok
        self.save_session(session)
        return tok["token"]

    def user_token(self, force: bool = False) -> str:
        session = self.load_session()
        user = session.get("user")
        if not user:
            raise _Unavailable("no user session: run setup")
        if not force and self._fresh(user):
            return user["token"]
        if not user.get("refresh_token"):
            raise BocError("user session expired: run setup again")
        tok = self._token_request({"grant_type": "refresh_token", "refresh_token": user["refresh_token"],
                                   "scope": self.cfg.boc_scope_user}, "/oauth2/token")
        tok["refresh_token"] = tok["refresh_token"] or user["refresh_token"]
        session["user"] = tok
        self.save_session(session)
        return tok["token"]

    def _headers(self, token: str, subscription_id: str | None = None) -> dict:
        h = {"Authorization": f"Bearer {token}", "journeyId": str(uuid.uuid4()),
             "timeStamp": str(int(self.clock.now().timestamp())), "Accept": "application/json"}
        if subscription_id:
            h["subscriptionId"] = subscription_id
        return h

    # ---- subscription (setup)
    def create_subscription(self) -> str:
        body = {"accounts": {"transactionHistory": True, "balance": True, "details": True,
                             "checkFundsAvailability": True},
                "payments": {"limit": 99999999, "currency": "EUR", "amount": 999999999}}  # values from the bank docs
        resp = self._send("POST", "/v1/subscriptions", "/v1/subscriptions",
                          headers=self._headers(self.app_token()), json_body=body)
        if resp.status_code == 401:
            resp = self._send("POST", "/v1/subscriptions", "/v1/subscriptions",
                              headers=self._headers(self.app_token(force=True)), json_body=body)
        if resp.status_code not in (200, 201):
            raise self._fail(resp, "create subscription")
        sid = _object(resp.json()).get("subscriptionId")
        if not sid:
            raise BocError("create subscription: no subscriptionId in the response")
        session = self.load_session()
        if session.get("subscription_id") != sid:
            self._account_id = None
            session.pop("account_id", None)
        session["subscription_id"] = sid
        self.save_session(session)
        return sid

    def authorize_url(self, subscription_id: str, state: str | None = None) -> str:
        """`state` is optional: the BoC sandbox rejects it (redirects back with error=badstate)."""
        q = {"response_type": "code", "redirect_uri": self.cfg.boc_redirect_uri, "scope": self.cfg.boc_scope_user,
             "client_id": self.cfg.boc_client_id, "subscriptionid": subscription_id}
        if state:
            q["state"] = state
        # Same shape as in the bank's docs and the team guide: redirect_uri is NOT percent-encoded.
        return f"{self.cfg.boc_authorize_url}?" + "&".join(f"{k}={v}" for k, v in q.items())

    def exchange_code(self, code: str) -> None:
        # redirect_uri must equal the app's registered OAuth Redirect URL exactly (team guide, step 5).
        tok = self._token_request({"grant_type": "authorization_code", "code": code,
                                   "redirect_uri": self.cfg.boc_redirect_uri,
                                   "scope": self.cfg.boc_scope_user}, "/oauth2/token")
        session = self.load_session()
        session["user"] = tok
        self.save_session(session)

    def activate_subscription(self) -> None:
        session = self.load_session()
        sid = session["subscription_id"]
        path = f"/v1/subscriptions/{sid}"
        tpl = "/v1/subscriptions/{subscriptionId}"
        # Token use as in the bank's own Postman samples (Sandbox samples.zip): GET subscription takes the
        # app token, PATCH (activation) takes the user token from the consent code exchange.
        got = self._send("GET", tpl, path, headers=self._headers(self.app_token()))
        if got.status_code == 401:
            got = self._send("GET", tpl, path, headers=self._headers(self.app_token(force=True)))
        if got.status_code != 200:
            raise self._fail(got, "get subscription")
        cur = _object(got.json())
        selected = cur.get("selectedAccounts")
        if not selected:
            raise BocError("get subscription: no selectedAccounts, consent was not completed")
        # Minimal body that worked for other teams: the requested functions and payment limits, nothing else.
        patch = {"accounts": cur.get("accounts") or DEFAULT_ACCOUNTS, "payments": cur.get("payments") or DEFAULT_PAYMENTS}
        done = self._send("PATCH", tpl, path, headers=self._headers(self.user_token()), json_body=patch)
        if done.status_code not in (200, 201) or _object(done.json()).get("status") != "ACTV":
            raise self._fail(done, "activate subscription (expected status ACTV)")

    # ---- data with the LIVE -> REPLAY -> FIXTURE chain
    def _live(self, template: str, path: str, params: dict | None) -> object:
        sid = self.load_session().get("subscription_id")
        if not sid:
            raise _Unavailable("not set up")
        for attempt in (0, 1):    # Accounts, balance and statement use the APP token plus the subscriptionId header
            token = self.app_token(force=attempt == 1)
            resp = self._send("GET", template, path, headers=self._headers(token, sid), params=params)
            if resp.status_code != 401:
                break
        if resp.status_code == 401:
            raise BocError("unauthorized after token refresh")
        if resp.status_code >= 500:
            raise _Unavailable(f"HTTP {resp.status_code}")
        if resp.status_code == 400 and "max number of requests" in resp.text:
            # PSD2 daily quota for calls made without the user present (errorCode 037): not a failure of ours.
            raise _Unavailable("rate limited by the bank")
        if resp.status_code != 200:
            raise self._fail(resp, template)
        try:
            body = resp.json()
        except ValueError as exc:
            raise _Unavailable("unreadable bank response") from exc
        if not isinstance(body, (dict, list)) or (template.endswith("/statement") and not isinstance(body, dict)):
            raise _Unavailable("unexpected bank response format")
        return body

    def _chain(self, key: str, template: str, path: str, params: dict | None, fixture) -> Result:
        recorder = self.recorder
        sid = self.load_session().get("subscription_id")
        if recorder and sid:
            scope = json.dumps([self.cfg.boc_api_base, self.cfg.boc_client_id, sid, path])
            directory = hashlib.sha256(scope.encode()).hexdigest()
            recorder = Recorder(recorder.base_dir / "local" / directory)
        elif self.cfg.mode != "demo":
            recorder = None
        try:
            body = self._live(template, path, params)
            if recorder and sid:
                recorder.record(SERVICE, key, body)
            return Result(body, "LIVE")
        except (_Unavailable, BocError) as exc:   # outage or refusal (quota, consent): the recording answers
            reason = str(exc)[:200]
        replay = recorder.load(SERVICE, key) if recorder else None
        origin, data = ("REPLAY", replay) if replay is not None else ("FIXTURE", fixture())
        if self.apilog:
            self.apilog.log_call(SERVICE, "GET", template, 200, 0, origin)
        return Result(data, origin, reason)

    def accounts(self) -> Result:
        return self._chain("accounts", "/v1/accounts", "/v1/accounts", None,
                           lambda: [{"accountId": "FIXTURE-1", "currency": "EUR"}])

    def _sync_subscription_cache(self) -> None:
        subscription_id = self.load_session().get("subscription_id")
        if subscription_id != self._subscription_id:
            self._subscription_id = subscription_id
            self._account_id = None
            self._statements.clear()

    def _first_account(self) -> str:
        """The account id is remembered in the process and in the session: the sandbox allows only a few
        account-list calls a day."""
        self._sync_subscription_cache()
        if self._account_id:
            return self._account_id
        session = self.load_session()
        if session.get("account_id"):
            self._account_id = session["account_id"]
            return self._account_id
        res = self.accounts()
        data = res.data
        items = data if isinstance(data, list) else (data or {}).get("accounts", [])
        aid = items[0]["accountId"] if items else "FIXTURE-1"
        if res.origin == "LIVE" and items:
            self._account_id = aid
            session = self.load_session()
            session["account_id"] = aid
            self.save_session(session)
        return aid

    def balance(self, account_id: str | None = None) -> Result:
        aid = account_id or self._first_account()
        return self._chain("balance", "/v1/accounts/{accountId}/balance", f"/v1/accounts/{aid}/balance", None,
                           lambda: [])

    def statement(self, account_id: str | None = None, force: bool = False) -> Statement:
        """The account statement, at most one bank call per BOC_STATEMENT_CACHE_S per account."""
        self._sync_subscription_cache()
        key = account_id or self._account_id or ""
        hit = self._statements.get(key)
        ttl = timedelta(seconds=self.cfg.boc_statement_cache_s)
        if hit and not force and hit.fetched_at and self.clock.now() - hit.fetched_at < ttl:
            return Statement(hit.rows, hit.origin, hit.used_in_decision, hit.fetched_at, True, hit.fallback_reason)
        st = self._fetch_statement(account_id)
        self._statements[account_id or self._account_id or ""] = st   # keyed by the resolved account
        return st

    def _fetch_statement(self, account_id: str | None) -> Statement:
        aid = account_id or self._first_account()
        end = self.clock.now().date()
        start = end - timedelta(days=self.cfg.boc_statement_days)
        params = {"startDate": start.strftime("%d/%m/%Y"), "endDate": end.strftime("%d/%m/%Y"),
                  "maxCount": self.cfg.boc_statement_max_count}
        res = self._chain("statement", "/v1/accounts/{accountId}/statement", f"/v1/accounts/{aid}/statement",
                          params, self._fixture_statement)
        now = self.clock.now()
        if res.origin == "FIXTURE":
            return Statement(res.data, "FIXTURE", fetched_at=now, fallback_reason=res.fallback_reason)
        return Statement(statement_rows(res.data), res.origin, fetched_at=now, fallback_reason=res.fallback_reason)

    def _fixture_statement(self) -> list[dict]:
        f = Path(self.cfg.root) / "data" / "fixtures" / "payments_history.json"
        rows = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else []
        return [{"date": r["date"], "amount": D(r["amount"]), "currency": r.get("currency"),
                 "reference": r.get("reference", ""), "direction": "DEBIT", "source": "BoC statement (synthetic)"}
                for r in rows]


# ---------------------------------------------------------------- CLI

def _code_from_input(text: str, expected_state: str | None = None) -> str:
    """Accept the whole redirect URL or just the code. Verify `state` only if we sent one."""
    text = text.strip()
    if "=" not in text:
        return text
    q = parse_qs(urlparse(text).query)
    if q.get("error"):
        raise BocError(f"the bank redirected with error={q['error'][0]}, no authorization code was issued; "
                       "run setup again")
    if "code" not in q:
        raise BocError("the pasted address has no code= parameter; paste the full address of the redirect page")
    got = (q.get("state") or [None])[0]
    if expected_state and got is not None and not secrets.compare_digest(got, expected_state):
        raise BocError("state mismatch: the redirect does not belong to this setup run")
    return q["code"][0]


def capture_redirect(redirect_uri: str, timeout: float = 600.0) -> str | None:
    """Listen on the redirect URI's host:port and return the first request's full address, so the one-time
    code is not lost while the console waits at a prompt. None if the port is busy or nothing arrives."""
    import http.server
    u = urlparse(redirect_uri)
    got: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if urlparse(self.path).path != u.path:
                self.send_response(404)
                self.end_headers()
                return
            got.append(f"{u.scheme}://{u.netloc}{self.path}")
            body = b"<!doctype html><meta charset=utf-8><body>Consent received. You can close this tab."
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    try:
        srv = http.server.HTTPServer((u.hostname or "localhost", u.port or 80), Handler)
    except OSError:
        return None
    srv.timeout = 1.0
    deadline = time.monotonic() + timeout
    try:
        while not got and time.monotonic() < deadline:
            srv.handle_request()
    finally:
        srv.server_close()
    return got[0] if got else None


def setup(settings: Settings | None = None, ask=input, out=print, http: httpx.Client | None = None,
          clock: Clock | None = None, capture=None) -> None:
    settings = settings or load_settings()
    if not (settings.boc_client_id and settings.boc_client_secret):
        raise BocError("BOC_CLIENT_ID / BOC_CLIENT_SECRET are not set in .env")
    clock = clock or SystemClock()
    client = http or make_client()
    try:
        boc = BocSandboxAIS(client, settings, clock, ApiLog(clock), Recorder(settings.replay_dir))
        out("1-2. app token and subscription ...")
        sid = boc.create_subscription()
        out("3. Open this URL, sign in with the sandbox test user, tick an account and give consent:")
        out(boc.authorize_url(sid))
        landed = None
        if capture:
            out("Waiting for the redirect to " + settings.boc_redirect_uri + " (stop the Herkos server on that port first) ...")
            landed = capture(settings.boc_redirect_uri)
        if landed is None:
            out("Then paste the full address of the page you land on (it contains code=...):")
            landed = ask("> ")
        boc.exchange_code(_code_from_input(landed))
        out("5. activating the subscription ...")
        boc.activate_subscription()
        out("6. checking accounts ...")
        res = boc.accounts()
        out(f"Done. Accounts source: {res.origin}. Session saved to {boc.session_path} (mode 0600).")
    finally:
        if http is None:
            client.close()


def main(argv: list[str]) -> int:
    if argv[1:] != ["setup"]:
        print("usage: python -m guard.sources.boc_ais setup", file=sys.stderr)
        return 2
    try:
        setup(capture=capture_redirect)
    except (BocError, _Unavailable) as exc:
        print(f"BoC setup failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
