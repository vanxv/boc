"""The remittance advice file Jinius Remittance takes (Jinius Remittance Management Feature Info,
Jinius API Technical Guide, "Remittance advice file"). JSON is Jinius' own format; XML is ISO 20022
pain.001.001.03 with the extra fields Jinius needs to tell the supplier which invoices were paid.

One payment per supplier and IBAN, carrying its invoices. Rules from the guide that the builder keeps:
  * remittanceAdviceId / MsgId: unique per file (max 35); the same id may be submitted again only
    after Jinius reported all its payments Failed (see payment.next_batch_id);
  * paymentReference / EndToEndId: unique across all files, letters, digits and "-" (max 35);
  * the debtor is a Bank of Cyprus account number, digits only;
  * the supplier is identified by 2 of 3 tax ids (TIN, VAT, company registration number) plus an email;
  * amounts: EUR, 2 decimals; the header totals equal the sum of the payments exactly (Decimal);
  * missing values are left out entirely, never sent empty;
  * file name: YYYYMMDD_BatchNo_{2-3 initials of the company name}.

Checked against the live POST /v3/remittances/filevalidation (Jinius Integration Environment,
29.11.2026): the JSON file and the XML file with CdtrAcct/Nm are ValidationSuccessful.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from . import iban as ib
from .data import Context
from .money import D, fmt

NS = "urn:iso:std:iso:20022:tech:xsd:pain.001.001.03"
FORMATS = ("json", "xml")
MAX_REF = 35
LOCAL = ZoneInfo("Europe/Nicosia")   # file times and the execution date are the payer's local ones
_NOT_NAME = {"LTD", "LIMITED", "LLC", "PLC", "CO", "AND", "&", "OF", "THE"}
_MONEY = re.compile(r'("(?:amount|discount|totalAmount)":)"(-?\d+\.\d{2})"')
TAX_KEYS = (("tin", "taxIdentificationNumber"), ("vat_number", "vatNumber"),
            ("company_reg_no", "companyRegistrationNumber"))


@dataclass
class RemittanceFile:
    name: str
    content: str
    media_type: str
    advice_id: str
    refs: dict[str, list[str]] = field(default_factory=dict)   # paymentReference -> Herkos invoice ids
    total: Decimal = Decimal("0")


def initials(company: str) -> str:
    """'Andreas Food Distribution Ltd' -> 'AFD' (2-3 letters, legal suffixes skipped)."""
    words = [w for w in re.findall(r"[A-Za-z]+", company or "") if w.upper() not in _NOT_NAME]
    out = "".join(w[0] for w in words)[:3].upper()
    return out if len(out) >= 2 else (out + "X")[:2] if out else "XX"


def file_name(created: datetime, advice_id: str, company: str, kind: str) -> str:
    return f"{created:%Y%m%d}_{advice_id}_{initials(company)}.{kind}"


def payment_reference(advice_id: str, attempt: int, n: int) -> str:
    """Unique for every payment of every file: the advice id, the attempt and the position."""
    ref = f"{advice_id}-{attempt}{n:02d}"
    if len(ref) > MAX_REF or not re.fullmatch(r"[A-Za-z0-9-]+", ref):
        raise ValueError(f"payment reference {ref!r} breaks the Jinius rules")
    return ref


def buyer_reference(inv: dict) -> str:
    """Our reference for the invoice (Herkos is the buyer's system), at most 35 characters."""
    for ref in (inv["id"], (inv.get("jinius_id") or "").replace("-", "")):
        if ref and len(ref) <= MAX_REF:
            return ref
    return inv["id"][-MAX_REF:]


def supplier_problem(sup: dict) -> str | None:
    """Why Jinius would reject a payment to this supplier, before we send the file."""
    if sum(1 for ours, _ in TAX_KEYS if (sup.get(ours) or "").strip()) < 2:
        return "supplier_tax_ids_missing"
    if not (sup.get("email") or "").strip():
        return "supplier_email_missing"
    return None


def debtor_problem(client: dict) -> str | None:
    acc = str(client.get("boc_account_number") or "")
    return None if acc.isascii() and acc.isdigit() else "debtor_account_missing"


def _groups(invoices: list[dict]) -> list[list[dict]]:
    """One payment per supplier and IBAN, in the order the invoices came."""
    groups: dict[tuple, list[dict]] = {}
    for inv in invoices:
        groups.setdefault((inv["supplier_id"], ib.normalize(inv["iban"])), []).append(inv)
    return list(groups.values())


def _money(x) -> str:
    return fmt(x)      # becomes a bare JSON number with exactly 2 decimals


def build(invoices: list[dict], ctx: Context, advice_id: str, created: datetime, kind: str = "json",
          attempt: int = 1, execution: date | None = None) -> RemittanceFile:
    if kind not in FORMATS:
        raise ValueError(f"remittance format must be one of {FORMATS}, got {kind!r}")
    if created.tzinfo is not None:
        created = created.astimezone(LOCAL)   # 22:30 UTC is already tomorrow in Nicosia
    execution = execution or max(ctx.pay_day, created.date())   # Jinius: current or future date
    payments = []
    for n, group in enumerate(_groups(invoices), start=1):
        ref = payment_reference(advice_id, attempt, n)
        payments.append((ref, group, sum((D(x["amount"]) for x in group), Decimal("0"))))
    total = sum((p[2] for p in payments), Decimal("0"))
    builder = _json if kind == "json" else _xml
    content = builder(payments, ctx, advice_id, created, execution, total)
    return RemittanceFile(
        name=file_name(created, advice_id, ctx.client.get("name", ""), kind), content=content,
        media_type="application/json" if kind == "json" else "application/xml", advice_id=advice_id,
        refs={ref: [x["id"] for x in group] for ref, group, _ in payments}, total=total)


def _supplier(ctx: Context, inv: dict) -> dict:
    return ctx.suppliers.get(inv["supplier_id"]) or {}


def _json(payments, ctx: Context, advice_id: str, created: datetime, execution: date, total: Decimal) -> str:
    body = {
        "groupHeader": {"remittanceAdviceId": advice_id, "creationDateTime": f"{created:%Y-%m-%dT%H:%M:%S}",
                        "executionDate": execution.isoformat(), "numberOfPayments": len(payments),
                        "totalAmount": _money(total)},
        "payments": [],
    }
    for ref, group, amount in payments:
        first, sup = group[0], _supplier(ctx, group[0])
        body["payments"].append(_compact({
            "paymentDetails": {
                "debtorDetails": {"accountNumber": str(ctx.client["boc_account_number"])},
                "creditorDetails": {"iban": ib.normalize(first["iban"]), "creditorName": first["supplier_name"]},
                "amount": _money(amount), "currency": first["currency"], "paymentReference": ref,
            },
            "supplier": {**{theirs: sup.get(ours) for ours, theirs in TAX_KEYS},
                         "companyName": sup.get("name") or first["supplier_name"], "email": sup.get("email")},
            "invoices": [{"buyerReferenceNumber": buyer_reference(x), "supplierInvoiceNumber": x["invoice_no"],
                          "amount": _money(x["amount"]), "currency": x["currency"], "discount": _money(0),
                          "issueDate": x.get("date")} for x in group],
        }))
    return _MONEY.sub(r"\1\2", json.dumps(body, ensure_ascii=False, separators=(",", ":")))


def _compact(obj):
    """Drop None and empty values: Jinius wants missing fields absent, not empty."""
    if isinstance(obj, dict):
        out = {k: _compact(v) for k, v in obj.items()}
        return {k: v for k, v in out.items() if v not in (None, "", {}, [])}
    if isinstance(obj, list):
        return [_compact(v) for v in obj]
    return obj


def _xml(payments, ctx: Context, advice_id: str, created: datetime, execution: date, total: Decimal) -> str:
    ET.register_namespace("", NS)
    q = lambda t: f"{{{NS}}}{t}"

    def sub(parent, tag, text=None, **attrs):
        el = ET.SubElement(parent, q(tag), **attrs)
        if text is not None:
            el.text = str(text)
        return el

    client = ctx.client
    root = ET.Element(q("Document"))
    init = sub(root, "CstmrCdtTrfInitn")
    hdr = sub(init, "GrpHdr")
    sub(hdr, "MsgId", advice_id)
    sub(hdr, "CreDtTm", f"{created:%Y-%m-%dT%H:%M:%S}")
    sub(hdr, "NbOfTxs", len(payments))
    sub(hdr, "CtrlSum", fmt(total))
    sub(sub(hdr, "InitgPty"), "Nm", client.get("name"))
    pmt = sub(init, "PmtInf")
    sub(pmt, "PmtInfId", advice_id)
    sub(pmt, "PmtMtd", "TRF")
    sub(pmt, "NbOfTxs", len(payments))
    sub(pmt, "CtrlSum", fmt(total))
    sub(pmt, "ReqdExctnDt", execution.isoformat())
    sub(sub(pmt, "Dbtr"), "Nm", client.get("name"))
    sub(sub(sub(pmt, "DbtrAcct"), "Id"), "IBAN", ib.normalize(client.get("iban")))
    sub(sub(sub(pmt, "DbtrAgt"), "FinInstnId"), "BIC", client.get("bic") or "BCYPCY2N")
    for ref, group, amount in payments:
        first, sup = group[0], _supplier(ctx, group[0])
        tx = sub(pmt, "CdtTrfTxInf")
        sub(sub(tx, "PmtId"), "EndToEndId", ref)
        sub(sub(tx, "Amt"), "InstdAmt", fmt(amount), Ccy=first["currency"])
        cdtr = sub(tx, "Cdtr")
        sub(cdtr, "Nm", (sup.get("name") or first["supplier_name"])[:70])
        org = sub(sub(cdtr, "Id"), "OrgId")
        for ours, theirs in TAX_KEYS:
            if sup.get(ours):
                othr = sub(org, "Othr")
                sub(othr, "Id", theirs)
                sub(sub(othr, "SchmeNm"), "Prtry", sup[ours])
        if sup.get("email"):
            sub(sub(cdtr, "CtctDtls"), "EmailAdr", sup["email"])
        acct = sub(tx, "CdtrAcct")
        sub(sub(acct, "Id"), "IBAN", ib.normalize(first["iban"]))
        sub(acct, "Nm", first["supplier_name"][:70])     # "Creditor Beneficiary Name": Jinius requires it
        rmt = sub(tx, "RmtInf")
        for x in group:
            strd = sub(rmt, "Strd")
            doc = sub(strd, "RfrdDocInf")
            sub(doc, "Nb", buyer_reference(x))
            if x.get("date"):
                sub(doc, "RltdDt", x["date"])
            sub(sub(strd, "RfrdDocAmt"), "DuePyblAmt", fmt(x["amount"]), Ccy=x["currency"])
            sub(sub(strd, "CdtrRefInf"), "Ref", x["invoice_no"])
    return ET.tostring(root, encoding="unicode")
