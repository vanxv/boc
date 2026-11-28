"""Decision wording: one vocabulary, English only, pluralization, forbidden words."""
import re

import pytest

from guard import texts
from guard.risk import assess, render

CYRILLIC = re.compile("[Ѐ-ӿ]")
FORBIDDEN = [re.compile(r"\bblocked\b", re.I), re.compile(r"\bsafe\b", re.I), re.compile("%")]


def all_output(day):
    """Every user-facing string assess() produces for the day, plus the console card."""
    ctx, _ = day
    out = []
    for inv in ctx.today:
        d = assess(inv, ctx)
        out += [d.line, d.action, render(d, inv)]
        for s in d.signals:
            out.append(s.text)
        for a in d.anomalies:
            out += [a["text"], a.get("detail", "")]
    return out


def test_no_cyrillic_in_any_output(day):
    for s in all_output(day):
        assert not CYRILLIC.search(s), s


def test_forbidden_words_absent(day):
    for s in all_output(day) + list(texts.TEXTS.values()):
        for rx in FORBIDDEN:
            assert not rx.search(s), (rx.pattern, s)


def test_every_template_is_english_and_formattable():
    for code, tpl in texts.TEXTS.items():
        assert not CYRILLIC.search(tpl), code
        fields = {f for _, f, _, _ in __import__("string").Formatter().parse(tpl) if f}
        assert texts.text(code, **{f: "x" for f in fields})


@pytest.mark.parametrize("n, noun, expected", [
    (1, "previous payment", "1 previous payment"), (14, "previous payment", "14 previous payments"),
    (1, "day", "1 day"), (5, "day", "5 days"),
    (1, "other client", "1 other client"), (3, "other client", "3 other clients"),
])
def test_plural(n, noun, expected):
    assert texts.plural(n, noun) == expected


def test_singular_forms_in_real_decisions(day):
    ctx, cases = day
    # forged invoice has 14 payments of history and 3 other clients within 5 days
    d = assess(cases["red_forgery"], ctx)
    assert "14 previous payments" in d.line and "3 other clients" in d.line and "5 days" in d.line
    # one matching payment in history -> singular
    ctx2 = type(ctx)(**{**ctx.__dict__})
    ctx2.history = [p for p in ctx.history if p["supplier_id"] != "S-KYR"] + \
        [p for p in ctx.history if p["supplier_id"] == "S-KYR"][:1]
    cfg = {"signals": {"details_changed": {"min_history": 1}}}
    from guard.config import make_config
    d = assess(cases["red_forgery"], ctx2, make_config(cfg))
    assert "does not match 1 previous payment to" in d.line


def test_red_line_reference(day):
    ctx, cases = day
    assert assess(cases["red_forgery"], ctx).line == (
        "IBAN does not match 14 previous payments to this supplier; this IBAN was seen at 3 other "
        "clients within 5 days (MOCK); the IBAN block is set in a different font")


def test_vocabulary_in_actions_and_empty_line(day):
    ctx, cases = day
    assert assess(cases["red_forgery"], ctx).action.startswith("Stopped before payment")
    assert assess(cases["green_normal"], ctx).line == "No signals in 8 checks"
    assert assess(cases["green_normal"], ctx).action == "OK to pay."
