"""Reconcile invoices with the bank statement. Display only: it never changes a payment status.

An invoice is matched by a DEBIT row with the same currency and amount whose reference contains
the invoice number (case, spaces and punctuation ignored). Covers invoices the owner pays by hand
in 1bank and those Guard sent through Remittance (a paid one missing from the statement is flagged).
"""
from __future__ import annotations

import re

from .money import q
from .payment import CANCELLED, PAID, Ledger

MATCHED, AMBIGUOUS, UNMATCHED = "matched", "ambiguous", "unmatched"


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _debit(row: dict) -> bool:
    return str(row.get("direction") or "").upper().startswith("D")


def reconcile(invoices: list[dict], ledger: Ledger, rows: list[dict]) -> dict:
    debits = [r for r in rows if _debit(r) and r.get("amount") is not None]
    used: set[int] = set()
    items = []
    for inv in invoices:
        status = ledger.of(inv)
        if status == CANCELLED:
            continue
        no = _norm(inv["invoice_no"])
        hits = [n for n, r in enumerate(debits)
                if r.get("currency") == inv["currency"] and q(r["amount"]) == q(inv["amount"])
                and no and no in _norm(r.get("reference"))]
        used.update(hits)
        match = MATCHED if len(hits) == 1 else AMBIGUOUS if hits else UNMATCHED
        items.append({
            "id": inv["id"], "invoice_no": inv["invoice_no"], "payment_status": status,
            "match": match, "date": debits[hits[0]]["date"] if hits else None,
            # Guard says paid, the bank shows nothing: the one case that needs a human at once
            "alert": status == PAID and match == UNMATCHED,
        })
    unexplained = [r for n, r in enumerate(debits) if n not in used]
    return {"items": items, "unexplained_debits": len(unexplained),
            "summary": {k: sum(1 for i in items if i["match"] == k) for k in (MATCHED, AMBIGUOUS, UNMATCHED)}}
