"""All user-facing decision texts in one place: {code: template}.

Vocabulary rules (locked by tests/test_texts.py):
  * "stopped before payment", never "blocked";
  * "no signals in N checks", never "safe";
  * no confidence percentages;
  * facts that come from simulated data carry "(MOCK)".
Templates use str.format placeholders; counts are pluralized with plural().
"""
from __future__ import annotations

MOCK_MARK = " (MOCK)"

TEXTS: dict[str, str] = {
    # --- history and IBAN signals
    "details_changed": "IBAN does not match {payments} to this supplier",
    "iban_country_change": "IBAN is in a different country ({country}); previously only {countries}",
    "iban_bank_change": "different bank ({bank})",
    "iban_first_payment": "first payment to this IBAN",
    "atypical_amount": "amount €{amount} is above usual (median €{median})",
    "urgency": "the email pressures for quick payment",
    "phone_mismatch": "the email or invoice gives a different phone number (ending {phone}) than the supplier's record",
    "duplicate_paid": "invoice {no} already paid{modified}",
    "duplicate_today": "invoice {no} arrived a second time today{modified}",
    "duplicate_modified": ", but its amount or IBAN has changed",
    # --- bank network (MOCK data of other clients)
    "network": "this IBAN was seen at {clients} within {days}{mark}",
    # --- PDF forensics
    "iban_font": "the IBAN block is set in a different font",
    "iban_font_detail": "{font} {size} pt; the previous invoice and the rest of the document use {ref_font} {ref_size} pt",
    "covered_text": "different text remains in the file under the new IBAN",
    "white_patch": "the payment details are covered by a white rectangle",
    "template_block": "same template as the supplier's previous invoice, but a different payment details block",
    "incremental": "the file was appended to after the original (versions in file: {versions})",
    "producer_changed": "the file was made by a different program ({producer}); previous invoices used {previous}",
    "mod_after_create": "the file was modified {span} after creation",
    # --- risk floors and fallbacks
    "no_iban": "the invoice has no IBAN, so the payment details cannot be checked",
    "no_iban_jinius": "Jinius invoices carry no IBAN and there is no verified IBAN for this supplier in your records",
    "invalid_iban": "the invoice IBAN is invalid: checksum mismatch",
    "no_history": "this supplier has no payment history yet",
    "iban_differs_from_history": "IBAN does not match previous payments to this supplier",
    "signal_failed": "{check} failed to run",
    "checks_disabled": "checks are disabled",
    "no_signals": "no signals in {n} checks",
    # --- names of checks (used in "failed to run")
    "check_details_changed": "history comparison",
    "check_iban_context": "country and bank check",
    "check_network": "bank network check",
    "check_pdf_forensics": "PDF check",
    "check_atypical_amount": "amount check",
    "check_urgency": "email check",
    "check_phone_mismatch": "phone number check",
    "check_duplicate": "duplicate check",
    # --- recommended actions
    "call_with_phone": "call the supplier on the number from {source}: {phone} (not the number from the email)",
    "call_not_other_phone": "call the supplier on the number from {source}: {phone}, not the number ending {other} given in the email or invoice",
    "call_without_phone": "call the supplier on the number from the contract or their website, not from the email",
    "vop_warning": " If the bank shows \"close match\" or \"no match\", it is not a typo: do not proceed without a call.",
    "action_red": "Stopped before payment. Do not pay until you verify: {call}.{vop}",
    "action_yellow": "Confirm the payment details before paying: {call}.{vop}",
    "action_no_iban": "Get the payment details from the supplier by phone and pay in 1bank: {call}.",
    "action_green": "OK to pay.",
    # --- console rendering
    "mock_note": "[MOCK: other clients' data is simulated]",
}


def plural(n: int, noun: str) -> str:
    """'1 payment', '14 payments'. Regular English nouns only."""
    return f"{n} {noun}" + ("" if n == 1 else "s")


def text(code: str, **values) -> str:
    return TEXTS[code].format(**values)
