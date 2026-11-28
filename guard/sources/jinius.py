"""Jinius invoice sources: the live API (no credentials yet) and a stub in the documented format.

The document shape follows "Jinius API - Technical Guide" (sections "Document payload description",
"Invoice with payments and attached Credit Note", "Invoice / Credit Note Flows and Statuses"):

  * a Document is an Invoice or a CreditNote (`kind`); amounts are numbers (`totalAmount`);
  * the parties are identified by tax fields (`issuerVatNumber`, `issuerTaxIdNumber`,
    `issuerCompanyRegistrationNumber`, the same for `recipient*`), not by a platform id;
  * a Document carries NO payee IBAN: the payer puts the IBAN into the Remittance file, so
    Guard pays the supplier's verified reference IBAN;
  * `documents` lists related documents: credit notes attached to an invoice (id and number only;
    the amount lives on the credit note itself);
  * `payments` lists payments already made against the invoice.

ASSUMED (the guide points to the Postman collection, which we do not have): the wrapper of a list
response (`items` + `pageResponse`) and the endpoints. Only JiniusLiveSource would change.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from ..money import D, q

# Invoices in these statuses never enter the payment day.
CLOSED_INVOICE = {"Paid", "Rejected", "Voided"}
# Only an approved credit note reduces what we pay. Settled / Reserved ones were already used in
# another settlement; Created ones are not approved yet; Voided ones do not count.
USABLE_CREDIT_NOTE = {"Approved"}
TAX_FIELDS = ("VatNumber", "TaxIdNumber", "CompanyRegistrationNumber")


def _tax(raw: dict, party: str) -> set[str]:
    return {str(raw[f"{party}{f}"]).strip().upper() for f in TAX_FIELDS if raw.get(f"{party}{f}")}


def _party_index(parties: dict[str, dict]) -> dict[str, str]:
    """Tax number -> our id, for suppliers and the client (fields vat / tax_id / company_reg)."""
    out = {}
    for pid, p in parties.items():
        for key in ("vat", "tax_id", "company_reg"):
            if p.get(key):
                out[str(p[key]).strip().upper()] = pid
    return out


def _match(tax: set[str], index: dict[str, str]) -> str | None:
    found = {index[t] for t in tax if t in index}
    return found.pop() if len(found) == 1 else None   # no match or conflicting matches: unknown


def map_jinius_invoice(raw: dict, credit_notes: dict[str, dict], suppliers: dict[str, dict],
                       client: dict) -> dict | None:
    """One Jinius Invoice -> one Guard invoice, or None when it is not ours to pay today.

    amount        = what Guard pays: totalAmount - successful payments - approved attached credit notes
    invoice_total = totalAmount of the invoice
    credit_notes  = the approved credit notes deducted, [{"no", "amount"}]
    """
    if raw.get("kind", "Invoice") != "Invoice" or raw.get("status") in CLOSED_INVOICE:
        return None
    if _match(_tax(raw, "recipient"), _party_index({client["id"]: client})) != client["id"]:
        return None   # addressed to another legal entity
    supplier_id = _match(_tax(raw, "issuer"), _party_index(suppliers))
    total = D(raw["totalAmount"])
    paid = sum((D(p.get("amount", 0)) for p in raw.get("payments", []) if p.get("status") == "Successful"),
               Decimal("0"))
    deducted = []
    for ref in raw.get("documents", []):
        cn = credit_notes.get(ref.get("id"))
        if ref.get("kind") == "CreditNote" and cn and cn.get("status") in USABLE_CREDIT_NOTE:
            deducted.append({"no": cn["documentNumber"], "amount": float(q(cn["totalAmount"]))})
    due = q(total - paid - sum((D(c["amount"]) for c in deducted), Decimal("0")))
    if due <= 0:
        return None   # fully paid or covered by credit notes
    sup = suppliers.get(supplier_id, {})
    vat = str(raw.get("issuerVatNumber") or "?")
    return {
        "id": raw["id"],
        "client_id": client["id"],
        "supplier_id": supplier_id or f"VAT:{vat}",
        "supplier_name": sup.get("name") or raw.get("issuerName") or f"Unknown supplier (VAT {vat})",
        "invoice_no": raw["documentNumber"],
        "date": str(raw.get("issueDate", ""))[:10],
        "due_date": str(raw.get("dueDate") or "")[:10] or None,
        "amount": float(due),
        "invoice_total": float(q(total)),
        "paid_before": float(q(paid)),
        "credit_notes": deducted,
        "currency": raw.get("currency") or "EUR",
        "iban": None,          # filled from the verified supplier record by the source
        "pdf": None, "email_id": None, "channel": "jinius", "in_jinius": True,
        **({"case": raw["_fixture_case"]} if raw.get("_fixture_case") else {}),
    }


class JiniusLiveSource:
    """Real Jinius Invoice API. Not implemented: no credentials and no endpoint list (Postman collection)."""
    name, origin = "jinius_live", "LIVE"

    def fetch(self, pay_day: date) -> list[dict]:
        raise NotImplementedError("no Jinius API access yet")


class JiniusStubSource:
    """Responses modelled by us (origin MOCK) in the documented Document format, not a recording."""
    name, origin = "jinius_stub", "MOCK"

    def __init__(self, root: Path, suppliers: dict[str, dict], path: Path | None = None,
                 client: dict | None = None) -> None:
        self.root = Path(root)
        self.path = Path(path) if path else self.root / "data" / "fixtures" / "jinius_invoices.json"
        self.suppliers = suppliers
        self.client = client

    def _client(self) -> dict:
        if self.client is None:
            sup = json.loads((self.root / "data" / "fixtures" / "suppliers.json").read_text(encoding="utf-8"))
            self.client = sup["client"]
        return self.client

    def fetch(self, pay_day: date) -> list[dict]:
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        notes = {cn["id"]: cn for cn in raw.get("creditNotes", {}).get("items", [])}
        out = []
        for doc in raw["invoices"]["items"]:
            inv = map_jinius_invoice(doc, notes, self.suppliers, self._client())
            if inv:
                out.append(self._with_iban({**inv, "origin": self.origin}))
        return out

    def _with_iban(self, inv: dict) -> dict:
        """A Jinius document has no IBAN: pay the supplier's verified reference IBAN. An unknown
        supplier, or one without a verified IBAN, stays without one: the checks make that yellow."""
        confirmed = self.suppliers.get(inv["supplier_id"], {}).get("confirmed_ibans") or []
        if confirmed:
            inv["iban"] = confirmed[0]
            inv["iban_source"] = "reference"
        return inv
