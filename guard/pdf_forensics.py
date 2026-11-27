"""Проверка самого PDF-файла: правили ли реквизиты в готовом счёте.

Только метаданные и текстовый слой (pypdf, pdfplumber), без OCR. Скан без текстового слоя
не проверяется: сигнал падает, и счёт получает минимум «жёлтый» (fail-closed).

Аномалии:
  iban_font        строка с IBAN набрана другим шрифтом или кеглем
  covered_text     под IBAN в текстовом слое лежит другой текст
  white_patch      под IBAN лежит белый прямоугольник
  template_block   шаблон как в прошлом счёте поставщика, а блок реквизитов другой
  incremental      файл дописан поверх: несколько %%EOF
  producer_changed файл сделан другой программой, чем прошлые счета
  mod_after_create файл изменён заметно позже создания

Совпадение шаблона само по себе не аномалия: при легитимной смене банка шаблон тоже прежний.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pdfplumber
from pypdf import PdfReader

from . import iban as ib
from .data import Context
from .network import _days
from .signals import SignalResult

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
    """Подписи шаблона: слова без цифр и их места."""
    return {(w["text"], round(w["x0"]), round(w["top"]))
            for w in page.extract_words() if not any(ch.isdigit() for ch in w["text"])}


def _span(minutes: float) -> str:
    if minutes >= 24 * 60:
        d = round(minutes / (24 * 60))
        return _days(d)
    if minutes >= 60:
        return f"{round(minutes / 60)} h"
    return f"{round(minutes)} min"


def analyze(pdf: Path, expected_iban: str, previous: Path | None = None, mod_after_create_min: int = 10) -> dict:
    """Возвращает {"anomalies": [{"code", "text"}], "facts": {...}}. Бросает исключение, если проверить нельзя."""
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

    # 1. Шрифт строки с IBAN
    ref_font = prev["line"].font if prev and prev["line"] else body
    ref_size = prev["line"].size if prev and prev["line"] else target.size
    if target.font != ref_font or abs(target.size - ref_size) > 0.2:
        anomalies.append({"code": "iban_font", "text": "the IBAN block is set in a different font",
                          "detail": f"{target.font} {target.size:g} pt; the previous invoice and the rest of the document use {ref_font} {ref_size:g} pt"})

    # 2. Текст под IBAN и 3. белый прямоугольник
    under = [ln for ln in lines if ln is not target and _overlap(ln, target.x0, target.x1, target.top, target.bottom)]
    if under:
        anomalies.append({"code": "covered_text", "text": "different text remains in the file under the new IBAN"})
    patches = [r for r in rects if r.get("fill") and _is_white(r.get("non_stroking_color"))
               and _overlap(target, r["x0"], r["x1"], r["top"], r["bottom"])]
    if patches:
        anomalies.append({"code": "white_patch", "text": "the payment details are covered by a white rectangle"})

    # 4. Шаблон прошлого счёта
    if prev:
        common = len(tmpl & prev["tmpl"]) / max(len(prev["tmpl"]), 1)
        facts["template_similarity"] = round(common, 2)
        facts["template_match"] = common >= 0.6
        pl = prev["line"]
        block_differs = pl is not None and (pl.font != target.font or abs(pl.top - target.top) > 2 or abs(pl.x0 - target.x0) > 2)
        if facts["template_match"] and block_differs:
            anomalies.append({"code": "template_block",
                              "text": "same template as the supplier's previous invoice, but a different payment details block"})

    # 5. Инкрементальное сохранение
    if facts["eof_count"] > 1:
        anomalies.append({"code": "incremental",
                          "text": f"the file was appended to after the original (versions in file: {facts['eof_count']})"})

    # 6. Программа
    producer, creator = meta.get("/Producer"), meta.get("/Creator")
    facts["producer"] = producer
    if prev:
        p_prod, p_creat = prev["meta"].get("/Producer"), prev["meta"].get("/Creator")
        if producer != p_prod or (creator and p_creat and creator != p_creat):
            anomalies.append({"code": "producer_changed",
                              "text": f"the file was made by a different program ({producer}); previous invoices used {p_prod}"})

    # 7. Даты
    created = getattr(meta, "creation_date", None)
    modified = getattr(meta, "modification_date", None)
    if created and modified:
        minutes = (modified - created).total_seconds() / 60
        facts["minutes_after_create"] = round(minutes)
        if minutes > mod_after_create_min:
            anomalies.append({"code": "mod_after_create", "text": f"the file was modified {_span(minutes)} after creation"})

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
