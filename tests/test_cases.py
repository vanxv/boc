"""Кейсы из задания: красный, зелёный, жёлтый (легитимная смена банка), новый поставщик,
плюс ложные срабатывания и fail-closed."""
import copy
import sys

import make_fixtures as mf
from guard.config import make_config
from guard.pdf_forensics import analyze
from guard.risk import assess


def fired(d):
    return set(d.fired())


# ---------- 4 кейса из задания ----------

def test_red_forged_pdf_and_mule_iban(day):
    ctx, inv = day
    d = assess(inv["red_forgery"], ctx)
    assert d.level == "red" and d.score >= 60
    assert {"details_changed", "network", "pdf_forensics", "iban_context"} <= fired(d)
    codes = {a["code"] for a in d.anomalies}
    assert {"iban_font", "covered_text", "white_patch", "incremental", "producer_changed",
            "mod_after_create", "template_block"} <= codes
    assert d.line == ("IBAN не совпадает с 14 прошлыми платежами этому поставщику; "
                      "этот IBAN встречался у 3 других клиентов за 5 дней (MOCK); "
                      "блок с IBAN набран другим шрифтом")
    assert d.uses_mock, "данные других клиентов — MOCK, интерфейс обязан это показать"
    net = next(s for s in d.signals if s.id == "network")
    assert net.origin == "MOCK" and net.facts["clients"] == 3 and net.facts["suppliers"] == 3


def test_green_normal_payment(day):
    ctx, inv = day
    d = assess(inv["green_normal"], ctx)
    assert d.level == "green" and d.score == 0 and not fired(d)
    assert d.line == "Без сигналов по 7 проверкам"


def test_yellow_legit_bank_change(day):
    ctx, inv = day
    d = assess(inv["yellow_bank_change"], ctx)
    assert d.level == "yellow" and d.score == 55
    assert fired(d) == {"details_changed", "iban_context"}
    assert "Подтвердите" in d.action
    net = next(s for s in d.signals if s.id == "network")
    assert not net.fired and net.facts["same_supplier_matches"] == 1  # тот же поставщик у другого клиента — норма
    pdf = next(s for s in d.signals if s.id == "pdf_forensics")
    assert not pdf.fired and pdf.facts["template_match"]  # шаблон прежний, правок нет


def test_new_supplier_without_history(day):
    ctx, inv = day
    d = assess(inv["yellow_new_supplier"], ctx)
    assert d.level == "yellow"
    assert "no_history" in d.floors
    assert "нет истории" in d.line
    assert "договора" in d.action  # телефона в эталоне нет — номер не из письма


# ---------- ложные срабатывания ----------

def test_supplier_with_several_ibans_is_green(day):
    ctx, inv = day
    d = assess(inv["green_multi_iban"], ctx)
    assert d.level == "green" and not fired(d)


def test_new_supplier_with_mule_iban_is_red(day):
    ctx, inv = day
    x = copy.deepcopy(inv["yellow_new_supplier"])
    x["iban"] = mf.IBAN["fraud_lt"]
    x["pdf"] = None
    d = assess(x, ctx)
    assert d.level == "red" and "network" in fired(d)


def test_genuine_invoice_pdf_has_no_anomalies(day):
    ctx, _ = day
    res = analyze(ctx.root / "data/pdfs/S-KYR_INV-K-0471_genuine.pdf", mf.IBAN["kyriakou_boc"],
                  ctx.previous_pdfs["S-KYR"])
    assert res["anomalies"] == [] and res["facts"]["template_match"]


# ---------- fail-closed и правила ----------

def test_failed_signal_is_never_green(day):
    ctx, inv = day
    x = copy.deepcopy(inv["green_normal"])
    x["pdf"] = "data/pdfs/missing.pdf"
    d = assess(x, ctx)
    assert d.level == "yellow" and "signal_failed" in d.floors
    assert "проверка pdf не выполнилась" in d.line.lower()


def test_all_checks_disabled_is_never_green(day):
    ctx, inv = day
    cfg = make_config({"signals": {n: {"enabled": False} for n in make_config()["signals"]}})
    d = assess(inv["green_normal"], ctx, cfg)
    assert d.level == "yellow" and d.line == "Проверки выключены"


def test_duplicate_is_always_red(day):
    ctx, inv = day
    first = copy.deepcopy(inv["green_normal"])
    second = {**first, "id": "PDF-99"}
    ctx2 = copy.copy(ctx)
    ctx2.today = ctx.today + [second]
    assert assess(first, ctx2).level == "green"
    d = assess(second, ctx2)
    assert d.level == "red" and d.line.startswith("Счёт LBS/2026/324 сегодня пришёл второй раз")


def test_network_signal_can_be_switched_off(day):
    ctx, inv = day
    d = assess(inv["red_forgery"], ctx, make_config({"signals": {"network": {"enabled": False}}}))
    assert d.level == "red" and not d.uses_mock and "MOCK" not in d.line


def test_decision_does_not_use_llm(day):
    ctx, inv = day
    assess(inv["red_forgery"], ctx)
    assert not {"anthropic", "openai"} & set(sys.modules)
