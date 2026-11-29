"""Loading data from local JSON files (core source C2).

Payments of other bank clients are MOCK (data/mock/network_payments.json): the Jinius test
environment has no multi-client data.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class Context:
    """Everything the signals need to check one invoice.

    Signals get all their inputs through this object and there is no global state, so any check
    can be tested with a hand-built Context.
    """
    client_id: str
    pay_day: date
    client: dict                             # buyer record: tax ids and the BoC account that pays
    suppliers: dict[str, dict]
    history: list[dict]                      # our client's payments (BoC statement)
    emails: dict[str, dict]
    previous_pdfs: dict[str, Path]           # the supplier's most recent previous invoice
    network: list[dict]                      # MOCK: payments of other clients
    network_origin: str = "MOCK"
    today: list[dict] = field(default_factory=list)  # all invoices of the payment day (for duplicates)
    root: Path = ROOT
    jinius_origin: str | None = None

    def supplier_history(self, supplier_id: str) -> list[dict]:
        return [p for p in self.history if p["supplier_id"] == supplier_id and p["client_id"] == self.client_id]

    def pdf_path(self, rel: str) -> Path:
        return self.root / rel


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def load(root: Path = ROOT) -> tuple[Context, list[dict]]:
    fix, mock = root / "data" / "fixtures", root / "data" / "mock"
    sup = _read(fix / "suppliers.json")
    today = _read(fix / "invoices_today.json")
    net = _read(mock / "network_payments.json")
    ctx = Context(
        client_id=sup["client"]["id"],
        client=sup["client"],
        pay_day=date.fromisoformat(today["pay_day"]),
        suppliers={s["id"]: s for s in sup["suppliers"]},
        history=_read(fix / "payments_history.json"),
        emails={e["id"]: e for e in _read(fix / "emails.json")},
        previous_pdfs={p["supplier_id"]: root / p["pdf"] for p in sup["previous_invoices"]},
        network=net["payments"],
        network_origin=net.get("origin", "MOCK"),
        today=today["invoices"],
        root=root,
    )
    return ctx, today["invoices"]
