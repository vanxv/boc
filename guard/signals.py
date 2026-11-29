"""Signals from payment history and the email. One interface: check(invoice, ctx, cfg) -> SignalResult.

Because every signal has this shape, a new check is one function plus one entry in risk.SIGNALS;
the scoring engine stays untouched.
"""
from __future__ import annotations

import hashlib
import re
import statistics
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path

import pdfplumber

from . import iban as ib
from .data import Context
from .money import D, q
from .texts import plural, text


@dataclass
class SignalResult:
    id: str
    fired: bool
    points: int = 0
    text: str = ""                      # one phrase for the explanation line
    facts: dict = field(default_factory=dict)
    origin: str = "rules"               # "rules" or "MOCK"
    error: str | None = None            # set by the runner if the signal crashed


# A phone confirmation of a new IBAN is trusted for this many days, then the IBAN is
# "new" again and must be re-verified. Reference IBANs without a confirmation date
# (seed data, bank history) do not expire.
CONFIRMATION_TTL_DAYS = 180


def iban_key(iban: str) -> str:
    """Stable id of an IBAN for confirmed_at.json, so full IBANs stay in one file only."""
    return hashlib.sha256(ib.normalize(iban).encode()).hexdigest()[:24]


def active_confirmed_ibans(sup: dict, today: date) -> list[str]:
    """confirmed_ibans minus the phone confirmations older than CONFIRMATION_TTL_DAYS."""
    stamps = sup.get("confirmed_at", {})
    out = []
    for x in sup.get("confirmed_ibans", []):
        at = stamps.get(iban_key(x))
        if at and (today - date.fromisoformat(at)).days > CONFIRMATION_TTL_DAYS:
            continue
        out.append(x)
    return out


def known_ibans(invoice: dict, ctx: Context) -> set[str]:
    sup = ctx.suppliers.get(invoice["supplier_id"], {})
    known = {ib.normalize(x) for x in active_confirmed_ibans(sup, ctx.pay_day)}
    known |= {ib.normalize(p["iban"]) for p in ctx.supplier_history(invoice["supplier_id"])}
    return known


def details_changed(invoice: dict, ctx: Context, cfg: dict) -> SignalResult:
    """New IBAN for a known supplier (weight 40). With no history, a "yellow" floor."""
    c = cfg["signals"]["details_changed"]
    hist = ctx.supplier_history(invoice["supplier_id"])
    known = known_ibans(invoice, ctx)
    current = ib.normalize(invoice["iban"])
    facts = {"history_payments": len(hist), "known_ibans": len(known),
             "new_iban": bool(known) and current not in known, "no_history": not known}
    if not known or current in known:
        return SignalResult("details_changed", False, facts=facts)
    if len(hist) >= c["min_history"]:
        return SignalResult("details_changed", True, c["weight"],
                            text("details_changed", payments=plural(len(hist), "previous payment")), facts)
    # history shorter than the threshold: no points, but the invoice cannot become green (facts.new_iban)
    return SignalResult("details_changed", False, facts=facts)


def iban_context(invoice: dict, ctx: Context, cfg: dict) -> SignalResult:
    """Different country (20), different bank (5), first payment to this IBAN (10)."""
    w = cfg["signals"]["iban_context"]["weights"]
    current = ib.normalize(invoice["iban"])
    known = known_ibans(invoice, ctx)
    points, parts, facts = 0, [], {}
    if known and current not in known:
        countries = {ib.country(x) for x in known}
        banks = {(ib.country(x), ib.bank_code(x)) for x in known}
        if ib.country(current) not in countries:
            points += w["country"]
            parts.append(text("iban_country_change", country=ib.country(current), countries=", ".join(sorted(countries))))
            facts["country_change"] = True
        elif (ib.country(current), ib.bank_code(current)) not in banks:
            points += w["bank"]
            parts.append(text("iban_bank_change", bank=ib.bank_name(current)))
            facts["bank_change"] = True
    confirmed = {ib.normalize(x) for x in active_confirmed_ibans(ctx.suppliers.get(invoice["supplier_id"], {}), ctx.pay_day)}
    paid_before = current in confirmed or any(
        ib.normalize(p["iban"]) == current for p in ctx.history if p["client_id"] == ctx.client_id)
    if not paid_before:
        points += w["first_payment"]
        parts.append(text("iban_first_payment"))
        facts["first_payment"] = True
    return SignalResult("iban_context", points > 0, points, "; ".join(parts), facts)


def atypical_amount(invoice: dict, ctx: Context, cfg: dict) -> SignalResult:
    """Amount above factor x the median of the last N payments to the supplier (weight 15).

    The median rather than the mean: one unusually large past invoice cannot raise the bar and hide
    an inflated one.
    """
    c = cfg["signals"]["atypical_amount"]
    hist = sorted(ctx.supplier_history(invoice["supplier_id"]), key=lambda p: p["date"])[-c["last_n"]:]
    if len(hist) < c["min_history"]:
        return SignalResult("atypical_amount", False, facts={"history_payments": len(hist)})
    median = q(statistics.median(D(p["amount"]) for p in hist))
    facts = {"median": float(median), "factor": c["factor"]}
    if D(invoice["amount"]) > D(c["factor"]) * median:
        return SignalResult("atypical_amount", True, c["weight"],
                            text("atypical_amount", amount=f"{q(invoice['amount']):,.2f}", median=f"{median:,.2f}"), facts)
    return SignalResult("atypical_amount", False, facts=facts)


# Multilingual on purpose: English, Russian and Greek urgency words, the languages of the
# Cyprus market. These Cyrillic and Greek words are data, not comments.
URGENCY = re.compile(r"\b(urgent|urgently|asap|immediately|today|срочно|сегодня|επείγον|σήμερα|αμέσως)\b",
                     re.IGNORECASE)


def urgency(invoice: dict, ctx: Context, cfg: dict) -> SignalResult:
    """Urgency words in the email the PDF arrived with (weight 10)."""
    mail = ctx.emails.get(invoice.get("email_id") or "", {})
    found = sorted({m.lower() for m in URGENCY.findall(f"{mail.get('subject', '')} {mail.get('body', '')}")})
    if found:
        return SignalResult("urgency", True, cfg["signals"]["urgency"]["weight"],
                            text("urgency"), {"words": found})
    return SignalResult("urgency", False)


def issue_year(inv: dict) -> int | None:
    """Year of the invoice issue date. Jinius: a document is unique by number + issue year."""
    d = str(inv.get("date") or "")[:4]
    return int(d) if d.isdigit() else None


def _paid_same_document(row: dict, year: int | None) -> bool:
    """A history row is the same document when the issue years agree. Rows without the invoice
    date (bank history) count when paid in the issue year or the next one: an invoice is not paid
    before it is issued, and a year later the same number is a new document."""
    if year is None:
        return True
    if row.get("invoice_date"):
        return issue_year({"date": row["invoice_date"]}) == year
    paid = issue_year({"date": row.get("date")})
    return paid is None or paid in (year, year + 1)
def number_key(no: str | None) -> str:
    """Invoice number for comparison: case, spaces and punctuation ignored, so "LBS-2026-324",
    "lbs/2026/324" and "LBS 2026 324" are one document. Leading zeros are kept: "INV-0471" and
    "INV-471" may be different invoices."""
    return re.sub(r"[^0-9A-Z]", "", str(no or "").upper())


def duplicate(invoice: dict, ctx: Context, cfg: dict) -> SignalResult:
    """Repeat invoice. Document identity: buyer + supplier + invoice number (compared by number_key)
    + issue year (Jinius defines document uniqueness as documentNumber + year of issueDate).

    Amount and IBAN are not part of the key: if they differ on the repeat invoice, it is not a new
    invoice but a modified document (a common fraud trick), and it is a stop as well.
    """
    buyer, sid, no = invoice.get("client_id", ctx.client_id), invoice["supplier_id"], invoice["invoice_no"]
    year = issue_year(invoice)
    key = number_key(no)
    ids = [x["id"] for x in ctx.today]
    pos = ids.index(invoice["id"]) if invoice["id"] in ids else len(ids)
    prior = [{"amount": p["amount"], "iban": p["iban"]} for p in ctx.supplier_history(sid)
             if number_key(p["reference"]) == key and p["client_id"] == buyer and p.get("invoice_id") != invoice["id"]
             and _paid_same_document(p, year)]
    prior_today = [x for x in ctx.today[:pos]
                   if x.get("client_id", ctx.client_id) == buyer and x["supplier_id"] == sid
                   and number_key(x["invoice_no"]) == key and issue_year(x) == year]
    if not (prior or prior_today):
        return SignalResult("duplicate", False)
    paid = bool(prior)
    modified = any(D(o["amount"]) != D(invoice["amount"]) or ib.normalize(o["iban"]) != ib.normalize(invoice["iban"])
                   for o in prior + prior_today)
    msg = text("duplicate_paid" if paid else "duplicate_today", no=no,
               modified=text("duplicate_modified") if modified else "")
    return SignalResult("duplicate", True, 0, msg, {"paid_before": paid, "modified": modified,
                                                   "original_id": prior_today[0]["id"] if prior_today else None})


# A phone number needs a phone word in front of it ("tel", "call", ...) or the +357 / 00357 prefix,
# so IBANs, amounts, dates and invoice numbers in the same text are never read as phones.
PHONE_WORD = r"(?:tel(?:ephone)?|phone|call(?:\s+us)?(?:\s+on|\s+at)?|mob(?:ile)?|mobile|τηλ(?:έφωνο)?|whatsapp)"
PHONE = re.compile(rf"(?:{PHONE_WORD}\W{{0,25}}((?:\+|00)?\d[\d \-().]{{6,18}}\d))|((?:\+|00)357[\d \-]{{8,12}}\d)",
                   re.IGNORECASE)


def phone_digits(phone: str) -> str:
    """Comparable phone: digits only, Cypriot country code dropped (CY numbers are 8 digits)."""
    d = re.sub(r"\D", "", phone or "")
    for cc in ("00357", "357"):
        if d.startswith(cc) and len(d) - len(cc) == 8:
            return d[len(cc):]
    return d


def phones_in(text_: str) -> set[str]:
    out = set()
    for m in PHONE.finditer(text_ or ""):
        d = phone_digits(m.group(1) or m.group(2))
        if 8 <= len(d) <= 15:
            out.add(d)
    return out


@lru_cache(maxsize=256)
def _pdf_text(path: str, mtime: float) -> str:
    with pdfplumber.open(path) as doc:
        return "\n".join(page.extract_text() or "" for page in doc.pages)


def pdf_text(path: Path) -> str:
    return _pdf_text(str(path), path.stat().st_mtime) if path.exists() else ""


def mask_phone(d: str) -> str:
    return d[-3:]


def phone_mismatch(invoice: dict, ctx: Context, cfg: dict) -> SignalResult:
    """The email or the invoice gives a phone number that is not the supplier's reference number (20).

    Targets the "call us to confirm the new details" trick: the fraudster puts their own number next
    to the new IBAN, and a call to it "confirms" the fraud. Without a reference number there is
    nothing to compare and the signal stays silent (the action already says: not the email's number)."""
    sup = ctx.suppliers.get(invoice.get("supplier_id"), {})
    ref = phone_digits(sup.get("phone") or "")
    if not ref:
        return SignalResult("phone_mismatch", False, facts={"skipped": "no reference phone"})
    mail = ctx.emails.get(invoice.get("email_id") or "", {})
    found = phones_in(f"{mail.get('subject', '')}\n{mail.get('body', '')}")
    if invoice.get("pdf"):
        found |= phones_in(pdf_text(ctx.pdf_path(invoice["pdf"])))
    other = sorted(found - {ref})
    if not other:
        return SignalResult("phone_mismatch", False, facts={"phones": len(found)})
    return SignalResult("phone_mismatch", True, cfg["signals"]["phone_mismatch"]["weight"],
                        text("phone_mismatch", phone=mask_phone(other[0])),
                        {"other_phones": [mask_phone(x) for x in other]})


def days_inclusive(first: date, last: date) -> int:
    return (last - first).days + 1
