"""Check settings. The values match the config.yaml block in BRIEF.md.

Design highlight: every weight and threshold lives in this one declarative table, so tuning the
risk model is a config change, not a code change. make_config() deep-copies the defaults, so an
override made in one test or request can never leak into another."""
from __future__ import annotations

import copy

DEFAULT_CONFIG: dict = {
    "signals": {
        "details_changed": {"enabled": True, "weight": 40, "min_history": 3},
        "iban_context": {"enabled": True, "weights": {"country": 20, "bank": 5, "first_payment": 10}},
        "network": {"enabled": True, "weight": 40, "window_days": 14, "min_clients": 2, "min_suppliers": 2},
        "pdf_forensics": {"enabled": True, "weight_each": 15, "max": 30, "mod_after_create_min": 10},
        "atypical_amount": {"enabled": True, "weight": 15, "factor": 1.5, "last_n": 10, "min_history": 3},
        "urgency": {"enabled": True, "weight": 10},
        "duplicate": {"enabled": True},
    },
    "risk": {"green_below": 20, "red_from": 60},
}


def make_config(overrides: dict | None = None) -> dict:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    for section, values in (overrides or {}).items():
        for key, val in values.items():
            if isinstance(val, dict) and isinstance(cfg[section].get(key), dict):
                cfg[section][key].update(val)
            else:
                cfg[section][key] = val
    return cfg
