"""Payment: the backend alone decides what may be paid. The list of ids from the browser is only a request.

Two distinct mechanisms (do not confuse them):
  * invoice duplicate: the stable document identity (buyer + supplier + number), see signals.duplicate;
  * repeated execution of a transfer: batch_id and EndToEndId, see Ledger.

Every id is re-assessed on the server at the moment of payment, so a tampered or stale browser
cannot get a red or yellow invoice into a payment file.
"""
from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass, field
from datetime import datetime, time, timezone
from decimal import InvalidOperation

from . import iban as ib
from . import remittance as rm
from . import remittance_file as rf
from .data import Context
from .money import D
from .risk import assess
from .signals import iban_key, issue_year, known_ibans, number_key

PENDING, PAID, UNPAID, UNKNOWN, CANCELLED = "pending", "paid", "unpaid", "unknown", "cancelled"
REPORTED = "reported"  # The owner recorded a transfer made outside Herkos.
# unknown: the submission was not confirmed (timeout, dropped connection). The money may have left, so we do
# not resend until a human reconciles with 1bank. There is no automatic unknown -> unpaid transition.
# An ambiguous outcome is therefore never retried automatically, which rules out a double payment.
# A rejection by Jinius (Failed, RejectedByUser, Expired, ...) is different: Jinius itself says no money
# moved, so the invoice is unpaid again and can be paid anew.

# Batch statuses in the ledger
B_SUBMITTED, B_EXECUTED, B_PARTIAL, B_FAILED = "submitted", "executed", "partial", "failed"

# Only Jinius invoices are paid through Jinius Remittance. PDF invoices from email are paid by the owner
# in 1bank (where VoP also applies), until Jinius confirms that Remittance can pay suppliers outside the platform.
REMITTANCE_CHANNELS = {"jinius"}
ALLOWED_CURRENCIES = {"EUR"}   # pain.001 here is SEPA only


def doc_key(inv: dict) -> tuple[str, str, str, int | None]:
    """Invoice identity: buyer + supplier + number + issue year (the Jinius rule).
    Amount and IBAN are not part of the key."""
    return inv["client_id"], inv["supplier_id"], inv["invoice_no"], issue_year(inv)


def status_key(inv: dict) -> tuple[str, str, str]:
    """Key of the payment status. Same shape as doc_key, but the invoice id is part of it: an
    original and its duplicate share the document identity yet each has its own status, so
    cancelling the duplicate can never cancel the original."""
    c, s, no, _year = doc_key(inv)   # the invoice id already tells the years apart
    return c, s, f"{no}#{inv['id']}"


def same_document(a: dict, b: dict) -> bool:
    """Same buyer, supplier, invoice number and issue year, the number compared as signals.number_key does
    ("LBS-2026-324" == "LBS/2026/324"). doc_key itself stays raw: it is part of stored status keys."""
    return (a["client_id"], a["supplier_id"]) == (b["client_id"], b["supplier_id"]) \
        and number_key(a["invoice_no"]) == number_key(b["invoice_no"]) and issue_year(a) == issue_year(b)


def doc_in_flight(inv: dict, ctx: Context, ledger: "Ledger") -> bool:
    """True when ANOTHER invoice with the same document identity is already pending, paid or unknown."""
    for batch in ledger.batches.values():
        for other_id, identity in batch.get("documents", {}).items():
            if other_id != inv["id"] and tuple(identity) == doc_key(inv):
                key = tuple(batch["status_keys"][other_id])
                if ledger.status.get(key) in (PENDING, PAID, UNKNOWN, REPORTED):
                    return True
    return any(x["id"] != inv["id"] and same_document(x, inv)
               and ledger.of(x) in (PENDING, PAID, UNKNOWN, REPORTED) for x in ctx.today)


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
    # Part of every remittanceAdviceId. A new ledger (first start, demo reset) gets a new salt, so
    # the same invoices paid again after a reset never reuse an advice id Jinius has already seen.
    salt: str = field(default_factory=lambda: secrets.token_hex(4))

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


def execution_origin(inv: dict, ledger: Ledger) -> str | None:
    for bid, batch in reversed(ledger.batches.items()):
        if inv["id"] in batch["ids"] and batch.get("status_keys", {}).get(inv["id"]) is not None:
            if tuple(batch["status_keys"][inv["id"]]) == status_key(inv):
                return batch_origin(bid, ledger)
    return None


def batch_origin(bid: str, ledger: Ledger) -> str | None:
    origin = ledger.batches[bid].get("channel_origin")
    if origin:
        return origin
    for result in ledger.requests.values():
        if result.get("batch_id") == bid:
            return (result.get("receipt") or {}).get("channel_origin")
    return None


def invoice_revision(inv: dict) -> str:
    fields = ("id", "invoice_no", "client_id", "supplier_id", "supplier_name", "iban", "amount", "currency", "date")
    material = json.dumps([inv.get(k) for k in fields], separators=(",", ":"), default=str)
    return hashlib.sha256(material.encode()).hexdigest()


def pay(ids: list[str], ctx: Context, ledger: Ledger, batch_id: str | None = None,
        request_id: str | None = None, now: datetime | None = None, kind: str = "json",
        revisions: dict[str, str] | None = None, channel_origin: str = "MOCK") -> dict:
    """Re-assesses every invoice. Only green invoices not yet paid or submitted go into the file.

    request_id is the client's idempotency key (a UUID created before sending). If the response to
    POST /api/pay was lost (timeout, dropped connection), the client retries with THE SAME request_id or
    calls lookup_request(): the retry returns the stored result and no second batch is created.
    revisions: invoice id -> invoice_revision() the owner saw; an invoice changed since is not paid.

    So a flaky network can cost at most a retry, never a second payment.
    """
    if request_id and request_id in ledger.requests:
        return ledger.requests[request_id]
    result = _pay(ids, ctx, ledger, batch_id, now, kind, revisions, channel_origin)
    if request_id:
        ledger.requests[request_id] = result
        ledger.journal.append({"event": "pay_request", "request_id": request_id, "batch_id": result["batch_id"]})
    return result


def lookup_request(request_id: str, ledger: Ledger) -> dict | None:
    """What happened to a payment request whose response the client never received. None: the server never saw it."""
    return ledger.requests.get(request_id)


def next_batch_id(base: str, ledger: Ledger) -> tuple[str, str, int]:
    """Each attempt has its own lookup id. Only the external advice id may be reused."""
    bid, n = base, 1
    previous = None
    previous_id = base
    while bid in ledger.batches:
        previous_id = bid
        previous = ledger.batches[bid]
        n += 1
        bid = f"{base}-{n}"
    if previous and previous["status"] == B_FAILED and (previous.get("jinius") or {}).get("all_payments") == rm.FAILED:
        return bid, previous.get("advice_id", previous_id), int(previous.get("attempt", 1)) + 1
    return bid, bid, 1


def _pay(ids: list[str], ctx: Context, ledger: Ledger, batch_id: str | None = None,
         now: datetime | None = None, kind: str = "json",
         revisions: dict[str, str] | None = None, channel_origin: str = "MOCK") -> dict:
    by_id = {x["id"]: x for x in ctx.today}
    accepted, rejected = [], []
    # Each gate is independent and every rejection carries a machine-readable reason, which the UI
    # turns into the exact explanation of why an invoice was held back.
    for i in dict.fromkeys(ids):  # collapse duplicates within the request
        inv = by_id.get(i)
        if inv is None:
            rejected.append({"id": i, "reason": "unknown_invoice"}); continue
        if revisions is not None and revisions.get(i) != invoice_revision(inv):
            rejected.append({"id": i, "reason": "invoice_changed"}); continue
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
        bad = remittance_problem(inv, ctx, channel_origin)
        if bad:
            rejected.append({"id": i, "reason": bad}); continue
        accepted.append(inv)
    if not accepted:
        return {"batch_id": None, "accepted": [], "rejected": rejected, "file": None}
    base = batch_id or "B-" + hashlib.sha1(
        "|".join([ledger.salt, *sorted(x["id"] for x in accepted)]).encode()).hexdigest()[:10]
    batch_id, advice_id, attempt = next_batch_id(base, ledger)
    now = now or datetime.combine(ctx.pay_day, time(9), tzinfo=timezone.utc)
    file = rf.build(accepted, ctx, advice_id, now, kind, attempt)
    for inv in accepted:
        ledger.status[status_key(inv)] = PENDING
    ledger.batches[batch_id] = {"status": B_SUBMITTED, "ids": [x["id"] for x in accepted], "attempt": attempt,
                                "file": file.name, "refs": file.refs, "jinius": None, "advice_id": advice_id,
                                "channel_origin": channel_origin,
                                "documents": {inv["id"]: doc_key(inv) for inv in accepted},
                                "status_keys": {inv["id"]: status_key(inv) for inv in accepted}}
    ledger.journal.append({"event": "batch_submitted", "batch_id": batch_id, "attempt": attempt,
                           "file": file.name, "ids": [x["id"] for x in accepted]})
    return {"batch_id": batch_id, "accepted": [x["id"] for x in accepted], "rejected": rejected, "file": file}


def remittance_problem(inv: dict, ctx: Context, channel_origin: str = "MOCK") -> str | None:
    if channel_origin == "LIVE" and inv.get("origin") != "LIVE":
        return "synthetic_invoice"
    return (rf.supplier_problem(ctx.suppliers.get(inv["supplier_id"]) or {})
            or rf.debtor_problem(ctx.client))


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
    if not inv.get("iban") or not ib.is_valid(inv["iban"]):
        raise ValueError("no_iban")      # nothing to confirm: there are no payment details to call about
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


def manual_account(ctx: Context, inv: dict) -> str | None:
    if inv.get("channel") != "email_pdf":
        return None
    iban = ib.normalize(inv.get("iban"))
    return iban if ib.is_valid(iban) and iban in known_ibans(inv, ctx) else None


def record_manual_payment(ctx: Context, inv: dict, ledger: Ledger, outcome: str) -> None:
    if inv.get("channel") != "email_pdf":
        raise ValueError("manual_channel_required")
    status = ledger.of(inv)
    if status == outcome:
        return
    if status not in (UNPAID, UNKNOWN):
        raise ValueError(f"payment_status_{status}")
    level = assess(inv, ctx).level
    if status == UNPAID and level != "green":
        raise ValueError(f"risk_{level}")
    amount = D(inv["amount"])
    if not amount.is_finite() or amount <= 0:
        raise ValueError("invalid_amount")
    ledger.status[status_key(inv)] = outcome
    event = "manual_payment_reported" if outcome == REPORTED else "manual_payment_unknown"
    ledger.journal.append({"event": event, "invoice": inv["id"]})


def batch_status_key(batch: dict, invoice_id: str, by_id: dict, ledger: Ledger) -> tuple | None:
    key = batch.get("status_keys", {}).get(invoice_id)
    if key:
        return tuple(key)
    if invoice_id in by_id:
        return status_key(by_id[invoice_id])
    # Older batches predate stored keys. Invoice ids are unique within the day's ledger.
    candidates = [k for k in ledger.status if k[2].endswith("#" + invoice_id)]
    return candidates[0] if len(candidates) == 1 else None


def mark_unknown(batch_id: str, ctx: Context, ledger: Ledger, reason: str = "timeout") -> None:
    """The submission was not confirmed: the batch and its invoices -> unknown. Paying again is blocked."""
    b = ledger.batches[batch_id]
    b["status"] = UNKNOWN
    by_id = {x["id"]: x for x in ctx.today}
    for i in b["ids"]:
        key = batch_status_key(b, i, by_id, ledger)
        if key and ledger.status.get(key) == PENDING:
            ledger.status[key] = UNKNOWN
    ledger.journal.append({"event": "batch_unknown", "batch_id": batch_id, "reason": reason, "ids": b["ids"]})


def execute(batch_id: str, ctx: Context, ledger: Ledger) -> None:
    """Every payment of the batch is Paid: submitted → executed, invoices → paid."""
    b = ledger.batches[batch_id]
    refs = b.get("refs") or {"all": b["ids"]}
    apply_status(batch_id, rm.ChannelStatus(rm.SUBMITTED, rm.COMPLETED, {r: rm.PAID for r in refs}), ctx, ledger)


def jinius_stage(st: rm.ChannelStatus) -> str:
    """One Jinius status that says where the batch is: the remittance status until payments exist,
    then PendingApproval while any waits for the owner in 1bank, else Paid or the failure."""
    if st.remittance != rm.SUBMITTED or not st.payments:
        return st.remittance
    values = set(st.payments.values())
    if rm.PENDING_APPROVAL in values or not values <= ({rm.PAID} | rm.NOT_PAID):
        return rm.PENDING_APPROVAL
    if values == {rm.PAID}:
        return rm.PAID
    return sorted(values - {rm.PAID})[0]


def apply_status(batch_id: str, st: rm.ChannelStatus, ctx: Context, ledger: Ledger) -> bool:
    """Record what Jinius says about a batch. Returns True when anything changed.

    Paid -> invoice paid. A definitive "not paid" from Jinius (the file failed validation or
    initiation, a payment Failed / RejectedByUser / DocumentValidationFailed / Expired) -> invoice
    unpaid again: Jinius itself says no money moved. Everything else -> still pending.
    """
    b = ledger.batches[batch_id]
    before = (b["status"], b.get("jinius"))
    b["jinius"] = {"remittance": st.remittance, "all_payments": st.all_payments, "stage": jinius_stage(st),
                   "errors": [e[:200] for e in st.errors[:3]]}
    if st.remittance in (rm.SUBMITTED, rm.FAILED, rm.VALIDATION_FAILED):
        b["acknowledged"] = True
    by_id = {x["id"]: x for x in ctx.today}
    refs = b.get("refs") or {"all": b["ids"]}
    whole_failed = st.remittance in (rm.FAILED, rm.VALIDATION_FAILED) or st.all_payments == rm.FAILED
    outcome: dict[str, str] = {}
    for ref, ids in refs.items():
        p = rm.FAILED if whole_failed else st.payments.get(ref) if st.remittance == rm.SUBMITTED else None
        outcome[ref] = p or rm.PENDING_APPROVAL
        for i in ids:
            inv = by_id.get(i)
            key = batch_status_key(b, i, by_id, ledger)
            if not key or ledger.status.get(key) != PENDING:
                continue
            if p == rm.PAID:
                ledger.status[key] = PAID
                if inv is not None:
                    record_history(ctx, inv, b.get("submitted_at"))
            elif p in rm.NOT_PAID:
                ledger.status[key] = UNPAID
                ledger.journal.append({"event": "payment_not_made", "batch_id": batch_id, "invoice": i,
                                       "jinius_status": p, "errors": st.errors[:3]})
    final = set(outcome.values())
    if final <= {rm.PAID}:
        b["status"] = B_EXECUTED
    elif final <= rm.NOT_PAID:
        b["status"] = B_FAILED
    elif final <= ({rm.PAID} | rm.NOT_PAID):
        b["status"] = B_PARTIAL
        b["unpaid_ids"] = [i for ref, ids in refs.items() if outcome[ref] in rm.NOT_PAID for i in ids]
    if b["status"] != before[0]:
        ledger.journal.append({"event": f"batch_{b['status']}", "batch_id": batch_id, "jinius": b["jinius"]})
    return (b["status"], b["jinius"]) != before


def record_history(ctx: Context, inv: dict, when: str | None) -> None:
    """Scoring must see what we paid since the snapshot was loaded: add the executed payment to
    ctx.history (once). Rows carry invoice_id so the paid invoice is not flagged as its own duplicate."""
    if any(p.get("invoice_id") == inv["id"] for p in ctx.history):
        return
    ctx.history.append({
        "date": (when or ctx.pay_day.isoformat())[:10], "client_id": inv["client_id"],
        "supplier_id": inv["supplier_id"], "supplier_name": inv["supplier_name"], "iban": inv["iban"],
        "amount": inv["amount"], "currency": inv["currency"], "reference": inv["invoice_no"],
        "status": "executed", "source": "Herkos", "invoice_id": inv["id"], "invoice_date": inv.get("date")})
