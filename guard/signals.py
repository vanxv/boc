"""Сигналы по истории платежей и письму. Единый интерфейс: check(invoice, ctx, cfg) -> SignalResult."""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from datetime import date

from . import iban as ib
from .data import Context
from .money import D, q


@dataclass
class SignalResult:
    id: str
    fired: bool
    points: int = 0
    text: str = ""                      # одна фраза для строки объяснения
    facts: dict = field(default_factory=dict)
    origin: str = "rules"               # "rules" или "MOCK"
    error: str | None = None            # заполняет runner, если сигнал упал


def known_ibans(invoice: dict, ctx: Context) -> set[str]:
    sup = ctx.suppliers.get(invoice["supplier_id"], {})
    known = {ib.normalize(x) for x in sup.get("confirmed_ibans", [])}
    known |= {ib.normalize(p["iban"]) for p in ctx.supplier_history(invoice["supplier_id"])}
    return known


def _plural_payments(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} прошлым платежом"
    return f"{n} прошлыми платежами"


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
                            f"IBAN не совпадает с {_plural_payments(len(hist))} этому поставщику", facts)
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
            parts.append(f"IBAN в другой стране ({ib.country(current)}), раньше — только {', '.join(sorted(countries))}")
            facts["country_change"] = True
        elif (ib.country(current), ib.bank_code(current)) not in banks:
            points += w["bank"]
            parts.append(f"другой банк ({ib.bank_name(current)})")
            facts["bank_change"] = True
    confirmed = {ib.normalize(x) for x in ctx.suppliers.get(invoice["supplier_id"], {}).get("confirmed_ibans", [])}
    paid_before = current in confirmed or any(
        ib.normalize(p["iban"]) == current for p in ctx.history if p["client_id"] == ctx.client_id)
    if not paid_before:
        points += w["first_payment"]
        parts.append("первый платёж на этот IBAN")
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
                            f"сумма €{q(invoice['amount']):,.2f} выше обычной (медиана €{median:,.2f})", facts)
    return SignalResult("atypical_amount", False, facts=facts)


URGENCY = re.compile(r"\b(urgent|urgently|asap|immediately|today|срочно|сегодня|επείγον|σήμερα|αμέσως)\b",
                     re.IGNORECASE)


def urgency(invoice: dict, ctx: Context, cfg: dict) -> SignalResult:
    """Слова срочности в письме, с которым пришёл PDF (вес 10)."""
    mail = ctx.emails.get(invoice.get("email_id") or "", {})
    found = sorted({m.lower() for m in URGENCY.findall(f"{mail.get('subject', '')} {mail.get('body', '')}")})
    if found:
        return SignalResult("urgency", True, cfg["signals"]["urgency"]["weight"],
                            "в письме торопят с оплатой", {"words": found})
    return SignalResult("urgency", False)


def duplicate(invoice: dict, ctx: Context, cfg: dict) -> SignalResult:
    """Повторный счёт. Идентичность документа: покупатель + поставщик + номер счёта.

    Сумма и IBAN в ключ не входят: если они у повторного счёта другие, это не новый счёт,
    а изменённый документ (частый приём мошенников), и он тоже стоп.
    """
    buyer, sid, no = invoice.get("client_id", ctx.client_id), invoice["supplier_id"], invoice["invoice_no"]
    ids = [x["id"] for x in ctx.today]
    pos = ids.index(invoice["id"]) if invoice["id"] in ids else len(ids)
    prior = [{"amount": p["amount"], "iban": p["iban"]} for p in ctx.supplier_history(sid)
             if p["reference"] == no and p["client_id"] == buyer]
    prior_today = [{"amount": x["amount"], "iban": x["iban"]} for x in ctx.today[:pos]
                   if x.get("client_id", ctx.client_id) == buyer and x["supplier_id"] == sid
                   and x["invoice_no"] == no]
    if not (prior or prior_today):
        return SignalResult("duplicate", False)
    paid = bool(prior)
    modified = any(D(o["amount"]) != D(invoice["amount"]) or ib.normalize(o["iban"]) != ib.normalize(invoice["iban"])
                   for o in prior + prior_today)
    where = "уже оплачен" if paid else "сегодня пришёл второй раз"
    text = f"счёт {no} {where}" + (", но сумма или IBAN в нём изменены" if modified else "")
    return SignalResult("duplicate", True, 0, text, {"paid_before": paid, "modified": modified})


def days_inclusive(first: date, last: date) -> int:
    return (last - first).days + 1
