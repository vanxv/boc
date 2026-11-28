"""Check of the PDF file itself: were the payment details edited in a finished invoice.

Metadata and the text layer only (pypdf, pdfplumber), no OCR. A scan without a text layer
is not checked: the signal fails and the invoice gets at least "yellow" (fail-closed).

Anomalies:
  iban_font        the IBAN line is set in a different font or size
  covered_text     other text lies under the IBAN in the text layer
  white_patch      a white rectangle lies under the IBAN
  template_block   same template as the supplier's previous invoice, but a different payment-details block
  incremental      the file was appended to: several %%EOF markers
  producer_changed the file was made by a different program than previous invoices
  mod_after_create the file was modified noticeably later than it was created

A template match alone is not an anomaly: after a legitimate bank change the template stays the same too.

Design highlight: seven independent, explainable forensic checks with no ML and no OCR. They are
fast and deterministic, and each anomaly comes with a plain-language reason the owner can act on.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pdfplumber
from pypdf import PdfReader

from . import iban as ib
from .data import Context
from .signals import SignalResult
from .texts import plural, text

PRIORITY = ["iban_font", "covered_text", "white_patch", "template_block",
            "incremental", "producer_changed", "mod_after_create"]


@dataclass
class Line:
    text: str
    font: str
    size: float
    x0: float
    x1: float
    top: float
    bottom: float


def _lines(page) -> list[Line]:
    words = page.extract_words(extra_attrs=["fontname", "size"])
    groups: dict[tuple, list[dict]] = {}
    for w in words:
        groups.setdefault((round(w["top"]), w["fontname"], round(w["size"], 1)), []).append(w)
    out = []
    for (_, font, size), ws in groups.items():
        ws.sort(key=lambda w: w["x0"])
        out.append(Line(" ".join(w["text"] for w in ws), font, size,
                        min(w["x0"] for w in ws), max(w["x1"] for w in ws),
                        min(w["top"] for w in ws), max(w["bottom"] for w in ws)))
    return out


def _overlap(a: Line, b_x0: float, b_x1: float, b_top: float, b_bottom: float) -> bool:
    h = min(a.x1, b_x1) - max(a.x0, b_x0)
    v = min(a.bottom, b_bottom) - max(a.top, b_top)
    return h > 0 and v > 0.5 * (a.bottom - a.top)


def _is_white(color) -> bool:
    if color is None:
        return False
    vals = color if isinstance(color, (list, tuple)) else (color,)
    return len(vals) in (1, 3) and all(abs(float(v) - 1.0) < 0.01 for v in vals)


def _body_font(page) -> str:
    fonts = Counter(ch["fontname"] for ch in page.chars if "bold" not in ch["fontname"].lower())
    return fonts.most_common(1)[0][0] if fonts else ""


def _iban_line(lines: list[Line], iban: str | None) -> Line | None:
    for ln in lines:
        flat = ib.normalize(ln.text)
        if iban and ib.normalize(iban) in flat:
            return ln
        if iban is None and flat.startswith("IBAN:"):
            return ln
    return None


def _template_words(page) -> set[tuple]:
    """Template labels: words without digits, and their positions."""
    return {(w["text"], round(w["x0"]), round(w["top"]))
            for w in page.extract_words() if not any(ch.isdigit() for ch in w["text"])}


def _span(minutes: float) -> str:
    if minutes >= 24 * 60:
        d = round(minutes / (24 * 60))
        return plural(d, "day")
    if minutes >= 60:
        return f"{round(minutes / 60)} h"
    return f"{round(minutes)} min"


def analyze(pdf: Path, expected_iban: str, previous: Path | None = None, mod_after_create_min: int = 10) -> dict:
    """Returns {"anomalies": [{"code", "text"}], "facts": {...}}. Raises if the file cannot be checked."""
    raw = Path(pdf).read_bytes()
    meta = PdfReader(pdf).metadata or {}
    anomalies: list[dict] = []
    facts: dict = {"eof_count": raw.count(b"%%EOF")}

    with pdfplumber.open(pdf) as doc:
        page = doc.pages[0]
        lines = _lines(page)
        target = _iban_line(lines, expected_iban)
        if target is None:
            raise ValueError("the PDF text layer does not contain the invoice IBAN (scans without text are not checked)")
        body = _body_font(page)
        rects = page.rects
        tmpl = _template_words(page)
    facts.update({"iban_font": target.font, "iban_size": target.size, "body_font": body})

    prev = None
    if previous and Path(previous).exists():
        with pdfplumber.open(previous) as pdoc:
            ppage = pdoc.pages[0]
            prev = {"line": _iban_line(_lines(ppage), None), "tmpl": _template_words(ppage)}
        prev["meta"] = PdfReader(previous).metadata or {}

    # 1. Font of the IBAN line
    ref_font = prev["line"].font if prev and prev["line"] else body
    ref_size = prev["line"].size if prev and prev["line"] else target.size
    if target.font != ref_font or abs(target.size - ref_size) > 0.2:
        anomalies.append({"code": "iban_font", "text": text("iban_font"),
                          "detail": text("iban_font_detail", font=target.font, size=f"{target.size:g}",
                                         ref_font=ref_font, ref_size=f"{ref_size:g}")})

    # 2. Text under the IBAN and 3. white rectangle
    under = [ln for ln in lines if ln is not target and _overlap(ln, target.x0, target.x1, target.top, target.bottom)]
    if under:
        anomalies.append({"code": "covered_text", "text": text("covered_text")})
    patches = [r for r in rects if r.get("fill") and _is_white(r.get("non_stroking_color"))
               and _overlap(target, r["x0"], r["x1"], r["top"], r["bottom"])]
    if patches:
        anomalies.append({"code": "white_patch", "text": text("white_patch")})

    # 4. Template of the previous invoice
    if prev:
        common = len(tmpl & prev["tmpl"]) / max(len(prev["tmpl"]), 1)
        facts["template_similarity"] = round(common, 2)
        facts["template_match"] = common >= 0.6
        pl = prev["line"]
        block_differs = pl is not None and (pl.font != target.font or abs(pl.top - target.top) > 2 or abs(pl.x0 - target.x0) > 2)
        if facts["template_match"] and block_differs:
            anomalies.append({"code": "template_block",
                              "text": text("template_block")})

    # 5. Incremental save
    if facts["eof_count"] > 1:
        anomalies.append({"code": "incremental",
                          "text": text("incremental", versions=facts["eof_count"])})

    # 6. Producer program
    producer, creator = meta.get("/Producer"), meta.get("/Creator")
    facts["producer"] = producer
    if prev:
        p_prod, p_creat = prev["meta"].get("/Producer"), prev["meta"].get("/Creator")
        if producer != p_prod or (creator and p_creat and creator != p_creat):
            anomalies.append({"code": "producer_changed",
                              "text": text("producer_changed", producer=producer, previous=p_prod)})

    # 7. Dates
    created = getattr(meta, "creation_date", None)
    modified = getattr(meta, "modification_date", None)
    if created and modified:
        minutes = (modified - created).total_seconds() / 60
        facts["minutes_after_create"] = round(minutes)
        if minutes > mod_after_create_min:
            anomalies.append({"code": "mod_after_create", "text": text("mod_after_create", span=_span(minutes))})

    anomalies.sort(key=lambda a: PRIORITY.index(a["code"]))
    return {"anomalies": anomalies, "facts": facts}


def pdf_forensics(invoice: dict, ctx: Context, cfg: dict) -> SignalResult:
    c = cfg["signals"]["pdf_forensics"]
    if not invoice.get("pdf"):
        return SignalResult("pdf_forensics", False, facts={"skipped": "invoice without PDF"})
    res = analyze(ctx.pdf_path(invoice["pdf"]), invoice["iban"],
                  ctx.previous_pdfs.get(invoice["supplier_id"]), c["mod_after_create_min"])
    found = res["anomalies"]
    facts = {**res["facts"], "anomalies": found}
    if not found:
        return SignalResult("pdf_forensics", False, facts=facts)
    points = min(c["weight_each"] * len(found), c["max"])
    return SignalResult("pdf_forensics", True, points, found[0]["text"], facts)
