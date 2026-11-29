"""Money: Decimal only. Floats from JSON go through str, so 0.1 + 0.2 errors never creep in.

All money arithmetic goes through this module (Decimal end to end, ROUND_HALF_UP to the cent),
which is why scoring, the UI and the pain.001 XML always agree to the cent."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


def D(x) -> Decimal:
    return x if isinstance(x, Decimal) else Decimal(str(x))


def q(x) -> Decimal:
    return D(x).quantize(CENT, rounding=ROUND_HALF_UP)


def fmt(x) -> str:
    """'1840.00' is the amount format used in the XML."""
    return f"{q(x):.2f}"
