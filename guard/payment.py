"""Оплата: бэкенд сам решает, что можно платить. Список id из браузера — только запрос.

Два разных механизма (не путать):
  * дубль счёта — стабильная идентичность документа (покупатель + поставщик + номер), см. signals.duplicate;
  * повторное исполнение перевода — batch_id и EndToEndId, см. Ledger.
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
from .signals import iban_key, issue_year

PENDING, PAID, UNPAID, UNKNOWN, CANCELLED = "pending", "paid", "unpaid", "unknown", "cancelled"
# unknown: отправка не подтвердилась (таймаут, обрыв). Деньги могли уйти — повторно не отправляем,
# пока человек не сверит с 1bank. Автоматического перехода unknown → unpaid нет.

# Через Jinius Remittance платим только счета Jinius. PDF-счета из почты владелец платит сам
# в 1bank (там же сработает VoP), пока Jinius не подтвердит, что Remittance платит поставщикам вне платформы.
REMITTANCE_CHANNELS = {"jinius"}
ALLOWED_CURRENCIES = {"EUR"}   # pain.001 here is SEPA only
NS = "urn:iso:std:iso:20022:tech:xsd:pain.001.001.03"


def doc_key(inv: dict) -> tuple[str, str, str, int | None]:
    """Идентичность счёта: покупатель + поставщик + номер + год выставления (правило Jinius).
    Сумма и IBAN — не часть ключа."""
    return inv["client_id"], inv["supplier_id"], inv["invoice_no"], issue_year(inv)


def status_key(inv: dict) -> tuple[str, str, str]:
    """Key of the payment status. Same shape as doc_key, but the invoice id is part of it: an
    original and its duplicate share the document identity yet each has its own status, so
    cancelling the duplicate can never cancel the original."""
    c, s, no, _year = doc_key(inv)   # the invoice id already tells the years apart
    return c, s, f"{no}#{inv['id']}"


def doc_in_flight(inv: dict, ctx: Context, ledger: "Ledger") -> bool:
    """True when ANOTHER invoice with the same document identity is already pending, paid or unknown."""
    return any(x["id"] != inv["id"] and doc_key(x) == doc_key(inv)
               and ledger.of(x) in (PENDING, PAID, UNKNOWN) for x in ctx.today)


@dataclass
class Ledger:
    """payment_status по ключу документа + журнал. Хранится отдельно от risk_level."""
    status: dict[tuple, str] = field(default_factory=dict)
    batches: dict[str, dict] = field(default_factory=dict)
    journal: list[dict] = field(default_factory=list)
    requests: dict[str, dict] = field(default_factory=dict)  # request_id → ответ pay()

    def of(self, inv: dict) -> str:
        return self.status.get(status_key(inv), UNPAID)


def confirm_by_call(ctx: Context, inv: dict, ledger: Ledger) -> None:
    """«Подтверждено звонком»: IBAN становится эталоном. Снимает только предупреждения о
    реквизитах (новый IBAN, первый платёж); PDF, сеть, дубли, сумма проверяются как раньше."""
    sup = ctx.suppliers[inv["supplier_id"]]
    sup.setdefault("confirmed_ibans", []).append(inv["iban"])
    sup.setdefault("confirmed_at", {})[iban_key(inv["iban"])] = ctx.pay_day.isoformat()  # re-confirm after the TTL
    ledger.journal.append({"event": "confirmed_by_call", "invoice": inv["id"], "iban": ib.masked(inv["iban"])})


def pay(ids: list[str], ctx: Context, ledger: Ledger, batch_id: str | None = None,
        request_id: str | None = None) -> dict:
    """Заново оценивает каждый счёт. В файл попадают только зелёные и ещё не оплаченные/не отправленные.

    request_id — ключ идемпотентности от клиента (UUID, создаётся до отправки). Если ответ на
    POST /api/pay потерялся (таймаут, обрыв), клиент повторяет запрос с ТЕМ ЖЕ request_id или
    спрашивает lookup_request(): повтор возвращает сохранённый результат, второй пакет не создаётся.
    """
    if request_id and request_id in ledger.requests:
        return ledger.requests[request_id]
    result = _pay(ids, ctx, ledger, batch_id)
    if request_id:
        ledger.requests[request_id] = result
        ledger.journal.append({"event": "pay_request", "request_id": request_id, "batch_id": result["batch_id"]})
    return result


def lookup_request(request_id: str, ledger: Ledger) -> dict | None:
    """Что стало с запросом оплаты, ответ на который клиент не получил. None — сервер его не видел."""
    return ledger.requests.get(request_id)


def _pay(ids: list[str], ctx: Context, ledger: Ledger, batch_id: str | None = None) -> dict:
    by_id = {x["id"]: x for x in ctx.today}
    accepted, rejected = [], []
    for i in dict.fromkeys(ids):  # дубли в запросе схлопываем
        inv = by_id.get(i)
        if inv is None:
            rejected.append({"id": i, "reason": "unknown_invoice"}); continue
        if ledger.of(inv) != UNPAID:
            rejected.append({"id": i, "reason": f"payment_status_{ledger.of(inv)}"}); continue
        if doc_in_flight(inv, ctx, ledger) or any(doc_key(a) == doc_key(inv) for a in accepted):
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
    """Кнопка «Confirmed by phone»: только жёлтый и ещё не отправленный счёт.
    Не для отменённых, ожидающих исполнения, оплаченных и unknown; не для красных и зелёных."""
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
    """«Не платить»: владелец отказывается от красного или жёлтого счёта. Необратимо."""
    status = ledger.of(inv)
    if status != UNPAID:
        raise ValueError(f"payment_status_{status}")
    level = assess(inv, ctx).level
    if level == "green":
        raise ValueError("risk_green")
    ledger.status[status_key(inv)] = CANCELLED
    ledger.journal.append({"event": "cancelled_by_owner", "invoice": inv["id"], "risk_level": level})


def mark_unknown(batch_id: str, ctx: Context, ledger: Ledger, reason: str = "timeout") -> None:
    """Отправка не подтвердилась: пакет и его счета → unknown. Повторная оплата заблокирована."""
    b = ledger.batches[batch_id]
    b["status"] = UNKNOWN
    by_id = {x["id"]: x for x in ctx.today}
    for i in b["ids"]:
        ledger.status[status_key(by_id[i])] = UNKNOWN
    ledger.journal.append({"event": "batch_unknown", "batch_id": batch_id, "reason": reason, "ids": b["ids"]})


def execute(batch_id: str, ctx: Context, ledger: Ledger) -> None:
    """MOCK-исполнение: submitted → executed, счета → paid."""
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
        "status": "executed", "source": "Jinius Guard", "invoice_id": inv["id"], "invoice_date": inv.get("date")})


def build_pain001(invoices: list[dict], ctx: Context, batch_id: str) -> str:
    """pain.001: суммы только Decimal; CtrlSum = точная сумма транзакций; EndToEndId уникален."""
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
        ET.SubElement(ET.SubElement(ET.SubElement(tx, q("RmtInf")), q("Strd")), q("CdtrRefInf")).append(
            _ref(q, inv["invoice_no"]))
    return ET.tostring(root, encoding="unicode")


def _ref(q, no: str):
    e = ET.Element(q("Ref"))
    e.text = no
    return e
