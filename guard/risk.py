"""Скоринг риска: веса + пороги, решение детерминированное. LLM здесь не участвует.

зелёный  < green_below          — в оплату
жёлтый   green_below … red_from — подтвердить по независимому каналу
красный  ≥ red_from             — остановлен до оплаты

Нижние границы (никогда не зелёный): новый IBAN у известного поставщика, поставщик без
истории, упавший сигнал (fail-closed). Дубль — отдельное правило: всегда красный.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import iban as ib
from .config import make_config
from .data import Context
from .money import q
from .network import network
from .pdf_forensics import pdf_forensics
from .signals import (SignalResult, atypical_amount, details_changed, duplicate, iban_context,
                      urgency)

SIGNALS = {
    "details_changed": details_changed,
    "iban_context": iban_context,
    "network": network,
    "pdf_forensics": pdf_forensics,
    "atypical_amount": atypical_amount,
    "urgency": urgency,
    "duplicate": duplicate,
}

FAILED_TEXT = {
    "details_changed": "сверка с историей", "iban_context": "проверка страны и банка",
    "network": "проверка по базе банка", "pdf_forensics": "проверка PDF",
    "atypical_amount": "проверка суммы", "urgency": "проверка письма", "duplicate": "проверка дублей",
}

LEVEL_RU = {"green": "зелёный", "yellow": "жёлтый", "red": "красный"}

# Порядок фактов в строке объяснения: сначала то, что понятно владельцу без пояснений.
LINE_ORDER = ["duplicate", "details_changed", "network", "pdf_forensics", "iban_context", "atypical_amount", "urgency"]
LINE_MAX = 3

# Сигналы, которым нужен IBAN. Если IBAN нет или он с ошибкой, они не запускаются.
NEEDS_IBAN = {"details_changed", "iban_context", "network", "pdf_forensics"}


def _iban_problem(invoice: dict) -> str | None:
    raw = invoice.get("iban")
    if not raw or not str(raw).strip():
        return "no_iban"
    if not ib.is_valid(str(raw)):
        return "invalid_iban"
    return None


@dataclass
class Decision:
    invoice_id: str
    level: str                          # green / yellow / red
    score: int
    line: str                           # одна строка объяснения
    action: str
    signals: list[SignalResult] = field(default_factory=list)
    floors: list[str] = field(default_factory=list)
    uses_mock: bool = False

    @property
    def anomalies(self) -> list[dict]:
        for s in self.signals:
            if s.id == "pdf_forensics":
                return s.facts.get("anomalies", [])
        return []

    def fired(self) -> list[str]:
        return [s.id for s in self.signals if s.fired]


def _run(name: str, invoice: dict, ctx: Context, cfg: dict) -> SignalResult:
    try:
        return SIGNALS[name](invoice, ctx, cfg)
    except Exception as exc:  # сигнал упал → fail-closed, ошибка в журнал
        return SignalResult(name, False, error=f"{type(exc).__name__}: {exc}")


def _action(level: str, invoice: dict, ctx: Context, new_iban: bool) -> str:
    sup = ctx.suppliers.get(invoice.get("supplier_id"), {})
    phone, src = sup.get("phone"), sup.get("phone_source")
    call = (f"позвоните поставщику по номеру из {src}: {phone} (не по номеру из письма)" if phone
            else "позвоните поставщику по номеру из договора или с его сайта, не из письма")
    vop = (" Если в банке будет «почти совпадение» или «не совпадает» — это не опечатка: не продолжайте без звонка."
           if new_iban else "")
    if level == "red":
        return f"Остановлен до оплаты. Не платите, пока не проверите: {call}.{vop}"
    if level == "yellow":
        return f"Подтвердите реквизиты перед оплатой: {call}.{vop}"
    return "Можно оплатить."


def assess(invoice: dict, ctx: Context, cfg: dict | None = None) -> Decision:
    cfg = cfg or make_config()
    enabled = [n for n in SIGNALS if cfg["signals"][n]["enabled"]]
    iban_problem = _iban_problem(invoice)
    results = [SignalResult(n, False, facts={"skipped": iban_problem}) if iban_problem and n in NEEDS_IBAN
               else _run(n, invoice, ctx, cfg) for n in enabled]
    by_id = {r.id: r for r in results}

    score = sum(r.points for r in results if r.fired)
    rc = cfg["risk"]
    level = "red" if score >= rc["red_from"] else "yellow" if score >= rc["green_below"] else "green"

    floors = [iban_problem] if iban_problem else []
    dc = by_id.get("details_changed")
    new_iban = bool(dc and dc.facts.get("new_iban"))
    if new_iban:
        floors.append("new_iban")
    if dc and dc.facts.get("no_history"):
        floors.append("no_history")
    failed = [r for r in results if r.error]
    if failed:
        floors.append("signal_failed")
    if not enabled:
        floors.append("checks_disabled")
    if floors and level == "green":
        level = "yellow"
    # Новый поставщик без истории: сигнал по базе банка или правка PDF — сразу стоп.
    if "no_history" in floors and any(by_id.get(n) and by_id[n].fired for n in ("network", "pdf_forensics")):
        level = "red"
    dup = by_id.get("duplicate")
    if dup and dup.fired:
        level = "red"

    # Одна строка: до LINE_MAX фактов по LINE_ORDER, затем причины нижних границ и упавшие проверки.
    parts = [r.text for r in sorted((r for r in results if r.fired and r.text), key=lambda r: LINE_ORDER.index(r.id))]
    parts = parts[:LINE_MAX]
    if iban_problem == "no_iban":
        parts.insert(0, "в счёте нет IBAN — реквизиты не проверить")
    elif iban_problem == "invalid_iban":
        parts.insert(0, "IBAN в счёте с ошибкой: контрольная сумма не сходится")
    if "no_history" in floors:
        parts.append("у этого поставщика ещё нет истории платежей")
    elif new_iban and not (dc and dc.fired):
        parts.append("IBAN не совпадает с прошлыми платежами этому поставщику")
    parts += [f"{FAILED_TEXT[r.id]} не выполнилась" for r in failed]
    if "checks_disabled" in floors:
        parts.append("проверки выключены")
    line = "; ".join(parts) if parts else f"без сигналов по {len(enabled)} проверкам"
    line = line[0].upper() + line[1:]

    uses_mock = any(r.fired and r.origin == "MOCK" for r in results)
    return Decision(invoice.get("id", ""), level, score, line, _action(level, invoice, ctx, new_iban),
                    results, floors, uses_mock)


def render(d: Decision, invoice: dict) -> str:
    """Текст карточки для консоли и логов."""
    mock = "  [MOCK: данные других клиентов смоделированы]" if d.uses_mock else ""
    out = [f"{LEVEL_RU[d.level].upper():8} {d.score:>3}  {invoice['supplier_name']} · {invoice['invoice_no']} · "
           f"€{q(invoice['amount']):,.2f} · IBAN {ib.masked(invoice['iban'])}",
           f"         {d.line}{mock}", f"         {d.action}"]
    out += [f"           · {a['text']}" + (f" ({a['detail']})" if a.get("detail") else "") for a in d.anomalies]
    out += [f"           ! {s.id}: {s.error}" for s in d.signals if s.error]
    return "\n".join(out)
