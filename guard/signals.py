"""Signals from payment history and the email. One interface: check(invoice, ctx, cfg) -> SignalResult.

Design highlight: every signal has the same signature and returns the same small result type, so
a new check is one function plus one entry in risk.SIGNALS, with no change to the scoring engine.
"""
from __future__ import annotations

import hashlib
import re
import statistics
from dataclasses import dataclass, field
from datetime import date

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

    Design highlight: the median, not the mean, so one unusually large past invoice cannot raise
    the bar and hide an inflated one.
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


def duplicate(invoice: dict, ctx: Context, cfg: dict) -> SignalResult:
    """Repeat invoice. Document identity: buyer + supplier + invoice number.

    Amount and IBAN are not part of the key: if they differ on the repeat invoice, it is not a new
    invoice but a modified document (a common fraud trick), and it is a stop as well.
    """
    buyer, sid, no = invoice.get("client_id", ctx.client_id), invoice["supplier_id"], invoice["invoice_no"]
    ids = [x["id"] for x in ctx.today]
    pos = ids.index(invoice["id"]) if invoice["id"] in ids else len(ids)
    prior = [{"amount": p["amount"], "iban": p["iban"]} for p in ctx.supplier_history(sid)
             if p["reference"] == no and p["client_id"] == buyer and p.get("invoice_id") != invoice["id"]]
    prior_today = [{"amount": x["amount"], "iban": x["iban"]} for x in ctx.today[:pos]
                   if x.get("client_id", ctx.client_id) == buyer and x["supplier_id"] == sid
                   and x["invoice_no"] == no]
    if not (prior or prior_today):
        return SignalResult("duplicate", False)
    paid = bool(prior)
    modified = any(D(o["amount"]) != D(invoice["amount"]) or ib.normalize(o["iban"]) != ib.normalize(invoice["iban"])
                   for o in prior + prior_today)
    msg = text("duplicate_paid" if paid else "duplicate_today", no=no,
               modified=text("duplicate_modified") if modified else "")
    return SignalResult("duplicate", True, 0, msg, {"paid_before": paid, "modified": modified})


def days_inclusive(first: date, last: date) -> int:
    return (last - first).days + 1
