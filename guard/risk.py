"""Risk scoring: weights + thresholds; the decision is deterministic. No LLM takes part here.

green   < green_below           -> goes to payment
yellow  green_below ... red_from -> confirm through an independent channel
red     >= red_from             -> stopped before payment

Floors (never green): a new IBAN for a known supplier, a supplier with no history, a failed
signal (fail-closed). A duplicate is a separate rule: always red.

A check that crashes, is disabled or cannot run can only make an invoice stricter, never greener.
Every decision comes with one human-readable line of the facts behind it.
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
                      phone_mismatch, urgency)
from .texts import text

SIGNALS = {
    "details_changed": details_changed,
    "iban_context": iban_context,
    "network": network,
    "pdf_forensics": pdf_forensics,
    "atypical_amount": atypical_amount,
    "urgency": urgency,
    "phone_mismatch": phone_mismatch,
    "duplicate": duplicate,
}

LEVEL_RU = {"green": "green", "yellow": "yellow", "red": "red"}

# Order of facts in the explanation line: first what the owner understands without explanation.
LINE_ORDER = ["duplicate", "details_changed", "network", "pdf_forensics", "phone_mismatch", "iban_context",
              "atypical_amount", "urgency"]
LINE_MAX = 3

# Signals that need an IBAN. If the IBAN is missing or invalid, they are skipped instead of crashing.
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
    line: str                           # one-line explanation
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
    except Exception as exc:  # the signal crashed -> fail-closed, the error goes to the journal
        # A broken check neither stops the assessment nor lets the invoice through.
        return SignalResult(name, False, error=f"{type(exc).__name__}: {exc}")


def _action(level: str, invoice: dict, ctx: Context, new_iban: bool, other_phone: str | None = None) -> str:
    sup = ctx.suppliers.get(invoice.get("supplier_id"), {})
    phone, src = sup.get("phone"), sup.get("phone_source")
    if phone and other_phone:
        call = text("call_not_other_phone", source=src, phone=phone, other=other_phone)
    else:
        call = text("call_with_phone", source=src, phone=phone) if phone else text("call_without_phone")
    vop = text("vop_warning") if new_iban else ""
    if level == "no_iban":
        return text("action_no_iban", call=call)
    if level in ("red", "yellow"):
        return text(f"action_{level}", call=call, vop=vop)
    return text("action_green")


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
    # New supplier with no history: a bank-network hit or an edited PDF means an immediate stop.
    if "no_history" in floors and any(by_id.get(n) and by_id[n].fired for n in ("network", "pdf_forensics")):
        level = "red"
    dup = by_id.get("duplicate")
    if dup and dup.fired:
        level = "red"

    # One line: up to LINE_MAX facts in LINE_ORDER, then the floor reasons and the failed checks.
    parts = [r.text for r in sorted((r for r in results if r.fired and r.text), key=lambda r: LINE_ORDER.index(r.id))]
    parts = parts[:LINE_MAX]
    if iban_problem == "no_iban":
        parts.insert(0, text("no_iban_jinius" if invoice.get("channel") == "jinius" else "no_iban"))
    elif iban_problem == "invalid_iban":
        parts.insert(0, text("invalid_iban"))
    if "no_history" in floors:
        parts.append(text("no_history"))
    elif new_iban and not (dc and dc.fired):
        parts.append(text("iban_differs_from_history"))
    parts += [text("signal_failed", check=text(f"check_{r.id}")) for r in failed]
    if "checks_disabled" in floors:
        parts.append(text("checks_disabled"))
    line = "; ".join(parts) if parts else text("no_signals", n=len(enabled))
    line = line[0].upper() + line[1:]

    uses_mock = any(r.fired and r.origin == "MOCK" for r in results)
    pm = by_id.get("phone_mismatch")
    other_phone = pm.facts["other_phones"][0] if pm and pm.fired else None
    action = _action(level, invoice, ctx, new_iban, other_phone)
    if iban_problem == "no_iban" and level == "yellow":
        action = _action("no_iban", invoice, ctx, False, other_phone)
    return Decision(invoice.get("id", ""), level, score, line, action, results, floors, uses_mock)


def render(d: Decision, invoice: dict) -> str:
    """Card text for the console and logs."""
    mock = "  " + text("mock_note") if d.uses_mock else ""
    out = [f"{LEVEL_RU[d.level].upper():8} {d.score:>3}  {invoice['supplier_name']} · {invoice['invoice_no']} · "
           f"€{q(invoice['amount']):,.2f} · IBAN {ib.masked(invoice['iban'])}",
           f"         {d.line}{mock}", f"         {d.action}"]
    out += [f"           · {a['text']}" + (f" ({a['detail']})" if a.get("detail") else "") for a in d.anomalies]
    out += [f"           ! {s.id}: {s.error}" for s in d.signals if s.error]
    return "\n".join(out)
