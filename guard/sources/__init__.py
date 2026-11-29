"""Where invoices come from, kept apart from the checks.

chain() tries sources in order and returns the first that answers. Every attempt that actually
made a call goes to the call feed; a source that is not configured (NotConfigured, e.g. no Jinius
credentials in .env) or not implemented made no call and is not shown there, so the feed never
claims a LIVE call that did not happen. load_day() builds the payment day: Jinius invoices (live,
else the stub) plus PDF invoices from the mailbox. A live Jinius connection replaces one module.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Protocol

from ..apilog import ApiLog
from ..clock import Clock
from ..data import Context, load

SERVICE = "Jinius"


class SourcesUnavailable(Exception):
    """Every source in the chain failed. The message lists each reason."""


class NotConfigured(Exception):
    """The source has no credentials or settings: it made no call, the chain moves on silently."""


class InvoiceSource(Protocol):
    name: str
    origin: str      # LIVE | MOCK | FIXTURE

    def fetch(self, pay_day: date) -> list[dict]: ...


def chain(sources: list[InvoiceSource], pay_day: date, apilog: ApiLog | None = None,
          clock: Clock | None = None) -> tuple[list[dict], InvoiceSource]:
    """First source that answers without an exception wins. Returns (invoices, that source)."""
    reasons = []
    for src in sources:
        start = clock.now() if clock else None
        try:
            invoices = src.fetch(pay_day)
        except (NotConfigured, NotImplementedError) as exc:  # no call was made: nothing to show in the feed
            reasons.append(f"{src.name}: {exc}")
            continue
        except Exception as exc:  # a real attempt failed: show it, then move on to the next source
            if not getattr(src, "logs_own_calls", False):
                _log(apilog, clock, start, 503, src)
            reasons.append(f"{src.name}: {exc}")
            continue
        if not getattr(src, "logs_own_calls", False):
            _log(apilog, clock, start, 200, src)
        return invoices, src
    raise SourcesUnavailable("all invoice sources failed: " + "; ".join(reasons))


def _log(apilog: ApiLog | None, clock: Clock | None, start, status: int, src) -> None:
    if apilog:
        ms = int((clock.now() - start).total_seconds() * 1000) if clock else 0
        apilog.log_call(SERVICE, "GET", getattr(src, "path_template", "/invoices"), status, ms, src.origin)


class FixtureSource:
    """PDF invoices that arrived by email (synthetic data from tools/synthetic_data)."""
    name, origin = "fixture_pdf", "FIXTURE"

    def __init__(self, root: Path) -> None:
        self.path = Path(root) / "data" / "fixtures" / "invoices_today.json"

    def fetch(self, pay_day: date) -> list[dict]:
        return [{**inv, "origin": self.origin} for inv in json.loads(self.path.read_text(encoding="utf-8"))["invoices"]]


def _order(inv: dict) -> tuple:
    """Mailbox PDFs in arrival order (PDF-<n>), then Jinius invoices by issue date and number."""
    tail = inv["id"].rsplit("-", 1)[-1]
    if inv.get("channel") != "jinius" and tail.isdigit():
        return 0, int(tail), "", ""
    return 1, 0, inv.get("date") or "", inv.get("invoice_no") or ""


def load_day(root: Path, apilog: ApiLog | None = None, clock: Clock | None = None,
             settings=None) -> tuple[Context, list[dict]]:
    """Context plus the merged day. ctx.today is replaced by the merged list (duplicates are judged on it)."""
    from ..settings import Settings
    from .jinius import JiniusLiveSource, JiniusStubSource  # local import: jinius imports this package
    ctx, _ = load(root)
    settings = settings or Settings()        # defaults: no Jinius credentials -> the stub
    live = JiniusLiveSource(ctx, settings, clock=clock, apilog=apilog)
    jinius, source = chain([live, JiniusStubSource(ctx)], ctx.pay_day, apilog, clock)
    ctx.jinius_origin = source.origin
    if settings.jinius_debtor_account or settings.remittance_channel == "live":          # the account authorised in Jinius "Pay others with 1bank"
        ctx.client = {**ctx.client, "boc_account_number": settings.jinius_debtor_account}
    invoices = sorted(jinius + FixtureSource(root).fetch(ctx.pay_day), key=_order)
    ctx.today = invoices
    return ctx, invoices
