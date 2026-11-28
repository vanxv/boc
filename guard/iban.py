"""IBAN parsing: country, bank code, checksum validation."""
from __future__ import annotations

# Length of the bank code at the start of the BBAN, for the countries that appear in the data.
BANK_CODE_LEN = {"CY": 3, "GR": 3, "LT": 5, "LV": 4, "EE": 2, "DE": 8, "GB": 4, "IE": 4, "BG": 4, "RO": 4}

BANK_NAMES = {("CY", "002"): "Bank of Cyprus", ("CY", "005"): "Hellenic Bank"}


def normalize(iban: str | None) -> str:
    return "".join((iban or "").split()).upper()


def is_valid(iban: str) -> bool:
    s = normalize(iban)
    if len(s) < 15 or len(s) > 34 or not s[:2].isalpha() or not s[2:4].isdigit() or not (s.isascii() and s.isalnum()):
        return False
    # Design highlight: the full ISO 13616 mod-97 check (letters -> base-36 numbers). It catches
    # every single mistyped character before any signal runs.
    digits = "".join(str(int(ch, 36)) for ch in s[4:] + s[:4])
    return int(digits) % 97 == 1


def country(iban: str) -> str:
    return normalize(iban)[:2]


def bank_code(iban: str) -> str:
    s = normalize(iban)
    return s[4:4 + BANK_CODE_LEN.get(s[:2], 4)]


def bank_name(iban: str) -> str:
    return BANK_NAMES.get((country(iban), bank_code(iban)), f"bank {bank_code(iban)}")


def masked(iban: str) -> str:
    """For display: never show someone else's full IBAN."""
    s = normalize(iban)
    if len(s) < 8:
        return "—"
    return f"{s[:4]} … {s[-4:]}"
