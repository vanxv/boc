"""Signal from the bank's client base.

If a "new" IBAN was seen over the last N days at several other bank clients, coming from
different suppliers, it looks like a mule account (weight 40).

MOCK: the Jinius test environment has no data on other clients, so ctx.network comes from
data/mock/network_payments.json. The result is tagged origin="MOCK" and the UI shows a
"MOCK" badge. Names of other clients are never exposed, only counts.

Design highlight: privacy by construction. The signal returns aggregate counts and dates only,
so cross-client intelligence protects every client without leaking any client's data.
"""
from __future__ import annotations

from datetime import date, timedelta

from . import iban as ib
from .data import Context
from .signals import SignalResult, days_inclusive
from .texts import MOCK_MARK, plural, text


def network(invoice: dict, ctx: Context, cfg: dict) -> SignalResult:
    c = cfg["signals"]["network"]
    current = ib.normalize(invoice["iban"])
    since = ctx.pay_day - timedelta(days=c["window_days"])
    hits = [p for p in ctx.network
            if ib.normalize(p["iban"]) == current
            and p["client_id"] != ctx.client_id
            and since <= date.fromisoformat(p["date"]) <= ctx.pay_day]
    # Payments to the same supplier at other clients are normal and are not counted.
    # Design highlight: this exclusion is what keeps a legitimate bank change (the supplier's
    # new IBAN, already used by its other customers) from being mistaken for a mule account.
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
    mark = MOCK_MARK if ctx.network_origin == "MOCK" else ""
    msg = text("network", clients=plural(len(clients), "other client"), days=plural(facts["days"], "day"),
               mark=mark) if fired else ""
    return SignalResult("network", fired, c["weight"] if fired else 0, msg, facts, origin=ctx.network_origin)
