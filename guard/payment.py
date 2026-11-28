"""Payment: the backend alone decides what may be paid. The list of ids from the browser is only a request.

Two distinct mechanisms (do not confuse them):
  * invoice duplicate: the stable document identity (buyer + supplier + number), see signals.duplicate;
  * repeated execution of a transfer: batch_id and EndToEndId, see Ledger.

Every id is re-assessed on the server at the moment of payment, so a tampered or stale browser
cannot get a red or yellow invoice into a payment file.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree as ET

from . import iban as ib
from .data import Context
from .money import D, fmt
from .risk import assess
from .signals import iban_key, number_key

PENDING, PAID, UNPAID, UNKNOWN, CANCELLED = "pending", "paid", "unpaid", "unknown", "cancelled"
# unknown: the submission was not confirmed (timeout, dropped connection). The money may have left, so we do
# not resend until a human reconciles with 1bank. There is no automatic unknown -> unpaid transition.
# An ambiguous outcome is therefore never retried automatically, which rules out a double payment.

# Only Jinius invoices are paid through Jinius Remittance. PDF invoices from email are paid by the owner
# in 1bank (where VoP also applies), until Jinius confirms that Remittance can pay suppliers outside the platform.
REMITTANCE_CHANNELS = {"jinius"}
ALLOWED_CURRENCIES = {"EUR"}   # pain.001 here is SEPA only
NS = "urn:iso:std:iso:20022:tech:xsd:pain.001.001.03"


def doc_key(inv: dict) -> tuple[str, str, str]:
    """Invoice identity: buyer + supplier + number. Amount and IBAN are not part of the key."""
    return inv["client_id"], inv["supplier_id"], inv["invoice_no"]


def status_key(inv: dict) -> tuple[str, str, str]:
    """Key of the payment status. Same shape as doc_key, but the invoice id is part of it: an
    original and its duplicate share the document identity yet each has its own status, so
    cancelling the duplicate can never cancel the original."""
    c, s, no = doc_key(inv)
    return c, s, f"{no}#{inv['id']}"


def same_document(a: dict, b: dict) -> bool:
    """Same buyer, supplier and invoice number, the number compared as signals.number_key does
    ("LBS-2026-324" == "LBS/2026/324"). doc_key itself stays raw: it is part of stored status keys."""
    return (a["client_id"], a["supplier_id"]) == (b["client_id"], b["supplier_id"]) \
        and number_key(a["invoice_no"]) == number_key(b["invoice_no"])


def doc_in_flight(inv: dict, ctx: Context, ledger: "Ledger") -> bool:
    """True when ANOTHER invoice with the same document identity is already pending, paid or unknown."""
    return any(x["id"] != inv["id"] and same_document(x, inv)
               and ledger.of(x) in (PENDING, PAID, UNKNOWN) for x in ctx.today)


@dataclass
class Ledger:
    """payment_status by document key, plus the journal. Stored separately from risk_level.

    Risk (what we think of the invoice) and payment status (what happened to the money) are kept
    apart on purpose: re-scoring an invoice never touches the state of a payment.
    """
    status: dict[tuple, str] = field(default_factory=dict)
    batches: dict[str, dict] = field(default_factory=dict)
    journal: list[dict] = field(default_factory=list)
    requests: dict[str, dict] = field(default_factory=dict)  # request_id -> pay() response

    def of(self, inv: dict) -> str:
        return self.status.get(status_key(inv), UNPAID)


def confirm_by_call(ctx: Context, inv: dict, ledger: Ledger) -> None:
    """The "Confirmed by phone" action: the IBAN becomes a reference IBAN. Clears only the warnings about
    payment details (new IBAN, first payment); PDF, network, duplicates and amount are checked as before.

    A call vouches for the account, not for the document: a forged PDF is still caught after the
    IBAN has been confirmed.
    """
    sup = ctx.suppliers[inv["supplier_id"]]
    sup.setdefault("confirmed_ibans", []).append(inv["iban"])
    sup.setdefault("confirmed_at", {})[iban_key(inv["iban"])] = ctx.pay_day.isoformat()  # re-confirm after the TTL
    ledger.journal.append({"event": "confirmed_by_call", "invoice": inv["id"], "iban": ib.masked(inv["iban"])})


def pay(ids: list[str], ctx: Context, ledger: Ledger, batch_id: str | None = None,
        request_id: str | None = None) -> dict:
    """Re-assesses every invoice. Only green invoices not yet paid or submitted go into the file.

    request_id is the client's idempotency key (a UUID created before sending). If the response to
    POST /api/pay was lost (timeout, dropped connection), the client retries with THE SAME request_id or
    calls lookup_request(): the retry returns the stored result and no second batch is created.

    So a flaky network can cost at most a retry, never a second payment.
    """
    if request_id and request_id in ledger.requests:
        return ledger.requests[request_id]
    result = _pay(ids, ctx, ledger, batch_id)
    if request_id:
        ledger.requests[request_id] = result
        ledger.journal.append({"event": "pay_request", "request_id": request_id, "batch_id": result["batch_id"]})
    return result


def lookup_request(request_id: str, ledger: Ledger) -> dict | None:
    """What happened to a payment request whose response the client never received. None: the server never saw it."""
    return ledger.requests.get(request_id)


def _pay(ids: list[str], ctx: Context, ledger: Ledger, batch_id: str | None = None) -> dict:
    by_id = {x["id"]: x for x in ctx.today}
    accepted, rejected = [], []
    # Each gate is independent and every rejection carries a machine-readable reason, which the UI
    # turns into the exact explanation of why an invoice was held back.
    for i in dict.fromkeys(ids):  # collapse duplicates within the request
        inv = by_id.get(i)
        if inv is None:
            rejected.append({"id": i, "reason": "unknown_invoice"}); continue
        if ledger.of(inv) != UNPAID:
            rejected.append({"id": i, "reason": f"payment_status_{ledger.of(inv)}"}); continue
        if doc_in_flight(inv, ctx, ledger) or any(same_document(a, inv) for a in accepted):
            rejected.append({"id": i, "reason": "duplicate_document_in_flight"}); continue
        bad = invalid_amount_or_currency(inv)
        if bad:
            rejected.append({"id": i, "reason": bad}); continue
        d = assess(inv, ctx)
        if d.level != "green":
            rejected.append({"id": i, "reason": f"risk_{d.level}"}); continue
        if inv.get("channel") not in REMITTANCE_CHANNELS:
            rejected.append({"id": i, "reason": "channel_email_pdf_pay_in_1bank"}); continue
        accepted.append(inv)
    if not accepted:
        return {"batch_id": None, "accepted": [], "rejected": rejected, "xml": None}
    batch_id = batch_id or "B-" + hashlib.sha1("|".join(sorted(x["id"] for x in accepted)).encode()).hexdigest()[:10]
    xml = build_pain001(accepted, ctx, batch_id)
    for inv in accepted:
        ledger.status[status_key(inv)] = PENDING
    ledger.batches[batch_id] = {"status": "submitted", "ids": [x["id"] for x in accepted]}
    ledger.journal.append({"event": "batch_submitted", "batch_id": batch_id, "ids": [x["id"] for x in accepted]})
    return {"batch_id": batch_id, "accepted": [x["id"] for x in accepted], "rejected": rejected, "xml": xml}


def invalid_amount_or_currency(inv: dict) -> str | None:
    """Hard gate at the payment point, independent of risk scoring: amount must be a finite
    number > 0 and the currency one we can put into a SEPA pain.001."""
    try:
        amount = D(inv.get("amount"))
    except (InvalidOperation, ValueError):
        return "invalid_amount"
    if not amount.is_finite() or amount <= 0:
        return "invalid_amount"
    if inv.get("currency") not in ALLOWED_CURRENCIES:
        return "unsupported_currency"
    return None


def confirm(ctx: Context, inv: dict, ledger: Ledger) -> None:
    """The "Confirmed by phone" button: only for a yellow invoice that has not been submitted yet.
    Not for cancelled, pending, paid or unknown invoices; not for red or green ones."""
    status = ledger.of(inv)
    if status != UNPAID:
        raise ValueError(f"payment_status_{status}")
    level = assess(inv, ctx).level
    if level != "yellow":
        raise ValueError(f"risk_{level}")
    confirm_by_call(ctx, inv, ledger)


def cancel(ctx: Context, inv: dict, ledger: Ledger) -> None:
    """The "Do not pay" action: the owner rejects a red or yellow invoice. Irreversible."""
    status = ledger.of(inv)
    if status != UNPAID:
        raise ValueError(f"payment_status_{status}")
    level = assess(inv, ctx).level
    if level == "green":
        raise ValueError("risk_green")
    ledger.status[status_key(inv)] = CANCELLED
    ledger.journal.append({"event": "cancelled_by_owner", "invoice": inv["id"], "risk_level": level})


def mark_unknown(batch_id: str, ctx: Context, ledger: Ledger, reason: str = "timeout") -> None:
    """The submission was not confirmed: the batch and its invoices -> unknown. Paying again is blocked."""
    b = ledger.batches[batch_id]
    b["status"] = UNKNOWN
    by_id = {x["id"]: x for x in ctx.today}
    for i in b["ids"]:
        ledger.status[status_key(by_id[i])] = UNKNOWN
    ledger.journal.append({"event": "batch_unknown", "batch_id": batch_id, "reason": reason, "ids": b["ids"]})


def execute(batch_id: str, ctx: Context, ledger: Ledger) -> None:
    """MOCK execution: submitted -> executed, invoices -> paid."""
    b = ledger.batches[batch_id]
    b["status"] = "executed"
    by_id = {x["id"]: x for x in ctx.today}
    for i in b["ids"]:
        ledger.status[status_key(by_id[i])] = PAID
        record_history(ctx, by_id[i], b.get("submitted_at"))


def record_history(ctx: Context, inv: dict, when: str | None) -> None:
    """Scoring must see what we paid since the snapshot was loaded: add the executed payment to
    ctx.history (once). Rows carry invoice_id so the paid invoice is not flagged as its own duplicate."""
    if any(p.get("invoice_id") == inv["id"] for p in ctx.history):
        return
    ctx.history.append({
        "date": (when or ctx.pay_day.isoformat())[:10], "client_id": inv["client_id"],
        "supplier_id": inv["supplier_id"], "supplier_name": inv["supplier_name"], "iban": inv["iban"],
        "amount": inv["amount"], "currency": inv["currency"], "reference": inv["invoice_no"],
        "status": "executed", "source": "Jinius Guard", "invoice_id": inv["id"]})


def build_pain001(invoices: list[dict], ctx: Context, batch_id: str) -> str:
    """pain.001: amounts as Decimal only; CtrlSum is the exact sum of the transactions; EndToEndId is unique.

    Built with ElementTree rather than string templates, so a supplier name with &, < or quotes is
    escaped and cannot break the file or inject into it.
    """
    total = sum((D(x["amount"]) for x in invoices), Decimal("0"))
    ET.register_namespace("", NS)
    q = lambda t: f"{{{NS}}}{t}"
    root = ET.Element(q("Document"))
    init = ET.SubElement(root, q("CstmrCdtTrfInitn"))
    hdr = ET.SubElement(init, q("GrpHdr"))
    ET.SubElement(hdr, q("MsgId")).text = batch_id
    ET.SubElement(hdr, q("NbOfTxs")).text = str(len(invoices))
    ET.SubElement(hdr, q("CtrlSum")).text = fmt(total)
    pmt = ET.SubElement(init, q("PmtInf"))
    ET.SubElement(pmt, q("PmtInfId")).text = batch_id
    ET.SubElement(pmt, q("NbOfTxs")).text = str(len(invoices))
    ET.SubElement(pmt, q("CtrlSum")).text = fmt(total)
    for inv in invoices:
        tx = ET.SubElement(pmt, q("CdtTrfTxInf"))
        ET.SubElement(ET.SubElement(tx, q("PmtId")), q("EndToEndId")).text = f"{batch_id}-{inv['id']}"
        amt = ET.SubElement(ET.SubElement(tx, q("Amt")), q("InstdAmt"), Ccy=inv["currency"])
        amt.text = fmt(inv["amount"])
        ET.SubElement(ET.SubElement(tx, q("Cdtr")), q("Nm")).text = inv["supplier_name"]
        ET.SubElement(ET.SubElement(ET.SubElement(tx, q("CdtrAcct")), q("Id")), q("IBAN")).text = ib.normalize(inv["iban"])
        strd = ET.SubElement(ET.SubElement(tx, q("RmtInf")), q("Strd"))
        _amounts(q, strd, inv)
        ET.SubElement(strd, q("CdtrRefInf")).append(_ref(q, inv["invoice_no"]))
    return ET.tostring(root, encoding="unicode")


def _amounts(q, strd, inv: dict) -> None:
    """When less than the invoice total is paid (a credit note), say so in RfrdDocAmt, as ISO 20022
    intends: DuePyblAmt = invoice total, CdtNoteAmt = credit notes, RmtdAmt = what is transferred."""
    credits = sum((D(c["amount"]) for c in inv.get("credit_notes", [])), Decimal("0"))
    if not credits:
        return
    ccy = inv["currency"]
    amt = ET.SubElement(strd, q("RfrdDocAmt"))
    ET.SubElement(amt, q("DuePyblAmt"), Ccy=ccy).text = fmt(inv.get("invoice_total", inv["amount"]))
    ET.SubElement(amt, q("CdtNoteAmt"), Ccy=ccy).text = fmt(credits)
    ET.SubElement(amt, q("RmtdAmt"), Ccy=ccy).text = fmt(inv["amount"])


def _ref(q, no: str):
    e = ET.Element(q("Ref"))
    e.text = no
    return e
