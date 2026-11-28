# Jinius Guard

A pre-payment check for Cypriot micro-businesses, built for BoC Fintech Hackathon 7.0 (Nicosia, 27–29 Nov 2026).

On payment day Jinius Guard looks at every supplier invoice before it is paid. It stops the payment and sends it for review when the bank details look wrong. Examples: the IBAN differs from the one the owner has always paid, the same IBAN shows up at other bank clients, the PDF was edited, the email asks to "confirm" on a phone number that is not the supplier's, or the invoice has arrived before. The rest it sends as one batch through Jinius Remittance, and the owner confirms each batch.

Guard is a second layer on top of the bank's Verification of Payee, not a replacement for it. Verification of Payee checks the payee's name. Guard checks the details against where the owner has paid before.

- **Who it is for:** firms with fewer than 10 staff and no in-house finance person. The owner pays suppliers once a week. Some invoices come through Jinius, others arrive as PDFs by email, and email is where supplier bank-detail fraud happens.
- **How it decides:** 8 deterministic weighted checks. No ML or LLM takes part in the decision, and every decision is explained in one line.

**Pitch materials:** [pitch deck](docs/pitch-deck.pdf) ([.pptx](docs/pitch-deck.pptx)), [business model canvas](docs/business-model-canvas.pdf) ([.pptx](docs/business-model-canvas.pptx)), [mockups](docs/mockups/).

![Dashboard of the demo payment day](docs/mockups/dashboard.png)

## Quick start

Requirements: Python 3.11+ and Node.js 20+ (Node only for the web UI).

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
scripts/demo.sh            # builds the UI, resets the demo day, serves http://localhost:8000
```

Other ways to run it:

```bash
.venv/bin/python -m guard.run                           # the payment day in the console, no server
.venv/bin/python -m pytest -q tests                     # 175 tests
.venv/bin/python tools/synthetic_data/make_fixtures.py  # regenerate sample data and PDFs
SKIP_WEB=1 scripts/demo.sh                              # API only, without node
```

Frontend development, with hot reload on :5173 and `/api` proxied to :8000:

```bash
cd web && npm ci && npm run dev
```

The UI talks to the backend by default. With `VITE_USE_MOCK=true npm run dev` it runs on the local mock in `web/public/mock/` without a backend and shows a "DEMO DATA" banner.

### Configuration

Copy `.env.example` to `.env`. Everything is optional: without Bank of Cyprus keys the statement falls back to a recording, or to fixtures.

| Variable | Default | Meaning |
|---|---|---|
| `GUARD_PORT` | `8000` | Server port |
| `GUARD_MODE` | `demo` | `demo` enables `/api/demo/*`; `prod` requires `GUARD_API_TOKEN` |
| `GUARD_API_TOKEN` | — | Bearer token required for `/api/*` |
| `GUARD_SIMULATE_TIMEOUT` | off | The payment channel never answers (shows the `unknown` status) |
| `BOC_CLIENT_ID`, `BOC_CLIENT_SECRET`, `BOC_REDIRECT_URI` | — | BoC sandbox app from developer.bankofcyprus.com |
| `BOC_API_BASE`, `BOC_TOKEN_URL`, `BOC_AUTHORIZE_URL` | — | BoC sandbox endpoints |

Connecting the BoC sandbox once (app token → subscription → consent in the browser → user token → active subscription):

```bash
.venv/bin/python -m guard.sources.boc_ais setup
```

## The demo day

The sample day is Friday 27.11.2026 for *Andreas Food Distribution Ltd*, a fictional 6-person food distributor in Nicosia with 11 suppliers. It has 12 invoices: 8 green, 2 yellow, 2 red.

| Invoice | Result | Why |
|---|---|---|
| Kyriakou Fresh Dairy · INV-K-0471 · €1,840 | **red** | The IBAN does not match 14 previous payments and is in another country (LT). The same IBAN was seen at 3 other clients within 5 days (MOCK). The PDF was edited: the IBAN is in a different font with the old text underneath, a white patch, an incremental save, a different program, and a modification 2 days after creation. The email asks to "confirm" on +357 99 412 337, not the supplier's number. |
| Limassol Bakery · LBS/2026/324, second copy | **red** | Same invoice arrived twice: duplicate |
| Troodos Spring Water · TSW-914 | yellow | Supplier moved to another bank; first payment to this IBAN |
| Paphos Packaging · PP-0001 | yellow | New supplier, no payment history |
| 8 others | green | No signals. Nicosia Coffee Roasters NCR-715 (€548) has an approved credit note of €48, so €500 is paid |

For a yellow or red invoice Guard says what to do: call the supplier on the number from Jinius, not the one from the email; when the email gives another number, Guard names it. It also warns that a bank "close match" result is not a typo. When the owner presses "Don't pay", the summary shows the amount stopped today.

![Red risk card](docs/mockups/red-card.png)

## How the decision works

Each check returns points and one phrase. The weights and thresholds are all in `guard/config.py`.

| Signal | Points | Module |
|---|---|---|
| IBAN differs from previous payments to this supplier | 40 | `guard/signals.py` · `details_changed` |
| Different country (20) or bank (5); first payment to this IBAN (10) | 5–30 | `guard/signals.py` · `iban_context` |
| IBAN seen at other bank clients from different suppliers (**MOCK** data) | 40 | `guard/network.py` |
| PDF edited: IBAN font, text under the IBAN, white patch, template, incremental save, producer, dates | 15 each, max 30 | `guard/pdf_forensics.py` |
| Amount above 1.5 × median of recent payments | 15 | `guard/signals.py` · `atypical_amount` |
| Urgency words in the email | 10 | `guard/signals.py` · `urgency` |
| The email or PDF gives a phone number that is not the supplier's reference number | 20 | `guard/signals.py` · `phone_mismatch` |
| Duplicate invoice (buyer + supplier + number; the number compared without case, spaces and punctuation) | always red | `guard/signals.py` · `duplicate` |

| Level | Points | What happens |
|---|---|---|
| Green | < 20 | Goes to payment |
| Yellow | 20–59 | Confirm by phone first |
| Red | ≥ 60 | Stopped before payment |

The full logic is in `guard/risk.py`. Rules on top of the score:

- **Never green.** An invoice is at least yellow when the IBAN is new for a known supplier, when the supplier has no history, when the IBAN is missing or invalid, or when a check failed (fail-closed).
- **Straight to red.** A supplier with no history plus a network or PDF signal is red.
- **Phone confirmation.** "Confirmed by phone" adds the IBAN to the supplier's reference for 180 days. It clears only the bank-detail signals; the duplicate, network and PDF checks still run.

The PDF checks read the file itself with `pypdf` and `pdfplumber` and compare it with the supplier's previous invoice. There is no OCR. Payee details for the PDF invoices come from prepared JSON: extracting them from an arbitrary PDF is not implemented.

## Payment

- **Backend decides.** The browser only sends a list of ids. The server re-assesses each one when the payment is requested, and only invoices that are `green`, `unpaid` and from the `jinius` channel go into the batch. The rest are returned as `rejected` with a reason.
- **PDF invoices from email** are never put in a batch. They are listed for the owner to pay in 1bank.
- **Batch file.** The batch is an ISO 20022 pain.001 XML file (`guard/payment.py`) with an exact `CtrlSum` (amounts are `Decimal`) and a unique `EndToEndId` per payment. When a credit note reduces the amount, `RmtInf/Strd/RfrdDocAmt` states the invoice total, the credit note and the amount transferred.
- **No double execution.** Pay requests are idempotent by `request_id`. A batch whose submission was not confirmed gets the status `unknown` and is never resent automatically, because the money may already have left.
- **What persists.** The ledger, the confirmed IBANs and an append-only journal survive restarts (`data/state/`, not in git). The journal masks IBANs. Full IBANs exist only in the reference file.
- **Reconciliation.** `/api/reconciliation` matches invoices to the statement 1:1. It is display only and never changes a payment status.

## Integrations and data origin

Every external call goes to the call feed (`/api/log`, the panel on the right of the UI). Each call is labelled with where its data came from:

| Label | Meaning |
|---|---|
| `LIVE` | Real call to the external API |
| `REPLAY` | Sanitized recording of a real response (`data/replay/`) |
| `MOCK` | Response modelled by us |
| `FIXTURE` | Prepared local data |

| Integration | Status |
|---|---|
| **BoC sandbox, PSD2 AIS** (accounts, balance, statement) — `guard/sources/boc_ais.py` | Live, with LIVE → REPLAY → FIXTURE fallback. The statement is shown but not used in the decision: a PSD2 statement row has no payee IBAN, so it cannot be a reference for payment details. |
| **Jinius Invoice management** — `guard/sources/jinius.py` | Stub (`MOCK`) in the Document format of the Jinius API Technical Guide: parties identified by tax numbers, attached credit notes, payments. A document has no payee IBAN, so the supplier's verified IBAN is paid. The live source is not implemented (no test credentials); the feed never shows it as `LIVE`. |
| **Jinius Remittance management** — `guard/remittance.py` | Mock execution (`MOCK`): stores the XML, goes `submitted` → `executed`. The live channel is not implemented yet. |

A live Jinius connection replaces one module each. The checks and the UI do not change.

## Sample data

Everything is synthetic and produced by `tools/synthetic_data/make_fixtures.py`. The companies and IBANs are fictional; the IBANs pass the checksum but no such accounts exist.

| Path | What |
|---|---|
| `data/fixtures/suppliers.json` | The client, 11 suppliers, tax numbers, phone numbers and their source, confirmed IBANs |
| `data/fixtures/payments_history.json` | 74 past payments: the reference for payment details |
| `data/fixtures/invoices_today.json` | 8 PDF invoices from email for the pay day |
| `data/fixtures/jinius_invoices.json` | 4 Jinius invoices and 1 credit note, as Documents |
| `data/fixtures/emails.json` | The emails the PDFs came with |
| `data/pdfs/` | Genuine, previous, duplicate and forged PDF invoices |
| `data/mock/network_payments.json` | **MOCK**: 16 payments of "other BoC clients"; the Jinius test environment has no cross-client data |
| `data/replay/BoC/` | Sanitized BoC sandbox responses (the bank's public test account) for the `REPLAY` fallback |

**The forgery is ours.** `S-KYR_INV-K-0471_forged.pdf` is the genuine invoice with a new IBAN typed over the old one, the way a fraudster does it in a PDF editor.

## HTTP API

| Method | Path | What |
|---|---|---|
| GET | `/api/day` | Summary and all invoices of the payment day |
| POST | `/api/invoices/{id}/confirm` | "Confirmed by phone" (yellow and unpaid only) |
| POST | `/api/invoices/{id}/cancel` | "Don't pay" |
| POST | `/api/pay` | `{ids, request_id}` → `{batch_id, status}` |
| GET | `/api/pay/{request_id}` | The answer to that request (safe retry) |
| GET | `/api/batches/{batch_id}` | Batch status |
| GET | `/api/log` | Call feed |
| GET | `/api/boc/statement` | BoC statement (display only) |
| GET | `/api/reconciliation` | Invoices vs statement |
| POST | `/api/demo/reset`, `/api/demo/simulate_timeout` | Demo controls (`GUARD_MODE=demo` only) |

## Project layout

```
guard/            backend (FastAPI): checks, scoring, payment, state, sources
  sources/        invoice sources: Jinius (stub), fixtures; BoC AIS
web/              frontend: React + TypeScript + Vite, Tailwind + shadcn/ui
  src/components/demo/   red-case screens: the fraud email and a payee-check mockup
tools/synthetic_data/    sample data and PDF generator
data/             fixtures, PDFs, MOCK, BoC recordings
docs/             pitch deck, business model canvas, mockups
scripts/demo.sh   one-command demo start
tests/            pytest
```

The bank screen in the demo (`/?screen=vop`) is a mockup in a neutral frame, without 1bank branding.

## What was built when

| When | What |
|---|---|
| Before the event: tag `pre-event` (commit `de0ebda`, 27.11 19:54) | Sample data generator; risk checks (`guard/signals.py`, `network.py`, `pdf_forensics.py`, `risk.py`); first tests |
| At the hackathon, from 27.11 21:00 | HTTP server; payment ledger, pain.001, idempotency and the `unknown` status; persistence and journal; invoice sources; BoC sandbox AIS; call feed with recorder and sanitizer; remittance channel; reconciliation; Jinius Document format and credit notes; phone and renumbered-duplicate checks; the whole web UI; demo script; most tests; deck and canvas |

## Licence

Code is published under CC BY-SA 4.0, as required by the hackathon. The UI components in `web/src/components/ui/` come from shadcn/ui; see the LICENSE file there.
