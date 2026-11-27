"""Прогон платёжного дня в консоли: .venv/bin/python -m guard.run"""
from __future__ import annotations

from .data import load
from .risk import assess, render


def main() -> None:
    ctx, invoices = load()
    for inv in invoices:
        print(render(assess(inv, ctx), inv))
        print()


if __name__ == "__main__":
    main()
