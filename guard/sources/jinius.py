"""Jinius invoice sources: the live API (not available yet) and a stub in the format we ASSUME.

The whole dependency on the Jinius invoice format lives in map_jinius_invoice().
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from ..money import D


def map_jinius_invoice(raw: dict) -> dict:
    """Map one Jinius invoice to the Guard invoice format. ASSUMED input shape (no API docs yet):

        {"id": "JIN-6", "invoiceNumber": "NCR-715", "issueDate": "2026-11-24",
         "buyer": {"id": "C-001"},
         "supplier": {"id": "S-NCR", "name": "Nicosia Coffee Roasters Ltd", "iban": "CY.." or null},
         "totalAmount": {"value": "548.00", "currency": "EUR"},
         "_fixture_case": "green_jinius_coffee"}      # generator-only label, absent in real data

    TO VERIFY when the Jinius API appears: field names; whether amounts are strings or numbers
    and use dot decimals; whether the supplier IBAN is present on the invoice at all; whether
    `supplier.id` is stable and matches our supplier reference; the date format; paging and status
    fields (cancelled or already paid invoices must not enter the day).
    """
    supplier = raw.get("supplier") or {}
    total = raw.get("totalAmount") or {}
    inv = {
        "id": raw["id"],
        "client_id": (raw.get("buyer") or {}).get("id"),
        "supplier_id": supplier.get("id"),
        "supplier_name": supplier.get("name"),
        "invoice_no": raw["invoiceNumber"],
        "date": raw.get("issueDate"),
        "amount": float(D(total["value"])),
        "currency": total.get("currency", "EUR"),
        "iban": supplier.get("iban") or None,
        "pdf": None, "email_id": None, "channel": "jinius", "in_jinius": True,
    }
    if raw.get("_fixture_case"):
        inv["case"] = raw["_fixture_case"]
    return inv


class JiniusLiveSource:
    name, origin = "jinius_live", "LIVE"

    def fetch(self, pay_day: date) -> list[dict]:
        raise NotImplementedError("no Jinius API access yet")


class JiniusStubSource:
    """Responses modelled by us (origin MOCK), not a recording of the real service."""
    name, origin = "jinius_stub", "MOCK"

    def __init__(self, root: Path, suppliers: dict[str, dict], path: Path | None = None) -> None:
        self.path = Path(path) if path else Path(root) / "data" / "fixtures" / "jinius_invoices.json"
        self.suppliers = suppliers

    def fetch(self, pay_day: date) -> list[dict]:
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        return [self._with_iban({**map_jinius_invoice(r), "origin": self.origin}) for r in raw["items"]]

    def _with_iban(self, inv: dict) -> dict:
        """An IBAN on the invoice is used as is (pain.001 pays the invoice IBAN, never the reference).
        Only a missing IBAN is filled from the verified supplier record, and the invoice says so."""
        if inv["iban"]:
            return inv
        confirmed = self.suppliers.get(inv["supplier_id"], {}).get("confirmed_ibans") or []
        if confirmed:
            inv["iban"] = confirmed[0]
            inv["anomalies"] = [{"code": "iban_from_reference", "text": "IBAN taken from verified supplier record"}]
        return inv
