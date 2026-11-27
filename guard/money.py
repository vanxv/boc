"""Деньги: только Decimal. float из JSON переводится через str, чтобы не тащить 0.1+0.2."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


def D(x) -> Decimal:
    return x if isinstance(x, Decimal) else Decimal(str(x))


def q(x) -> Decimal:
    return D(x).quantize(CENT, rounding=ROUND_HALF_UP)


def fmt(x) -> str:
    """'1840.00' — формат сумм в XML."""
    return f"{q(x):.2f}"
