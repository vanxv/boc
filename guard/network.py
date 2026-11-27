"""Сигнал по клиентской базе банка.

Если «новый» IBAN за последние N дней встречался у нескольких других клиентов банка
от разных поставщиков — это похоже на счёт-мул (вес 40).

MOCK: в тестовой среде Jinius нет данных других клиентов, поэтому ctx.network берётся
из data/mock/network_payments.json. Результат помечается origin="MOCK", а интерфейс
показывает плашку «MOCK». Имена других клиентов наружу не отдаются — только числа.
"""
from __future__ import annotations

from datetime import date, timedelta

from . import iban as ib
from .data import Context
from .signals import SignalResult, days_inclusive


def _clients(n: int) -> str:
    return f"{n} other client" + ("" if n == 1 else "s")


def _days(n: int) -> str:
    return f"{n} day" + ("" if n == 1 else "s")


def network(invoice: dict, ctx: Context, cfg: dict) -> SignalResult:
    c = cfg["signals"]["network"]
    current = ib.normalize(invoice["iban"])
    since = ctx.pay_day - timedelta(days=c["window_days"])
    hits = [p for p in ctx.network
            if ib.normalize(p["iban"]) == current
            and p["client_id"] != ctx.client_id
            and since <= date.fromisoformat(p["date"]) <= ctx.pay_day]
    # Платежи тому же поставщику у других клиентов — норма, их не считаем.
    own = (invoice.get("supplier_name") or "").strip().lower()
    other = [p for p in hits if (p.get("supplier_name") or "").strip().lower() != own]
    clients = {p["client_id"] for p in other}
    suppliers = {(p.get("supplier_name") or "").strip().lower() for p in other}
    facts = {"matches": len(other), "clients": len(clients), "suppliers": len(suppliers),
             "window_days": c["window_days"], "same_supplier_matches": len(hits) - len(other)}
    if other:
        dates = sorted(date.fromisoformat(p["date"]) for p in other)
        facts["days"] = days_inclusive(dates[0], dates[-1])
        facts["first"], facts["last"] = dates[0].isoformat(), dates[-1].isoformat()
    fired = len(clients) >= c["min_clients"] and len(suppliers) >= c["min_suppliers"]
    mark = " (MOCK)" if ctx.network_origin == "MOCK" else ""
    text = f"this IBAN was seen at {_clients(len(clients))} within {_days(facts['days'])}{mark}" if fired else ""
    return SignalResult("network", fired, c["weight"] if fired else 0, text, facts, origin=ctx.network_origin)
