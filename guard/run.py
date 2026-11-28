"""Run the payment day in the console: .venv/bin/python -m guard.run"""
from __future__ import annotations

from .sources import load_day
from .risk import assess, render
from .settings import ROOT


def main() -> None:
    ctx, invoices = load_day(ROOT)
    for inv in invoices:
        print(render(assess(inv, ctx), inv))
        print()


if __name__ == "__main__":
    main()
