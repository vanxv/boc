# Herkos

The name Herkos comes from the Ancient Greek ἕρκος, meaning “defence” or “protective barrier”.

[Open the hosted demo](https://herkos-r5cu.onrender.com/)

**A second check before a Cypriot micro-business pays its suppliers.** Herkos looks at the day's
invoices — from Jinius and from PDFs that arrive by email — and stops the ones whose payment details
do not match what the business has paid before, invoices that arrive twice and forged PDFs. The owner
sees one line of explanation per invoice and confirms the whole batch; the prototype builds a Jinius Remittance instruction and simulates its execution.

Built for the Bank of Cyprus Fintech Hackathon 7.0 (Nicosia, 27–29 November 2026).

- **Green** — no signals: goes into the batch.
- **Yellow** — new bank details, a new supplier, no verified IBAN: call the supplier on a number from
  Jinius, not from the email, then "Confirmed by phone".
- **Red** — duplicate, IBAN seen at other clients, edited PDF: stopped before payment.

**Pitch materials:** [pitch deck](docs/pitch-deck.pdf) ([.pptx](docs/pitch-deck.pptx)), [business model canvas](docs/business-model-canvas.pdf) ([.pptx](docs/business-model-canvas.pptx)), [demo screenshots](#demo-screenshots).

Herkos is a layer on top of the bank's Verification of Payee, not a replacement: VoP compares the
name, Herkos compares the details with this business's own payment history.

## Run the demo

Needs Python 3 and Node.js 20+.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env          # optional: BoC sandbox and Jinius credentials
scripts/demo.sh               # builds the web app, preserves the saved ledger, serves http://localhost:8000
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

Demo controls → **Simulate API round-trip** checks every integration without calling it: the real
Jinius and Bank of Cyprus client code runs against invented answers in the documented formats (OAuth,
invoice paging, supplier matching, remittance file, validation, statuses, refusal, BoC statement and
quota fallback). The calls appear in the feed as MOCK; the demo day is not changed.

## Integrations and where the data comes from

Every external call is shown in the dashboard's activity feed with its origin, so nothing simulated
is presented as live.

| What | API | Origin in the demo |
|---|---|---|
| Account and statement | Bank of Cyprus PSD2 AIS sandbox: `oauth2/token`, `subscriptions`, `accounts`, `statement` | **LIVE**, else **REPLAY** (sanitized recording of a real sandbox response), else FIXTURE |
| Payable invoices | Jinius `GET /v3/invoices/payable` (OAuth client credentials) | **LIVE** call to the Jinius Integration Environment with `JINIUS_CLIENT_ID` / `JINIUS_CLIENT_SECRET`. Our test environment has no invoices yet (only a supplier can issue them), so in demo mode an empty answer falls back to a **MOCK** stub in the format of the Jinius API Technical Guide; the feed shows both |
| Payment | Jinius Remittance `POST /v3/remittances`, `GET /v3/remittances/{processingId}`, `GET /v3/remittances/sent/payments` | **MOCK** by default — the remittance file (JSON or pain.001.001.03) is built exactly as the guide describes and a simulated channel walks the Jinius statuses. `JINIUS_REMITTANCE=live` sends it to the real Jinius Remittance (needs "Pay others with 1bank" connected in Jinius); `python -m guard.sources.jinius validate` checks the file with Jinius without paying |
| Other clients' payments to the same IBAN | bank-side data | **MOCK** — marked "(MOCK)" in every explanation that uses it |
| Email PDF invoices, payment history | — | FIXTURE (synthetic, see below) |

Notes that matter for the integrations:

- **Jinius invoices carry no IBAN.** Herkos identifies the supplier by 2 of 3 tax ids (VAT, TIN,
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
| The email or PDF gives a "confirm" phone number that is not the supplier's reference number | 20 |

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

Tests: `.venv/bin/python -m pytest -q tests` (205 tests, no network). Frontend types:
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

## Demo screenshots

Screenshots from Herkos running with synthetic invoices and simulated payments.

### Dashboard

![Herkos dashboard showing the Jinius and 1bank payment queues and the supplier invoice list](docs/mockups/dashboard.png)

### Stopped invoice

![Expanded Kyriakou Fresh Dairy invoice showing the changed IBAN, PDF findings and instructions to call the supplier](docs/mockups/red-card.png)

The demo email (`/?screen=email`) shows the PDF attachment. The payee check (`/?screen=vop`) illustrates a close match in a neutral frame without 1bank branding.

| Demo email | Payee check mockup |
|---|---|
| ![Demo email with the synthetic invoice attached](docs/mockups/email.png) | ![Illustrative payee verification showing a close match](docs/mockups/vop.png) |

## License

Code, sample data, mockups and design: [CC BY-SA 4.0](LICENSE). Independent
prototype; not an official Bank of Cyprus or Jinius application.

## Deploy to Render (free)

The repository ships a `Dockerfile` (builds the dashboard, then FastAPI serves it with the API) and a
`render.yaml` Blueprint.

1. Push the branch to GitHub.
2. Render → **New → Blueprint** → pick the repository (or **New → Web Service**, runtime *Docker*, plan *Free*).
3. Open `https://<service>.onrender.com` — the dashboard works on phones as well.

It runs in demo mode: BoC data comes from the recorded replay, Jinius invoices from the stub, and
payments are simulated. No secrets are needed. The free plan sleeps after 15 minutes without
traffic (first request takes about a minute) and its disk is reset on every restart, so the demo
starts over. Anyone with the link can use the demo controls.
