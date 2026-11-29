"""Cases from the brief: red, green, yellow (legitimate bank change), new supplier,
plus false positives and fail-closed.

Beyond the happy paths: false positives, fail-closed behaviour and lost responses, the failure
modes that matter in payments."""
import copy

import pytest
import sys

import make_fixtures as mf
from guard.config import make_config
from guard.pdf_forensics import analyze
from guard.risk import assess


def fired(d):
    return set(d.fired())


# ---------- 4 cases from the brief ----------

def test_red_forged_pdf_and_mule_iban(day):
    ctx, inv = day
    d = assess(inv["red_forgery"], ctx)
    assert d.level == "red" and d.score >= 60
    assert {"details_changed", "network", "pdf_forensics", "iban_context"} <= fired(d)
    codes = {a["code"] for a in d.anomalies}
    assert {"iban_font", "covered_text", "white_patch", "incremental", "producer_changed",
            "mod_after_create", "template_block"} <= codes
    assert d.line == ("IBAN does not match 14 previous payments to this supplier; "
                      "this IBAN was seen at 3 other clients within 5 days (MOCK); "
                      "the IBAN block is set in a different font")
    assert d.uses_mock, "data of other clients is MOCK; the UI must show this"
    net = next(s for s in d.signals if s.id == "network")
    assert net.origin == "MOCK" and net.facts["clients"] == 3 and net.facts["suppliers"] == 3


def test_green_normal_payment(day):
    ctx, inv = day
    d = assess(inv["green_normal"], ctx)
    assert d.level == "green" and d.score == 0 and not fired(d)
    assert d.line == "No signals in 8 checks"


def test_yellow_legit_bank_change(day):
    ctx, inv = day
    d = assess(inv["yellow_bank_change"], ctx)
    assert d.level == "yellow" and d.score == 55
    assert fired(d) == {"details_changed", "iban_context"}
    assert "Confirm" in d.action
    net = next(s for s in d.signals if s.id == "network")
    assert not net.fired and net.facts["same_supplier_matches"] == 1  # the same supplier at another client is normal
    pdf = next(s for s in d.signals if s.id == "pdf_forensics")
    assert not pdf.fired and pdf.facts["template_match"]  # template unchanged, no edits


def test_new_supplier_without_history(day):
    ctx, inv = day
    d = assess(inv["yellow_new_supplier"], ctx)
    assert d.level == "yellow"
    assert "no_history" in d.floors
    assert "no payment history" in d.line
    assert "contract" in d.action  # no phone in the reference data, and the number is never taken from the email


# ---------- false positives ----------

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


# ---------- fail-closed and rules ----------

def test_failed_signal_is_never_green(day):
    ctx, inv = day
    x = copy.deepcopy(inv["green_normal"])
    x["pdf"] = "data/pdfs/missing.pdf"
    d = assess(x, ctx)
    assert d.level == "yellow" and "signal_failed" in d.floors
    assert "pdf check failed to run" in d.line.lower()


def test_all_checks_disabled_is_never_green(day):
    ctx, inv = day
    cfg = make_config({"signals": {n: {"enabled": False} for n in make_config()["signals"]}})
    d = assess(inv["green_normal"], ctx, cfg)
    assert d.level == "yellow" and d.line == "Checks are disabled"


def test_duplicate_is_always_red(day):
    ctx, inv = day
    first = copy.deepcopy(inv["green_normal"])
    second = {**first, "id": "PDF-99"}
    ctx2 = copy.copy(ctx)
    ctx2.today = ctx.today + [second]
    assert assess(first, ctx2).level == "green"
    d = assess(second, ctx2)
    assert d.level == "red" and d.line.startswith("Invoice LBS/2026/324 arrived a second time today")


def test_network_signal_can_be_switched_off(day):
    ctx, inv = day
    d = assess(inv["red_forgery"], ctx, make_config({"signals": {"network": {"enabled": False}}}))
    assert d.level == "red" and not d.uses_mock and "MOCK" not in d.line


def test_decision_does_not_use_llm(day):
    ctx, inv = day
    assess(inv["red_forgery"], ctx)
    assert not {"anthropic", "openai"} & set(sys.modules)


# ---------- payments and review fixes ----------

import copy as _copy
from decimal import Decimal

from guard import payment as pm
from guard.money import D


def _fresh(day):
    ctx, inv = day
    c = _copy.copy(ctx)
    c.suppliers = _copy.deepcopy(ctx.suppliers)
    return c, inv


def _as_jinius(ctx, inv):
    """The same invoice, but arriving from Jinius: only these go to Remittance."""
    j = {**inv, "channel": "jinius"}
    ctx.today = [j if x["id"] == inv["id"] else x for x in ctx.today]
    return j


def test_duplicate_key_ignores_amount_and_iban(day):
    ctx, inv = _fresh(day)
    first = inv["green_normal"]
    changed = {**first, "id": "PDF-98", "amount": 999.0, "iban": mf.IBAN["fraud_lt"]}
    ctx.today = ctx.today + [changed]
    d = assess(changed, ctx)
    assert d.level == "red" and "has changed" in d.line


def test_confirm_only_clears_details_signals(day):
    ctx, inv = _fresh(day)
    x = inv["yellow_bank_change"]
    ledger = pm.Ledger()
    pm.confirm_by_call(ctx, x, ledger)
    d = assess(x, ctx)
    assert not ({"details_changed", "iban_context"} & fired(d))
    # a duplicate is still red after confirmation
    dup = {**x, "id": "PDF-97"}
    ctx.today = ctx.today + [dup]
    assert assess(dup, ctx).level == "red"
    # network and PDF are not cleared by a confirmation
    r = inv["red_forgery"]
    pm.confirm_by_call(ctx, r, ledger)
    assert assess(r, ctx).level == "red"


def test_backend_rejects_red_even_if_id_sent(day):
    ctx, inv = _fresh(day)
    _as_jinius(ctx, inv["green_normal"])
    ledger = pm.Ledger()
    res = pm.pay([inv["red_forgery"]["id"], inv["green_normal"]["id"], "NOPE"], ctx, ledger)
    assert res["accepted"] == [inv["green_normal"]["id"]]
    assert {r["id"]: r["reason"] for r in res["rejected"]} == {inv["red_forgery"]["id"]: "risk_red",
                                                               "NOPE": "unknown_invoice"}
    assert "LT69" not in res["file"].content and "Kyriakou" not in res["file"].content


def test_pending_invoice_cannot_be_paid_twice(day):
    ctx, inv = _fresh(day)
    _as_jinius(ctx, inv["green_normal"])
    ledger = pm.Ledger()
    gid = inv["green_normal"]["id"]
    assert pm.pay([gid], ctx, ledger)["accepted"] == [gid]
    again = pm.pay([gid], ctx, ledger)
    assert again["accepted"] == [] and again["rejected"][0]["reason"] == "payment_status_pending"
    pm.execute(next(iter(ledger.batches)), ctx, ledger)
    assert pm.pay([gid], ctx, ledger)["rejected"][0]["reason"] == "payment_status_paid"


def test_remittance_sum_is_exact_decimal(day):
    import json as _json
    from datetime import datetime, timezone
    from guard import remittance_file as rf
    ctx, inv = _fresh(day)
    invs = [{**inv["green_normal"], "id": f"X{i}", "amount": a} for i, a in enumerate([0.1, 0.2, 0.3])]
    now = datetime(2026, 11, 27, 9, tzinfo=timezone.utc)
    xml = rf.build(invs, ctx, "B-T", now, "xml").content
    assert xml.count("<CtrlSum>0.60</CtrlSum>") == 2      # GrpHdr and PmtInf
    body = rf.build(invs, ctx, "B-T", now, "json").content
    assert '"totalAmount":0.60' in body and _json.loads(body)["groupHeader"]["totalAmount"] == 0.6
    assert D(0.1) + D(0.2) == Decimal("0.3")


# ---------- regressions: IBAN missing or invalid ----------

def test_missing_iban_is_yellow_and_renders(day):
    from guard.risk import render
    ctx, inv = day
    x = copy.deepcopy(inv["green_normal"])
    x["iban"] = None
    d = assess(x, ctx)
    assert d.level == "yellow" and "no_iban" in d.floors
    assert d.line.startswith("The invoice has no IBAN")
    assert not any(s.error for s in d.signals), "signals that need an IBAN are skipped, not crashed"
    assert "IBAN —" in render(d, x)


def test_invalid_iban_checksum_is_yellow(day):
    ctx, inv = day
    x = copy.deepcopy(inv["green_normal"])
    good = x["iban"]
    x["iban"] = good[:-1] + ("0" if good[-1] != "0" else "1")  # one digit is wrong
    d = assess(x, ctx)
    assert d.level == "yellow" and "invalid_iban" in d.floors
    assert "checksum" in d.line


def test_spaced_lowercase_iban_is_same_iban(day):
    ctx, inv = day
    x = copy.deepcopy(inv["green_normal"])
    raw = x["iban"]
    x["iban"] = " ".join(raw[i:i + 4] for i in range(0, len(raw), 4)).lower()
    assert assess(x, ctx).level == "green"


def test_non_ascii_iban_is_invalid_not_crash():
    from guard.iban import is_valid
    assert not is_valid("CY93ΑΒΓ2001000000357000410005")
    assert not is_valid("")
    assert not is_valid(None)


# ---------- payment: channel and unknown outcome ----------

def test_pdf_invoice_is_not_sent_to_remittance(day):
    ctx, inv = _fresh(day)
    gid = inv["green_normal"]["id"]  # green, but it arrived as a PDF from email
    res = pm.pay([gid], ctx, pm.Ledger())
    assert res["accepted"] == [] and res["file"] is None
    assert res["rejected"] == [{"id": gid, "reason": "channel_email_pdf_pay_in_1bank"}]


def test_unknown_after_timeout_blocks_resend(day):
    ctx, inv = _fresh(day)
    j = _as_jinius(ctx, inv["green_normal"])
    ledger = pm.Ledger()
    bid = pm.pay([j["id"]], ctx, ledger)["batch_id"]
    pm.mark_unknown(bid, ctx, ledger)
    assert ledger.of(j) == pm.UNKNOWN and ledger.batches[bid]["status"] == pm.UNKNOWN
    again = pm.pay([j["id"]], ctx, ledger)
    assert again["accepted"] == [] and again["rejected"][0]["reason"] == "payment_status_unknown"


def test_cancel_red_invoice_blocks_payment(day):
    import pytest
    ctx, inv = _fresh(day)
    ledger = pm.Ledger()
    red = inv["red_forgery"]
    pm.cancel(ctx, red, ledger)
    assert ledger.of(red) == pm.CANCELLED
    assert pm.pay([red["id"]], ctx, ledger)["rejected"][0]["reason"] == "payment_status_cancelled"
    with pytest.raises(ValueError, match="payment_status_cancelled"):
        pm.cancel(ctx, red, ledger)  # cancellation is irreversible and cannot be repeated
    with pytest.raises(ValueError, match="risk_green"):
        pm.cancel(ctx, inv["green_normal"], ledger)  # there is no reason to cancel a green invoice


def test_confirm_only_yellow_and_unpaid(day):
    import pytest
    ctx, inv = _fresh(day)
    ledger = pm.Ledger()
    with pytest.raises(ValueError, match="risk_red"):
        pm.confirm(ctx, inv["red_forgery"], ledger)
    with pytest.raises(ValueError, match="risk_green"):
        pm.confirm(ctx, inv["green_normal"], ledger)
    y = inv["yellow_new_supplier"]
    pm.cancel(ctx, y, ledger)
    with pytest.raises(ValueError, match="payment_status_cancelled"):
        pm.confirm(ctx, y, ledger)
    pm.confirm(ctx, inv["yellow_bank_change"], ledger)  # yellow and unpaid: allowed
    assert assess(inv["yellow_bank_change"], ctx).level == "green"


def test_pay_retry_with_same_request_id_makes_no_second_batch(day):
    ctx, inv = _fresh(day)
    j = _as_jinius(ctx, inv["green_normal"])
    ledger = pm.Ledger()
    first = pm.pay([j["id"]], ctx, ledger, request_id="req-1")
    assert pm.lookup_request("req-1", ledger) == first      # the response was lost; the server remembers
    again = pm.pay([j["id"]], ctx, ledger, request_id="req-1")
    assert again == first and len(ledger.batches) == 1      # the retry does not create a second batch
    assert pm.lookup_request("req-unknown", ledger) is None  # the request never reached the server


# ---------- the 12-invoice day ----------

def test_day_is_eight_green_two_yellow_two_red(day):
    ctx, inv = day
    levels = [assess(x, ctx).level for x in ctx.today]
    assert len(levels) == 12
    assert (levels.count("green"), levels.count("yellow"), levels.count("red")) == (8, 2, 2)


# ---------- targeted fraud scenarios ----------

def _with(ctx, inv, **changes):
    """A copy of the context and invoice with the given changes; ctx.today holds only this invoice."""
    c = copy.copy(ctx)
    c.emails = dict(ctx.emails)
    i = {**inv, **changes}
    c.today = [i]
    return c, i


def test_red_case_names_the_fraudsters_phone_and_sends_the_owner_to_the_reference_number(day):
    """Scenario "confirm by phone": the email says call +357 99 412 337. Herkos says call the Jinius number."""
    ctx, inv = day
    d = assess(inv["red_forgery"], ctx)
    assert "phone_mismatch" in fired(d)
    assert "+357 22 000 101, not the number ending 337" in d.action


def test_phone_in_email_that_differs_from_reference_makes_green_yellow(day):
    ctx, inv = day
    c, i = _with(ctx, inv["green_normal"], email_id="E-X")
    c.emails["E-X"] = {"subject": "Invoice", "body": "Questions? Call us on 99 123 456."}
    d = assess(i, c)
    assert d.level == "yellow" and fired(d) == {"phone_mismatch"}
    assert "ending 456" in d.line and "not the number ending 456" in d.action


@pytest.mark.parametrize("body", [
    "Call us on +357 25 000 105 if anything is unclear.",       # the reference number, with country code
    "Tel: 25000105",                                            # the reference number, no spaces
    "Pay to CY93 0020 0100 0000 3570 0041 0005, total 418.00, invoice LBS/2026/324 of 23.11.2026",  # no phone
])
def test_no_phone_signal_for_the_reference_number_or_for_ibans_and_amounts(day, body):
    ctx, inv = day
    c, i = _with(ctx, inv["green_normal"], email_id="E-X")
    c.emails["E-X"] = {"subject": "Invoice", "body": body}
    assert "phone_mismatch" not in fired(assess(i, c))


def test_no_phone_signal_without_a_reference_number(day):
    ctx, inv = day
    c, i = _with(ctx, inv["yellow_new_supplier"], email_id="E-X")      # Paphos: no phone on record
    c.emails["E-X"] = {"subject": "Invoice", "body": "Call 99 123 456"}
    assert "phone_mismatch" not in fired(assess(i, c))


@pytest.mark.parametrize("variant", ["LBS-2026-324", "lbs/2026/324", "LBS 2026 324", "LBS2026324"])
def test_duplicate_is_found_when_only_punctuation_or_case_differs(day, variant):
    """Scenario "repeat invoice the system did not recognise": the second copy rewrites the number."""
    ctx, inv = day
    original, dup = inv["green_normal"], {**inv["red_duplicate"], "invoice_no": variant}
    c = copy.copy(ctx)
    c.today = [original, dup]
    d = assess(dup, c)
    assert d.level == "red" and "duplicate" in fired(d)


def test_leading_zeros_keep_invoice_numbers_apart(day):
    ctx, inv = day
    original, other = inv["green_normal"], {**inv["red_duplicate"], "invoice_no": "LBS/2026/0324"}
    c = copy.copy(ctx)
    c.today = [original, other]
    assert "duplicate" not in fired(assess(other, c))


def test_payment_does_not_send_a_renumbered_duplicate_twice(day):
    from guard.payment import same_document
    ctx, inv = day
    assert same_document(inv["green_normal"], {**inv["red_duplicate"], "invoice_no": "LBS-2026-324"})


def test_small_amount_to_a_new_iban_is_still_yellow(day):
    """Scenario "small payments": €50 to a new IBAN of a known supplier is not waved through."""
    ctx, inv = day
    new_iban = inv["yellow_bank_change"]["iban"]
    c, i = _with(ctx, inv["green_normal"], amount=50.0, iban=new_iban)
    d = assess(i, c)
    assert d.level != "green" and "new_iban" in d.floors
