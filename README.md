# Jinius Guard

**A second check before a Cypriot micro-business pays its suppliers.** Guard looks at the day's
invoices — from Jinius and from PDFs that arrive by email — and stops the ones whose payment details
do not match what the business has paid before, invoices that arrive twice and forged PDFs. The owner
sees one line of explanation per invoice and confirms the whole batch; the prototype builds a Jinius Remittance instruction and simulates its execution.

Built for the Bank of Cyprus Fintech Hackathon 7.0 (Nicosia, 27–29 November 2026).

- **Green** — no signals: goes into the batch.
- **Yellow** — new bank details, a new supplier, no verified IBAN: call the supplier on a number from
  Jinius, not from the email, then "Confirmed by phone".
- **Red** — duplicate, IBAN seen at other clients, edited PDF: stopped before payment.

Guard is a layer on top of the bank's Verification of Payee, not a replacement: VoP compares the
name, Guard compares the details with this business's own payment history.

## Run the demo

Needs Python 3 and Node.js 20+.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env          # optional: BoC sandbox and Jinius credentials
scripts/demo.sh               # builds the web app, resets the demo day, serves http://localhost:8000
```

Without any credentials everything still runs: the bank statement falls back to a recorded response
and Jinius to its documented-format stub. `SKIP_WEB=1 scripts/demo.sh` starts the API only.

**Pitch scenario** (Andreas, a 6-person food distributor in Nicosia; 12 invoices: 8 green, 2 yellow, 2 red):

1. The forged Kyriakou Fresh Dairy PDF — new Lithuanian IBAN, edited payment block, IBAN seen at
   other clients — is red. "Don't pay".
2. The second copy of Limassol Bakery LBS/2026/324 is red as a duplicate. "Don't pay": *Stopped today €2,258*.
3. Troodos Spring Water moved to Hellenic Bank: yellow until confirmed by phone, then green.
4. "Pay ready invoices": the Jinius invoices go out as one remittance file; the status follows Jinius
   (*checking the file* → *waiting for your approval in 1bank* → *executed*).
5. Demo controls → timeout simulation: the payment outcome becomes *unknown* and is never resent
   automatically. Demo controls → reset.

## Integrations and where the data comes from

Every external call is shown in the dashboard's activity feed with its origin, so nothing simulated
is presented as live.

| What | API | Origin in the demo |
|---|---|---|
| Account and statement | Bank of Cyprus PSD2 AIS sandbox: `oauth2/token`, `subscriptions`, `accounts`, `statement` | **LIVE**, else **REPLAY** (sanitized recording of a real sandbox response), else FIXTURE |
| Payable invoices | Jinius `GET /v3/invoices/payable` (OAuth client credentials) | **LIVE** call to the Jinius Integration Environment with `JINIUS_CLIENT_ID` / `JINIUS_CLIENT_SECRET`. Our test environment has no invoices yet (only a supplier can issue them), so in demo mode an empty answer falls back to a **MOCK** stub in the format of the Jinius API Technical Guide; the feed shows both |
| Payment | Jinius Remittance `POST /v3/remittances`, `GET /v3/remittances/{processingId}` | **MOCK** — the remittance file (JSON or pain.001.001.03) is built exactly as the guide describes; a simulated channel walks the Jinius statuses |
| Other clients' payments to the same IBAN | bank-side data | **MOCK** — marked "(MOCK)" in every explanation that uses it |
| Email PDF invoices, payment history | — | FIXTURE (synthetic, see below) |

Notes that matter for the integrations:

- **Jinius invoices carry no IBAN.** Guard identifies the supplier by 2 of 3 tax ids (VAT, TIN,
  company registration number) and pays the IBAN from the verified supplier record — never one taken
  from an invoice. No verified IBAN → yellow.
- Only **Approved** Jinius invoices enter the payment day; partial payments are subtracted; a duplicate
  is the same number in the same issue year, as Jinius defines document uniqueness.
- **Remittance:** one payment per supplier with its invoices, exact Decimal totals, payment
  references unique across files, execution date in Cyprus local time. The same `remittanceAdviceId`
  is resent only after Jinius reports all its payments Failed. A payment with no answer becomes
  *unknown* and needs a human check in 1bank.
- **PSD2 quota:** a TPP may read the account without the user present about four times a day, so the
  statement is cached for 10 minutes and a refusal by the bank is answered from the recording.
- The BoC statement has no payee IBAN, so it is **display and reconciliation only**; the risk decision
  is built on the payment history (synthetic here; in production the bank's own transfer data and past
  Jinius remittance files).

## How the decision is made

Deterministic rules with weights; no AI model takes part in the decision.

| Signal | Points |
|---|---|
| IBAN differs from previous payments to this supplier | 40 |
| The IBAN was seen at several other clients recently (MOCK) | 40 |
| PDF forensics: different font in the IBAN block, covered text, white patch, incremental save, different producer, edited after creation | 15 each, max 30 |
| Different country / different bank / first payment to this IBAN | 20 / 5 / 10 |
| Amount above 1.5 × the supplier's median | 15 |
| Urgency words in the email | 10 |

Green below 20, red from 60. A duplicate is always red. A new IBAN, a supplier without history, a
missing or invalid IBAN and a check that failed to run never give green (fail-closed). Weights are in
[`guard/config.py`](guard/config.py).

## Code

```
guard/
  sources/jinius.py     Jinius invoices: format mapping, supplier matching, live OAuth client, stub
  sources/boc_ais.py    BoC sandbox AIS: consent setup, tokens, LIVE → REPLAY → FIXTURE, statement cache
  signals.py, network.py, pdf_forensics.py, risk.py    the checks and the scoring
  payment.py            what may be paid, ledger, Jinius status handling, unknown outcomes
  remittance_file.py    Jinius remittance advice file (JSON / pain.001.001.03)
  remittance.py         payment channel interface and the simulated Jinius Remittance
  server.py             FastAPI: /api/day, confirm, cancel, pay, batches, log, boc/statement, demo
  state.py              ledger, confirmed IBANs and journal on disk (atomic writes)
  recorder.py, apilog.py  sanitized recordings and the activity feed (IBANs masked, secrets removed)
web/                    React + Vite + Tailwind dashboard
tools/synthetic_data/   generator of all sample data
scripts/demo.sh         one-command demo
```

Tests: `.venv/bin/python -m pytest -q tests` (offline contract and persistence tests). Frontend types:
`cd web && npm run typecheck`.

BoC sandbox consent (once, needs the sandbox test user): `.venv/bin/python -m guard.sources.boc_ais setup`.

## Sample data

All companies, IBANs, amounts and PDFs are synthetic; IBANs pass the ISO 13616 checksum but the
accounts do not exist. `tools/synthetic_data/make_fixtures.py` regenerates `data/fixtures`,
`data/mock` and `data/pdfs` deterministically. `data/replay/BoC` holds sanitized recordings of real
BoC sandbox responses (sandbox test data only, no tokens).

## Built before and during the hackathon

Prepared before the start (tag [`pre-event`](../../tree/pre-event), 27.11.2026): the synthetic data
generator and data, the first version of the risk checks (signals, network signal, PDF forensics,
scoring) and their tests — no API integration and no UI. Everything after that tag was written during
the event: the Jinius and Bank of Cyprus integrations, payments and remittance, persistence, the HTTP
API, the dashboard and the demo tooling. See `git log pre-event..`.

## Mockups

Screens of the demo scenario (served by the web app at `/?screen=email` and `/?screen=vop`):

| Demo email (`?screen=email`) | Payee check (`?screen=vop`) |
|---|---|
| ![Demo email](docs/mockups/email.png) | ![Payee check](docs/mockups/vop.png) |

## License

Code and sample data: [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Independent
prototype; not an official Bank of Cyprus or Jinius application.

## Integration handoff for Windows

The integration branch starts at main `27b2a4c` and fast-forwards to A's `feat/stopped-today` at `5011918`. This includes design polish `e3e1d94`, filter counts `d242bf6`, invoice OAuth `e36b081`, Remittance `1b75b33`, the statement cache `c386a20`, dashboard statement `c647a41` and empty-demo fallback `0509872`. The other candidate, `readme-and-demo-backend` at `f135278`, diverged at `f5d1b00`. Its quota handling, account-id reuse and demo-build behavior are covered by the newer implementation. Its explicit opt-in to the JavaScript mock is used here.

### Update and start

Stop the old Guard server so the two processes cannot diverge on the payment ledger. From the root of A's existing checkout, place the supplied bundle in the parent directory. Use a **new** worktree directory for the commands below. This keeps the old checkout, its local edits and configuration available.

```powershell
git fetch origin
git bundle verify ../live-api-integration.bundle
git fetch ../live-api-integration.bundle refs/heads/feat/live-api-integration:refs/heads/feat/live-api-integration
git worktree add ../boc-integrated feat/live-api-integration
if (Test-Path .env) { Copy-Item -LiteralPath .env -Destination ../boc-integrated/.env }
if (Test-Path data/state) { Copy-Item -LiteralPath data/state -Destination ../boc-integrated/data/state -Recurse }
if (Test-Path data/replay/BoC) { Copy-Item data/replay/BoC/*.json ../boc-integrated/data/replay/BoC/ }
Set-Location ../boc-integrated
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm.cmd --prefix web ci
$env:VITE_USE_MOCK = 'false'
npm.cmd --prefix web run build
.\.venv\Scripts\python.exe -m guard.server
```

Open the local address on the configured `GUARD_PORT` (default 8000). For a token-protected server, open the **exact one-time dashboard link** printed in its console within ten minutes. It establishes an eight-hour HttpOnly browser session on 127.0.0.1. Restarting the server issues a fresh link. Existing API clients can continue sending their Guard bearer token. Keep provider configuration, consent and the ledger in the backend checkout. The Windows launch above preserves the ledger. The separate `demo.sh` launcher resets demonstration state.

For a static demo, build with `$env:VITE_USE_MOCK = 'true'` and serve the resulting `web/dist` from an HTTP origin. Rebuild with `false` before returning to FastAPI. Demo email and VoP screens are illustrative fixtures.

### Backend capability → dashboard support

All `/api/*` routes share the configured authentication gate (401). Invalid request models return 422. Application errors carry `detail.code` and `detail.message`. The dashboard pauses payment actions when the day is stale or unavailable. Each bank section has independent loading, empty and failure states.

| HTTP or backend capability | Input → response, source and exceptional states | Dashboard behavior |
|---|---|---|
| GET /api/day | No arguments → payment date, risk counts, stopped totals by currency, supplier counts, Jinius and channel origins, demo state, invoice list. Settles submitted ledger entries. | Polls the current day every 5 s. Filters and risk cards use the server decision, masked IBAN, source, amount, currency and payment status. |
| POST /api/day/refresh | No body → same day schema. Re-reads the Jinius source and PDF fixtures, reapplies the saved ledger and confirmations. Invoice adapter failures follow the source chain. | **Refresh invoices** updates the snapshot without a demo reset. Stale day responses cannot replace a newer result. |
| POST /api/invoices/{invoice_id}/confirm | Path ID, no body → reassessed invoice. Unknown ID 404. Ineligible risk, absent/invalid IBAN or non-unpaid status 409. | Phone confirmation on a yellow invoice, followed by a fresh risk assessment. |
| POST /api/invoices/{invoice_id}/cancel | Path ID, no body → cancelled invoice. Unknown ID 404. Green or non-unpaid invoice 409. | Owner confirmation, updated table and stopped totals. PDF payments remain manual. |
| POST /api/pay | 1–100 IDs, UUID request_id, optional reviewed revisions → batch_id or null, submitted/unknown/rejected, Jinius stage, channel origin, instruction total, recipients, per-ID rejection reasons. | Review eligible invoices, submit once. Server rechecks risk, identity, currency, amount, revision, supplier and debtor data. Ineligible IDs are shown separately. |
| GET /api/pay/{request_id} | Saved UUID → submission receipt and current submission-stage view. Unknown request 404. A legacy receipt whose source invoice vanished can return 409. | Recover after a lost POST or reload. An explicit retry after missing request reuses the same UUID. |
| GET /api/batches/{batch_id} | Batch ID → submitted/executed/partial/failed/unknown, Jinius stage, unpaid_ids on new partial results. Unknown batch 404. | Poll stages until terminal. Only definitive unpaid IDs from a partial result are released. Unknown outcomes stay held. Missing legacy per-ID results are handled conservatively. |
| GET /api/boc/statement | No arguments → origin, cached, fetched_at, used_in_decision=false, up to 50 date-sorted rows with date, amount, currency, reference, direction and source. BoC errors can return 502. | Cached marker, Cyprus timestamp, amounts in statement currency, expandable list and manual refresh. |
| GET /api/boc/balance | No arguments → origin and balance rows (type, amount, currency) from the first account. 502 on bank error. No account identifiers returned. | Expand **Account balance** on demand. Missing data has an explicit empty state. |
| GET /api/reconciliation | No arguments → statement origin, matched/ambiguous/unmatched counts, unexplained debits and per-invoice matches, dates, ledger statuses and alerts. 502 on bank error. | Expand **Invoice reconciliation**. Updates on invoice status changes and bank refresh. A paid invoice missing from the statement is flagged for review. |
| GET /api/log | No arguments → newest 50 of 200 in-memory events. Each has time, service, method, path template, HTTP status, duration and origin. Transport failures can have status 0. | Integration activity polls every 2 s and groups consecutive identical calls. A failed LIVE call and a successful fallback remain distinct. |
| POST /api/demo/simulate_timeout | Boolean on → simulate_timeout. 403 outside demo mode. | Enable/disable in Demo controls. Current state is restored from the day after reload. |
| POST /api/demo/reset | No body → status=reset. 403 outside demo mode. Clears demo ledger and remittance files, keeps BoC consent, reloads sources. | Explicit confirmation, persistent reset lock and dashboard refresh. Mutation controls are disabled outside demo mode. |
| GET /boc/callback | Bank redirect parameters → static consent instructions. | Browser/CLI setup flow. The dashboard uses the backend session. |
| POST /local-session | Local protected launch only. Single-use X-Guard-Login header from the console link and same-origin request → 204 and HttpOnly cookie. Invalid, expired or reused code → 401. | Automatic exchange on first launch. Provider credentials and Guard API token stay on the backend. |
| GET / and built assets | Static dashboard, or build instructions if web/dist is absent. FastAPI also provides /docs, /redoc and /openapi.json. | Same-origin production entry point. The Vite development server proxies /api to FastAPI. |
| Jinius OAuth and payable invoices | Client credentials, cached token, retry once after 401, pages of Approved documents and outstanding amounts. LIVE → MOCK on unavailable source. Empty LIVE results use MOCK in demo and stay empty in prod. PDFs are FIXTURE. | Day shows selected Jinius source even when there are zero payable Jinius invoices. Activity shows attempted calls. |
| BoC OAuth, subscription and account discovery | CLI setup performs consent and activation. Server handles renewal, account selection, cache and LIVE → REPLAY → FIXTURE. Default statement TTL 600 s. Balance is fetched on demand. | Browser calls Guard only. Statement refresh respects server TTL. Reconciliation cannot change the ledger. |
| Remittance advice, channel and persistence | JSON or pain.001 XML generated server-side. MOCK channel simulates Processing, validation, Submitted, PendingApproval, Paid, rejection, expiry or failure. Before acknowledgement a stuck request can become unknown. Ledger, requests and journal persist on disk. | Displays channel before confirmation, distinguishes instruction total from payment status and labels simulation. Raw remittance files and internal journal are backend-only. |
| Email and payee check demos | Local illustrative content at /?screen=email and /?screen=vop. | Reachable through Demo controls in either build. |

### Verification on A's machine

1. Start with A's existing environment and BoC session. Check that Jinius OAuth succeeds and the feed shows the actual status for each payable-invoice page. Compare invoice number, outstanding amount, currency and supplier mapping with the integration environment. For an empty account, check the documented demo/prod distinction.
2. Read the BoC statement and open the balance once. Compare the source, currency and reference with the authorised sandbox account. Refresh inside the cache interval and check the cached timestamp and feed. Observe quota/consent fallback if it occurs naturally. Renew consent with `python -m guard.sources.boc_ais setup` only when needed.
3. Open the payment review and verify **Simulated Jinius Remittance** even when invoice and bank reads are LIVE. A's `LiveRemittance` is unimplemented. The available execution and timeout scenarios use the simulated channel.
