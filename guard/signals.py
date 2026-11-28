"""Сигналы по истории платежей и письму. Единый интерфейс: check(invoice, ctx, cfg) -> SignalResult."""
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
    text: str = ""                      # одна фраза для строки объяснения
    facts: dict = field(default_factory=dict)
    origin: str = "rules"               # "rules" или "MOCK"
    error: str | None = None            # заполняет runner, если сигнал упал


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
    """Новый IBAN для известного поставщика (вес 40). Без истории — нижняя граница «жёлтый»."""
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
    # история короче порога: баллов нет, но счёт не станет зелёным (facts.new_iban)
    return SignalResult("details_changed", False, facts=facts)


def iban_context(invoice: dict, ctx: Context, cfg: dict) -> SignalResult:
    """Другая страна (20), другой банк (5), первый платёж на этот IBAN (10)."""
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
    """Сумма выше factor × медиана последних N платежей поставщику (вес 15)."""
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


URGENCY = re.compile(r"\b(urgent|urgently|asap|immediately|today|срочно|сегодня|επείγον|σήμερα|αμέσως)\b",
                     re.IGNORECASE)


def urgency(invoice: dict, ctx: Context, cfg: dict) -> SignalResult:
    """Слова срочности в письме, с которым пришёл PDF (вес 10)."""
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


def duplicate(invoice: dict, ctx: Context, cfg: dict) -> SignalResult:
    """Повторный счёт. Идентичность документа: покупатель + поставщик + номер счёта + год выставления
    (так уникальность документа определяет Jinius: documentNumber + год issueDate).

    Сумма и IBAN в ключ не входят: если они у повторного счёта другие, это не новый счёт,
    а изменённый документ (частый приём мошенников), и он тоже стоп.
    """
    buyer, sid, no = invoice.get("client_id", ctx.client_id), invoice["supplier_id"], invoice["invoice_no"]
    year = issue_year(invoice)
    ids = [x["id"] for x in ctx.today]
    pos = ids.index(invoice["id"]) if invoice["id"] in ids else len(ids)
    prior = [{"amount": p["amount"], "iban": p["iban"]} for p in ctx.supplier_history(sid)
             if p["reference"] == no and p["client_id"] == buyer and p.get("invoice_id") != invoice["id"]
             and _paid_same_document(p, year)]
    prior_today = [{"amount": x["amount"], "iban": x["iban"]} for x in ctx.today[:pos]
                   if x.get("client_id", ctx.client_id) == buyer and x["supplier_id"] == sid
                   and x["invoice_no"] == no and issue_year(x) == year]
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
