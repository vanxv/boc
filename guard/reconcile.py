"""Reconcile invoices with the bank statement. Display only: it never changes a payment status.

An invoice is matched by a DEBIT row with the same currency and amount whose reference contains
the invoice number (case, spaces and punctuation ignored). Covers invoices the owner pays by hand
in 1bank and those Herkos sent through Remittance (a paid one missing from the statement is flagged).
"""
from __future__ import annotations

import re

from .money import q
from .payment import CANCELLED, PAID, Ledger, execution_origin

MATCHED, AMBIGUOUS, UNMATCHED = "matched", "ambiguous", "unmatched"


def _reference_matches(number: str, reference: str) -> bool:
    chars = re.findall(r"[a-z0-9]", (number or "").lower())
    pattern = r"(?<![a-z0-9])" + r"[^a-z0-9]*".join(chars) + r"(?![a-z0-9])"
    return bool(chars and re.search(pattern, (reference or "").lower()))


def _debit(row: dict) -> bool:
    return str(row.get("direction") or "").upper().startswith("D")


def reconcile(invoices: list[dict], ledger: Ledger, rows: list[dict]) -> dict:
    debits = [r for r in rows if _debit(r) and r.get("amount") is not None]
    candidates = []
    counts: dict[int, int] = {}
    items = []
    for inv in invoices:
        status = ledger.of(inv)
        if status == CANCELLED:
            continue
        hits = [n for n, r in enumerate(debits)
                if r.get("currency") == inv["currency"] and q(r["amount"]) == q(inv["amount"])
                and (not inv.get("date") or (r.get("date") and r["date"][:10] >= inv["date"][:10]))
                and _reference_matches(inv["invoice_no"], r.get("reference"))]
        candidates.append((inv, status, hits))
        for n in hits:
            counts[n] = counts.get(n, 0) + 1
    for inv, status, hits in candidates:
        match = MATCHED if len(hits) == 1 and counts[hits[0]] == 1 else AMBIGUOUS if hits else UNMATCHED
        origin = execution_origin(inv, ledger)
        items.append({
            "id": inv["id"], "invoice_no": inv["invoice_no"], "payment_status": status,
            "match": match, "date": debits[hits[0]]["date"] if match == MATCHED else None,
            # Herkos says paid, the bank shows nothing: the one case that needs a human at once
            "execution_origin": origin,
            "alert": status == PAID and match == UNMATCHED and origin != "MOCK",
        })
    unexplained = [r for n, r in enumerate(debits) if n not in counts]
    return {"items": items, "unexplained_debits": len(unexplained),
            "summary": {k: sum(1 for i in items if i["match"] == k) for k in (MATCHED, AMBIGUOUS, UNMATCHED)}}
