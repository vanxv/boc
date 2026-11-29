"""Synthetic data generator for Jinius Guard.

Prepared before the hackathon (decision 6 in BRIEF.md): this is a data generator, not application code.
All companies, IBANs and amounts are fictional. The IBANs pass the ISO 13616 checksum,
but the accounts do not exist.

What it creates:
  data/fixtures/suppliers.json         supplier reference data (phone, confirmed IBANs)
  data/fixtures/payments_history.json  client payment history (as in a BoC statement)
  data/fixtures/invoices_today.json    invoices of the payment day (PDFs from email, fields already parsed)
  data/fixtures/emails.json            text of the emails the PDFs arrived with
  data/mock/network_payments.json      MOCK: payments of other bank clients
  data/pdfs/*.pdf                      previous invoices, today's invoices, the forgery

Run: .venv/bin/python tools/synthetic_data/make_fixtures.py

Fixed data plus reportlab's invariant mode give byte-identical PDFs on every run, so the tests
and the live demo always see exactly the same day.
"""
from __future__ import annotations

import io
import json
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from reportlab import rl_config
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

rl_config.invariant = 1  # identical bytes on every run

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "data" / "fixtures"
MOCK = ROOT / "data" / "mock"
PDFS = ROOT / "data" / "pdfs"

# Tax ids follow the Jinius Technical Guide formats: TIN and VAT are 8 digits + a letter (in Cyprus
# the VAT number is built on the TIN), the company registration number is 1-2 letters + up to 8 digits.
# The debtor account is the BoC sandbox test account (data/replay/BoC/accounts.json): Jinius Remittance
# takes a BoC account number, digits only.
CLIENT = {"id": "C-001", "name": "Andreas Food Distribution Ltd", "city": "Nicosia",
          "tin": "10259001L", "vat_number": "10259001L", "company_reg_no": "HE259001",
          "boc_account_number": "351012345671", "iban": "CY11002003510000000012345671", "bic": "BCYPCY2N"}
PAY_DAY = date(2026, 11, 27)


# ---------- IBAN ----------
def make_iban(country: str, bban: str) -> str:
    """IBAN with correct check digits (mod 97)."""
    digits = "".join(str(int(ch, 36)) for ch in bban + country + "00")
    check = 98 - int(digits) % 97
    return f"{country}{check:02d}{bban}"


def cy_iban(bank: str, account: str) -> str:
    # CY: 3-digit bank code + 5-digit branch + 16-character account
    return make_iban("CY", bank + "00100" + account.rjust(16, "0"))


BOC, HELLENIC = "002", "005"
IBAN = {
    "kyriakou_boc": cy_iban(BOC, "357000410001"),
    "troodos_boc": cy_iban(BOC, "357000410002"),
    "troodos_hellenic": cy_iban(HELLENIC, "88000410002"),  # legitimate bank change
    "mesaoria_boc": cy_iban(BOC, "357000410003"),
    "mesaoria_hellenic": cy_iban(HELLENIC, "88000410003"),  # second operating account
    "limassol_boc": cy_iban(BOC, "357000410005"),
    "paphos_boc": cy_iban(BOC, "357000410006"),
    "fraud_lt": make_iban("LT", "39990" + "00000410099"),  # the fraudster's account
    "coffee_boc": cy_iban(BOC, "357000410007"),   # supplier on Jinius
    "cleaning_boc": cy_iban(BOC, "357000410008"),  # supplier on Jinius
    "seafood_boc": cy_iban(BOC, "357000410009"),
    "linen_boc": cy_iban(BOC, "357000410010"),
    "produce_boc": cy_iban(BOC, "357000410011"),   # supplier on Jinius
    "paper_boc": cy_iban(BOC, "357000410012"),     # supplier on Jinius
}


# ---------- suppliers ----------
SUPPLIERS = [
    {"id": "S-KYR", "name": "Kyriakou Fresh Dairy Ltd", "phone": "+357 22 000 101",
     "phone_source": "Jinius", "in_jinius": False,
     "confirmed_ibans": [IBAN["kyriakou_boc"]],
     "template": {"body_font": "Times-Roman", "producer": "Kyriakou Invoicing 3.2", "creator": "Kyriakou ERP"}},
    {"id": "S-TRO", "name": "Troodos Spring Water Ltd", "phone": "+357 25 000 102",
     "phone_source": "Jinius", "in_jinius": False,
     "confirmed_ibans": [IBAN["troodos_boc"]],
     "template": {"body_font": "Helvetica", "producer": "SimplyBooks CY 5.0", "creator": "SimplyBooks CY"}},
    {"id": "S-MES", "name": "Mesaoria Dry Goods Ltd", "phone": "+357 22 000 103",
     "phone_source": "Jinius", "in_jinius": False,
     "confirmed_ibans": [IBAN["mesaoria_boc"], IBAN["mesaoria_hellenic"]],
     "template": {"body_font": "Helvetica", "producer": "Mesaoria Office 2.1", "creator": "Mesaoria Office"}},
    {"id": "S-LIM", "name": "Limassol Bakery Supplies Ltd", "phone": "+357 25 000 105",
     "phone_source": "Jinius", "in_jinius": False,
     "confirmed_ibans": [IBAN["limassol_boc"]],
     "template": {"body_font": "Times-Roman", "producer": "LBS Billing 1.4", "creator": "LBS Billing"}},
    {"id": "S-NCR", "name": "Nicosia Coffee Roasters Ltd", "phone": "+357 22 000 107",
     "phone_source": "Jinius", "in_jinius": True,
     "confirmed_ibans": [IBAN["coffee_boc"]],
     "template": {"body_font": "Helvetica", "producer": "Jinius", "creator": "Jinius"}},
    {"id": "S-LCS", "name": "Larnaca Cleaning Supplies Ltd", "phone": "+357 24 000 108",
     "phone_source": "Jinius", "in_jinius": True,
     "confirmed_ibans": [IBAN["cleaning_boc"]],
     "template": {"body_font": "Helvetica", "producer": "Jinius", "creator": "Jinius"}},
    {"id": "S-PAF", "name": "Paphos Packaging Ltd", "phone": None,
     "phone_source": None, "in_jinius": False, "confirmed_ibans": [],
     "template": {"body_font": "Helvetica", "producer": "PackSoft 7", "creator": "PackSoft"}},
    {"id": "S-ANS", "name": "Ayia Napa Seafood Ltd", "phone": "+357 23 000 111",
     "phone_source": "Jinius", "in_jinius": False, "confirmed_ibans": [IBAN["seafood_boc"]],
     "template": {"body_font": "Helvetica", "producer": "SeaBooks 2.0", "creator": "SeaBooks"}},
    {"id": "S-KLS", "name": "Kyrenia Linen Supplies Ltd", "phone": "+357 22 000 112",
     "phone_source": "Jinius", "in_jinius": False, "confirmed_ibans": [IBAN["linen_boc"]],
     "template": {"body_font": "Times-Roman", "producer": "Linen Billing 3.1", "creator": "Linen Billing"}},
    {"id": "S-LGP", "name": "Limni Greenhouse Produce Ltd", "phone": "+357 26 000 113",
     "phone_source": "Jinius", "in_jinius": True, "confirmed_ibans": [IBAN["produce_boc"]],
     "template": {"body_font": "Helvetica", "producer": "Jinius", "creator": "Jinius"}},
    {"id": "S-PPG", "name": "Polis Paper Goods Ltd", "phone": "+357 26 000 114",
     "phone_source": "Jinius", "in_jinius": True, "confirmed_ibans": [IBAN["paper_boc"]],
     "template": {"body_font": "Helvetica", "producer": "Jinius", "creator": "Jinius"}},
]
SUP = {s["id"]: s for s in SUPPLIERS}
TIN_LETTERS = "ABCDEFGHJKLMNPRSTUVWXYZ"


def _tax_ids(k: int, sup: dict) -> dict:
    tin = f"{10300000 + k * 1373:08d}{TIN_LETTERS[k % len(TIN_LETTERS)]}"
    slug = "-".join(w.lower() for w in sup["name"].replace(" Ltd", "").split()[:2])
    return {"tin": tin, "vat_number": tin, "company_reg_no": f"HE{310000 + k * 17}",
            "email": f"accounts@{slug}.example"}


for _k, _s in enumerate(SUPPLIERS, start=1):
    _s.update(_tax_ids(_k, _s))


# ---------- payment history ----------
def history() -> list[dict]:
    rows: list[dict] = []
    fridays = [PAY_DAY - timedelta(weeks=w) for w in range(14, 0, -1)]  # 14 Fridays up to today
    kyr_amounts = [1180, 1215.5, 1240, 1195, 1260, 1230.4, 1205, 1250, 1222, 1190, 1275, 1210, 1235.8, 1248]
    lim_amounts = [410, 395.2, 420, 405, 430, 415, 398, 412.6, 425, 418, 402, 409, 433, 421]
    for i, d in enumerate(fridays):
        rows.append(_pay(d, "S-KYR", IBAN["kyriakou_boc"], kyr_amounts[i], f"INV-K-{440 + i * 2:04d}"))
        rows.append(_pay(d, "S-LIM", IBAN["limassol_boc"], lim_amounts[i], f"LBS/{2026}/{310 + i}"))
        if i % 2 == 1:
            rows.append(_pay(d, "S-NCR", IBAN["coffee_boc"], 524 + i * 3, f"NCR-{700 + i}"))
        if i % 3 == 0:
            rows.append(_pay(d, "S-LCS", IBAN["cleaning_boc"], 196 + i * 2, f"LCS-{300 + i}"))
        if i % 2 == 0:
            rows.append(_pay(d, "S-TRO", IBAN["troodos_boc"], 286 + i * 3, f"TSW-{900 + i}"))
            ib = IBAN["mesaoria_boc"] if (i // 2) % 2 == 0 else IBAN["mesaoria_hellenic"]
            rows.append(_pay(d, "S-MES", ib, 640 + i * 11.5, f"MDG {1500 + i}"))
        if i % 3 == 0:  # suppliers added for the 12-invoice day: 5 payments each, so none is "new"
            rows.append(_pay(d, "S-ANS", IBAN["seafood_boc"], 262 + i * 2, f"ANS-{100 + i}"))
            rows.append(_pay(d, "S-KLS", IBAN["linen_boc"], 188 + i * 3, f"KLS-{200 + i}"))
            rows.append(_pay(d, "S-LGP", IBAN["produce_boc"], 322 + i * 2, f"LGP-{300 + i}"))
            rows.append(_pay(d, "S-PPG", IBAN["paper_boc"], 156 + i * 2, f"PPG-{400 + i}"))
    return rows


def _pay(d: date, sid: str, iban: str, amount: float, ref: str) -> dict:
    return {"date": d.isoformat(), "client_id": CLIENT["id"], "supplier_id": sid,
            "supplier_name": SUP[sid]["name"], "iban": iban, "amount": round(amount, 2),
            "currency": "EUR", "reference": ref, "status": "executed", "source": "BoC statement (synthetic)"}


# ---------- MOCK: other bank clients ----------
def network_mock() -> dict:
    """MOCK. The Jinius test environment has no data on other clients, so they are simulated.

    The fraudster's account appears at 3 other clients, from 3 different "suppliers", within 5 days.
    Troodos's new (legitimate) IBAN appears at 1 other client, from the same supplier;
    this must not produce a signal.
    """
    p = []
    fraud = IBAN["fraud_lt"]
    for k, (cid, sname, d) in enumerate([
        ("C-104", "Larnaca Fish Market Ltd", "2026-11-22"),
        ("C-117", "Famagusta Olive Oil Co", "2026-11-24"),
        ("C-123", "Akamas Citrus Ltd", "2026-11-26"),
    ]):
        p.append({"date": d, "client_id": cid, "supplier_name": sname, "iban": fraud,
                  "amount": 2100 + k * 350, "origin": "MOCK"})
    p.append({"date": "2026-11-25", "client_id": "C-131", "supplier_name": "Troodos Spring Water Ltd",
              "iban": IBAN["troodos_hellenic"], "amount": 310, "origin": "MOCK"})
    for k in range(12):  # background: ordinary payments of other clients
        p.append({"date": (PAY_DAY - timedelta(days=1 + k)).isoformat(), "client_id": f"C-{200 + k}",
                  "supplier_name": f"Supplier {k}", "iban": cy_iban(BOC, f"5550{k:04d}"),
                  "amount": 150 + k * 40, "origin": "MOCK"})
    return {"origin": "MOCK",
            "note": "Simulated payments of other BoC clients. The Jinius test environment has no such data.",
            "payments": p}


# ---------- PDF ----------
LAYOUT = {  # template coordinates shared by all suppliers (in points, A4)
    "name": (50, 780), "addr": (50, 764), "title": (430, 780), "no": (430, 760), "date": (430, 746),
    "bill": (50, 700), "table_y": 640, "total": (380, 520),
    "bank_label": (50, 460), "iban": (50, 444), "bank": (50, 430), "footer": (50, 60),
}


def draw_invoice(sup: dict, inv: dict, iban: str, bank_name: str) -> bytes:
    font = sup["template"]["body_font"]
    bold = "Times-Bold" if font.startswith("Times") else "Helvetica-Bold"
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    L = LAYOUT
    c.setFont(bold, 16); c.drawString(*L["name"], sup["name"])
    c.setFont(font, 9); c.drawString(*L["addr"], "Synthetic address, Nicosia, Cyprus · VAT CY00000000X")
    c.setFont(bold, 14); c.drawString(*L["title"], "INVOICE")
    c.setFont(font, 10)
    c.drawString(*L["no"], f"No: {inv['invoice_no']}")
    c.drawString(*L["date"], f"Date: {inv['date']}")
    c.drawString(*L["bill"], f"Bill to: {CLIENT['name']}, {CLIENT['city']}")
    y = L["table_y"]
    c.setFont(bold, 10); c.drawString(50, y, "Description"); c.drawString(380, y, "Amount, EUR")
    c.setFont(font, 10)
    for desc, amt in inv["lines"]:
        y -= 16
        c.drawString(50, y, desc); c.drawRightString(470, y, f"{amt:,.2f}")
    c.setFont(bold, 11); c.drawString(*L["total"], f"Total: EUR {inv['amount']:,.2f}")
    c.setFont(bold, 10); c.drawString(*L["bank_label"], "Bank details")
    c.setFont(font, 10)
    c.drawString(*L["iban"], f"IBAN: {_spaced(iban)}")
    c.drawString(*L["bank"], f"Bank: {bank_name}")
    c.setFont(font, 8); c.drawString(*L["footer"], "Synthetic test document for BoC Fintech Hackathon 7.0. Not a real invoice.")
    c.showPage(); c.save()
    return buf.getvalue()


def _spaced(iban: str) -> str:
    return " ".join(iban[i:i + 4] for i in range(0, len(iban), 4))


def _pdf_date(dt: datetime) -> str:
    return dt.strftime("D:%Y%m%d%H%M%S+02'00'")


def save_genuine(path: Path, raw: bytes, sup: dict, created: datetime) -> None:
    """An invoice as the supplier's software issues it: one pass, equal creation and modification dates."""
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(raw)))
    w.add_metadata({"/Producer": sup["template"]["producer"], "/Creator": sup["template"]["creator"],
                    "/CreationDate": _pdf_date(created), "/ModDate": _pdf_date(created),
                    "/Title": "Invoice (synthetic)"})
    with open(path, "wb") as f:
        w.write(f)


def save_forgery(src: Path, dst: Path, new_iban: str, new_bank: str, edited: datetime) -> None:
    """Forgery: the fraudster edits the genuine PDF in an editor.

    White rectangles over the IBAN and bank lines, with new text on top in a different font
    (Courier). The save is incremental: the original bytes stay and the edit is appended at the end,
    so the file has two %%EOF. The old IBAN remains in the text layer under the rectangle.
    """
    L = LAYOUT
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFillColorRGB(1, 1, 1)
    c.rect(L["iban"][0] - 1, L["iban"][1] - 3, 330, 13, stroke=0, fill=1)
    c.rect(L["bank"][0] - 1, L["bank"][1] - 3, 330, 13, stroke=0, fill=1)
    c.setFillColorRGB(0, 0, 0)
    c.setFont("Courier", 10)
    c.drawString(L["iban"][0], L["iban"][1], f"IBAN: {_spaced(new_iban)}")
    c.drawString(L["bank"][0], L["bank"][1], f"Bank: {new_bank}")
    c.showPage(); c.save()
    overlay = PdfReader(io.BytesIO(buf.getvalue())).pages[0]

    w = PdfWriter(str(src), incremental=True)
    w.pages[0].merge_page(overlay)
    w.add_metadata({"/Producer": "QuickPDF Editor 9.1", "/ModDate": _pdf_date(edited)})
    with open(dst, "wb") as f:
        w.write(f)


# ---------- invoices ----------
def invoices() -> tuple[list[dict], list[dict], list[dict]]:
    """Returns (previous invoices for the template, invoices of the payment day, emails)."""
    previous = [
        ("S-KYR", "INV-K-0466", "2026-11-16", [("Fresh milk 1L x 600", 780.0), ("Halloumi 250g x 180", 468.0)], IBAN["kyriakou_boc"], "Bank of Cyprus"),
        ("S-TRO", "TSW-912", "2026-11-09", [("Spring water 1.5L x 60 packs", 298.0)], IBAN["troodos_boc"], "Bank of Cyprus"),
        ("S-MES", "MDG 1512", "2026-11-09", [("Rice 5kg x 40", 380.0), ("Lentils 1kg x 120", 383.0)], IBAN["mesaoria_hellenic"], "Hellenic Bank"),
        ("S-LIM", "LBS/2026/323", "2026-11-16", [("Flour 25kg x 12", 421.0)], IBAN["limassol_boc"], "Bank of Cyprus"),
    ]
    today = [
        # (case, sid, no, date, lines, iban, bank, email)
        ("red_forgery", "S-KYR", "INV-K-0471", "2026-11-23",
         [("Fresh milk 1L x 900", 1170.0), ("Halloumi 250g x 220", 572.0), ("Yoghurt 1kg x 49", 98.0)],
         IBAN["kyriakou_boc"], "Bank of Cyprus", "E-1"),
        ("green_normal", "S-LIM", "LBS/2026/324", "2026-11-23", [("Flour 25kg x 12", 418.0)],
         IBAN["limassol_boc"], "Bank of Cyprus", "E-2"),
        ("yellow_bank_change", "S-TRO", "TSW-914", "2026-11-23", [("Spring water 1.5L x 62 packs", 308.0)],
         IBAN["troodos_hellenic"], "Hellenic Bank", "E-3"),
        ("green_multi_iban", "S-MES", "MDG 1514", "2026-11-23", [("Rice 5kg x 40", 380.0), ("Chickpeas 1kg x 110", 343.1)],
         IBAN["mesaoria_hellenic"], "Hellenic Bank", "E-4"),
        ("yellow_new_supplier", "S-PAF", "PP-0001", "2026-11-24", [("Cardboard boxes x 500", 365.0)],
         IBAN["paphos_boc"], "Bank of Cyprus", "E-5"),
    ]
    today_extra = [
        # Second arrival of LBS/2026/324 from the same supplier (red: duplicate).
        ("red_duplicate", "S-LIM", "LBS/2026/324", "2026-11-25", [("Flour 25kg x 12", 418.0)],
         IBAN["limassol_boc"], "Bank of Cyprus", "E-6"),
        ("green_pdf_seafood", "S-ANS", "ANS-115", "2026-11-24", [("Fresh sea bass 20kg", 292.0)],
         IBAN["seafood_boc"], "Bank of Cyprus", "E-7"),
        ("green_pdf_linen", "S-KLS", "KLS-215", "2026-11-25", [("Table linen set x 14", 236.0)],
         IBAN["linen_boc"], "Bank of Cyprus", "E-8"),
    ]
    emails = [
        {"id": "E-1", "from": "accounts@kyriakou-fresh-dairy.example", "subject": "URGENT: new bank details",
         "body": "Dear customer, our bank account has changed. Please settle invoice INV-K-0471 today to the new account in the attached invoice. If you need to confirm, call our accounts office on +357 99 412 337. Urgent, thank you."},
        {"id": "E-2", "from": "billing@limassol-bakery.example", "subject": "Invoice LBS/2026/324",
         "body": "Please find attached our invoice for this week's delivery."},
        {"id": "E-3", "from": "office@troodos-water.example", "subject": "Invoice TSW-914 and new bank account",
         "body": "From December we bank with Hellenic Bank. The new account is shown on the attached invoice. You can confirm by calling our office."},
        {"id": "E-4", "from": "sales@mesaoria-goods.example", "subject": "Invoice MDG 1514",
         "body": "Invoice attached, payment terms as usual."},
        {"id": "E-5", "from": "hello@paphos-packaging.example", "subject": "First order invoice",
         "body": "Thank you for your first order. Invoice PP-0001 attached."},
        {"id": "E-6", "from": "billing@limassol-bakery.example", "subject": "Invoice LBS/2026/324 (resend)",
         "body": "Resending our invoice in case the first email did not arrive."},
        {"id": "E-7", "from": "office@ayianapa-seafood.example", "subject": "Invoice ANS-115",
         "body": "Invoice for this week's delivery is attached."},
        {"id": "E-8", "from": "billing@kyrenia-linen.example", "subject": "Invoice KLS-215",
         "body": "Please find the invoice attached, payment terms as usual."},
    ]
    return previous, today, today_extra, emails


def main() -> None:
    for d in (FIX, MOCK, PDFS):
        d.mkdir(parents=True, exist_ok=True)

    previous, today, today_extra, emails = invoices()

    prev_rows = []
    for sid, no, d, lines, iban, bank in previous:
        sup = SUP[sid]
        inv = {"invoice_no": no, "date": d, "lines": lines, "amount": round(sum(a for _, a in lines), 2)}
        path = PDFS / f"{sid}_{no.replace('/', '-').replace(' ', '_')}_previous.pdf"
        save_genuine(path, draw_invoice(sup, inv, iban, bank), sup, datetime.fromisoformat(d + "T09:30:00"))
        prev_rows.append({"supplier_id": sid, "invoice_no": no, "pdf": str(path.relative_to(ROOT))})

    rows = []

    def add_pdf(entry) -> None:
        case, sid, no, d, lines, iban, bank, email = entry
        sup = SUP[sid]
        inv = {"invoice_no": no, "date": d, "lines": lines, "amount": round(sum(a for _, a in lines), 2)}
        base = f"{sid}_{no.replace('/', '-').replace(' ', '_')}"
        genuine = PDFS / f"{base}_{'duplicate' if case == 'red_duplicate' else 'genuine'}.pdf"
        save_genuine(genuine, draw_invoice(sup, inv, iban, bank), sup, datetime.fromisoformat(d + "T10:15:00"))
        pdf, shown_iban = genuine, iban
        if case == "red_forgery":
            pdf = PDFS / f"{base}_forged.pdf"
            save_forgery(genuine, pdf, IBAN["fraud_lt"], "Baltic Quick Pay UAB", datetime(2026, 11, 25, 14, 2))
            shown_iban = IBAN["fraud_lt"]
        rows.append({"id": f"PDF-{len(rows) + 1}", "case": case, "client_id": CLIENT["id"],
                     "supplier_id": sid, "supplier_name": sup["name"], "invoice_no": no, "date": d,
                     "amount": inv["amount"], "currency": "EUR", "iban": shown_iban,
                     "pdf": str(pdf.relative_to(ROOT)), "email_id": email, "channel": "email_pdf",
                     "in_jinius": False})

    # Invoices from Jinius: no PDF, delivered through the platform API (written to jinius_invoices.json).
    def add_jinius(case, sid, no, d, amount) -> None:
        sup = SUP[sid]
        rows.append({"id": f"JIN-{len(rows) + 1}", "case": case, "client_id": CLIENT["id"],
                     "supplier_id": sid, "supplier_name": sup["name"], "invoice_no": no, "date": d,
                     "amount": amount, "currency": "EUR", "iban": sup["confirmed_ibans"][0],
                     "pdf": None, "email_id": None, "channel": "jinius", "in_jinius": True})

    # Order matters: ids of the first seven invoices stay stable, and the duplicate must come after
    # the original it repeats.
    for entry in today:
        add_pdf(entry)
    add_jinius("green_jinius_coffee", "S-NCR", "NCR-715", "2026-11-24", 548.0)
    add_jinius("green_jinius_cleaning", "S-LCS", "LCS-314", "2026-11-25", 214.0)
    for entry in today_extra:
        add_pdf(entry)
    add_jinius("green_jinius_produce", "S-LGP", "LGP-315", "2026-11-25", 346.0)
    add_jinius("green_jinius_paper", "S-PPG", "PPG-415", "2026-11-26", 172.0)

    _dump(FIX / "suppliers.json", {"client": CLIENT, "suppliers": SUPPLIERS, "previous_invoices": prev_rows})
    _dump(FIX / "payments_history.json", history())
    pdf_rows = [r for r in rows if r["channel"] != "jinius"]
    jinius_rows = [r for r in rows if r["channel"] == "jinius"]
    _dump(FIX / "invoices_today.json", {"pay_day": PAY_DAY.isoformat(), "invoices": pdf_rows})
    # Jinius invoices as GET /v3/invoices/payable returns them (Jinius API Technical Guide). Two extra
    # documents are not payable today (still waiting for approval, already paid): the source must skip them.
    docs = [jinius_document(r) for r in jinius_rows] + [
        jinius_document({"case": "skip_waiting_approval", "supplier_id": "S-LCS", "invoice_no": "LCS-316",
                         "date": "2026-11-26", "amount": 188.0}, status="WaitingApproval"),
        jinius_document({"case": "skip_already_paid", "supplier_id": "S-NCR", "invoice_no": "NCR-713",
                         "date": "2026-11-13", "amount": 533.0}, status="Paid", paid=533.0),
    ]
    _dump(FIX / "jinius_invoices.json", {"documents": docs,
                                         "pageResponse": {"currentPage": 1, "totalPages": 1, "totalItems": len(docs)}})
    _dump(FIX / "emails.json", emails)
    _dump(MOCK / "network_payments.json", network_mock())
    print(f"OK: {len(rows)} invoices for today, {len(prev_rows)} previous, PDFs in {PDFS.relative_to(ROOT)}")


def jinius_document(r: dict, status: str = "Approved", paid: float = 0.0) -> dict:
    """One payable invoice in the Jinius document payload. No IBAN: Jinius invoices do not carry one,
    the issuer is known only by its tax ids. `_fixture_case` is a generator label, absent in real data."""
    sup = SUP[r["supplier_id"]]
    total = round(r["amount"], 2)
    net = round(total / 1.19, 2)
    vat = round(total - net, 2)
    issued = datetime.fromisoformat(r["date"] + "T09:00:00")
    stamp = lambda dt: dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    doc_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"jinius-guard/{sup['id']}/{r['invoice_no']}"))
    return {
        "kind": "Invoice", "id": doc_id, "documentNumber": r["invoice_no"], "currency": "EUR", "status": status,
        "issueDate": stamp(issued), "dueDate": stamp(issued + timedelta(days=30)),
        "modificationDate": stamp(issued + timedelta(hours=2)),
        "issuerVatNumber": sup["vat_number"], "issuerTaxIdNumber": sup["tin"],
        "issuerCompanyRegistrationNumber": sup["company_reg_no"],
        "issuerLegalEntityDetails": {"registeredBusinessName": sup["name"], "registeredCountry": "Cyprus",
                                     "registeredCountryCode": "CY"},
        "recipientVatNumber": CLIENT["vat_number"], "recipientTaxIdNumber": CLIENT["tin"],
        "recipientCompanyRegistrationNumber": CLIENT["company_reg_no"],
        "recipientLegalEntityDetails": {"registeredBusinessName": CLIENT["name"], "registeredCountry": "Cyprus",
                                        "registeredCountryCode": "CY"},
        "lineItems": [{"code": "L1", "description": "Goods as per order", "quantity": 1, "unit": "Pieces",
                       "price": net, "discountPercentage": 0, "taxPercentage": "NineteenPercent", "discount": 0,
                       "lineTotal": total, "taxAmount": vat}],
        "net": net, "vatAmount": vat, "totalAmount": total, "discount": 0, "initial": net,
        "documents": [],
        "payments": [{"kind": "OneBank", "id": f"PAY-{doc_id[:8]}", "transactionId": f"TX-{doc_id[:8]}",
                      "amount": paid}] if paid else [],
        "_fixture_case": r["case"],
    }


def _dump(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
