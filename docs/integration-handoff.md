# Integration handoff (team notes)

Internal notes from the dashboard integration, 29.11.2026. The demo is started with `scripts/demo.sh` (see the README).


The integration branch starts at main `27b2a4c` and fast-forwards to A's `feat/stopped-today` at `5011918`. This includes design polish `e3e1d94`, filter counts `d242bf6`, invoice OAuth `e36b081`, Remittance `1b75b33`, the statement cache `c386a20`, dashboard statement `c647a41` and empty-demo fallback `0509872`. The other candidate, `readme-and-demo-backend` at `f135278`, diverged at `f5d1b00`. Its quota handling, account-id reuse and demo-build behavior are covered by the newer implementation. Its explicit opt-in to the JavaScript mock is used here.

## Update and start

Stop the old Herkos server so the two processes cannot diverge on the payment ledger. From the root of A's existing checkout, place the supplied bundle in the parent directory. Use a **new** worktree directory for the commands below. This keeps the old checkout, its local edits and configuration available.

```powershell
git fetch origin
git bundle verify ../live-api-integration.bundle
git fetch ../live-api-integration.bundle refs/heads/feat/live-api-integration:refs/heads/feat/live-api-integration
git worktree add ../boc-integrated feat/live-api-integration
if (Test-Path .env) { Copy-Item -LiteralPath .env -Destination ../boc-integrated/.env }
if (Test-Path data/state) { Copy-Item -LiteralPath data/state -Destination ../boc-integrated/data/state -Recurse }
# The checkout already contains the shareable demo recordings. Live recordings stay local.
Set-Location ../boc-integrated
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm.cmd --prefix web ci
$env:VITE_USE_MOCK = 'false'
npm.cmd --prefix web run build
.\.venv\Scripts\python.exe -m guard.server
```

Open the local address on the configured `GUARD_PORT` (default 8000). For a token-protected server, open the **exact one-time dashboard link** printed in its console within ten minutes. It establishes an eight-hour HttpOnly browser session on 127.0.0.1. Restarting the server issues a fresh link. Existing API clients can continue sending their Herkos bearer token. Keep provider configuration, consent and the ledger in the backend checkout. The Windows launch above preserves the ledger. The Bash launcher also preserves the ledger. Reset a simulated day explicitly in Demo controls.

For a static demo, build with `$env:VITE_USE_MOCK = 'true'` and serve the resulting `web/dist` from an HTTP origin. Rebuild with `false` before returning to FastAPI. Demo email and VoP screens are illustrative fixtures.

## Backend capability → dashboard support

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
| POST /api/demo/simulate_api | Isolated synthetic round-trip using MockTransport. Demo only. | Demo controls shows five stage results and the number of MOCK calls. Requires a backend. |
| POST /api/demo/reset | No body → status=reset. 403 outside demo mode. Clears demo ledger and remittance files, keeps BoC consent, reloads sources. | Explicit confirmation, persistent reset lock and dashboard refresh. Mutation controls are disabled outside demo mode. |
| GET /boc/callback | Bank redirect parameters → static consent instructions. | Browser/CLI setup flow. The dashboard uses the backend session. |
| POST /local-session | Local protected launch only. Single-use X-Guard-Login header from the console link and same-origin request → 204 and HttpOnly cookie. Invalid, expired or reused code → 401. | Automatic exchange on first launch. Provider credentials and Herkos API token stay on the backend. |
| GET / and built assets | Static dashboard, or build instructions if web/dist is absent. FastAPI also provides /docs, /redoc and /openapi.json. | Same-origin production entry point. The Vite development server proxies /api to FastAPI. |
| Jinius OAuth and payable invoices | Client credentials, cached token, retry once after 401, pages of Approved documents and outstanding amounts. LIVE → MOCK on unavailable source. Empty LIVE results use MOCK in demo and stay empty in prod. PDFs are FIXTURE. | Day shows selected Jinius source even when there are zero payable Jinius invoices. Activity shows attempted calls. |
| BoC OAuth, subscription and account discovery | CLI setup performs consent and activation. Server handles renewal, account selection, cache and LIVE → REPLAY → FIXTURE. Default statement TTL 600 s. Balance is fetched on demand. | Browser calls Herkos only. Statement refresh respects server TTL. Reconciliation cannot change the ledger. |
| Remittance advice, channel and persistence | JSON or pain.001 XML generated server-side. MOCK channel simulates Processing, validation, Submitted, PendingApproval, Paid, rejection, expiry or failure. Before acknowledgement a stuck request can become unknown. Ledger, requests and journal persist on disk. | Displays channel before confirmation, distinguishes instruction total from payment status and labels simulation. Raw remittance files and internal journal are backend-only. |
| Email and payee check demos | Local illustrative content at /?screen=email and /?screen=vop. | Reachable through Demo controls in either build. |

## Verification on A's machine

1. Start with A's existing environment and BoC session. Check that Jinius OAuth succeeds and the feed shows the actual status for each payable-invoice page. Compare invoice number, outstanding amount, currency and supplier mapping with the integration environment. For an empty account, check the documented demo/prod distinction.
2. Read the BoC statement and open the balance once. Compare the source, currency and reference with the authorised sandbox account. Refresh inside the cache interval and check the cached timestamp and feed. Observe quota/consent fallback if it occurs naturally. Renew consent with `python -m guard.sources.boc_ais setup` only when needed.
3. Open the payment review and verify **Simulated Jinius Remittance** even when invoice and bank reads are LIVE. Keep `JINIUS_REMITTANCE=mock` for the demo. The live adapter uploads remittance files and polls individual payment references. It requires LIVE invoices and an explicitly configured debtor account. The timeout control requires the mock channel.
