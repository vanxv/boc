"""Persistence: the ledger, confirmed IBANs and the journal survive a restart.

Files in the state directory:
  ledger.json           status per document key, batches (with submitted_at), pay requests; schema_version 1
  confirmed_ibans.json  {supplier_id: [iban, ...]}  - the only file that holds full IBANs (it is the reference)
  journal.jsonl         append-only {ts, event, ...}; IBANs masked

The remittance file is never stored here: it carries full IBANs and is only needed at submission time.
A corrupted file stops startup with a clear error; it is never silently reset.
"""
from __future__ import annotations

import json
import os
import shutil
from datetime import date, datetime
from pathlib import Path

from . import iban as ib
from .data import Context
from .payment import CANCELLED, PAID, PENDING, REPORTED, UNKNOWN, UNPAID, Ledger, record_history

SCHEMA_VERSION = 1
LEDGER, CONFIRMED, JOURNAL = "ledger.json", "confirmed_ibans.json", "journal.jsonl"
CONFIRMED_AT = "confirmed_at.json"   # {supplier_id: {sha256(iban)[:24]: "YYYY-MM-DD"}}; no full IBANs
KEEP_ON_RESET = ("boc_session.json",)
STATUSES = {UNPAID, PENDING, PAID, UNKNOWN, CANCELLED, REPORTED}


class StateError(Exception):
    """A state file is unreadable or malformed."""


# ---------------------------------------------------------------- helpers

def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise StateError(f"State file {path} is corrupted ({exc}). Fix it or delete it "
                         f"(demo mode: POST /api/demo/reset) and restart.") from exc


def _bad(path: Path, why: str) -> StateError:
    return StateError(f"State file {path} is malformed: {why}. Fix it or delete it and restart.")


def _key(doc: tuple) -> str:
    return "|".join(doc)


def _unkey(path: Path, text: str) -> tuple[str, str, str]:
    parts = text.split("|", 2)
    if len(parts) != 3:
        raise _bad(path, f"bad document key {text!r}")
    return parts[0], parts[1], parts[2]


# ---------------------------------------------------------------- load / save

def load_state(ctx: Context, state_dir: Path) -> Ledger:
    """Read the ledger and merge persisted confirmed IBANs into ctx.suppliers. No files -> empty Ledger."""
    state_dir = Path(state_dir)
    ledger = Ledger()

    path = state_dir / LEDGER
    raw = _read_json(path)
    if raw is not None:
        if not isinstance(raw, dict) or raw.get("schema_version") != SCHEMA_VERSION:
            raise _bad(path, f"expected an object with schema_version {SCHEMA_VERSION}")
        status, batches, requests = raw.get("status"), raw.get("batches"), raw.get("requests")
        if not (isinstance(status, dict) and isinstance(batches, dict) and isinstance(requests, dict)):
            raise _bad(path, "status, batches and requests must be objects")
        for k, v in status.items():
            if v not in STATUSES:
                raise _bad(path, f"unknown status {v!r}")
            ledger.status[_unkey(path, k)] = v
        for bid, b in batches.items():
            if not (isinstance(b, dict) and isinstance(b.get("ids"), list) and "status" in b):
                raise _bad(path, f"bad batch {bid!r}")
        ledger.batches, ledger.requests = batches, requests
        if isinstance(raw.get("salt"), str) and raw["salt"]:
            ledger.salt = raw["salt"]
        by_id = {x["id"]: x for x in ctx.today}
        for b in batches.values():          # executed or partly executed: replay the paid invoices
            for i in b["ids"]:
                if i in by_id and ledger.of(by_id[i]) == PAID:
                    record_history(ctx, by_id[i], b.get("submitted_at"))

    path = state_dir / CONFIRMED
    raw = _read_json(path)
    if raw is not None:
        if not (isinstance(raw, dict) and all(isinstance(v, list) and all(isinstance(x, str) for x in v)
                                              for v in raw.values())):
            raise _bad(path, "expected {supplier_id: [iban, ...]}")
        for sid, ibans in raw.items():
            sup = ctx.suppliers.get(sid)
            if sup is None:
                continue
            have = {ib.normalize(x) for x in sup.setdefault("confirmed_ibans", [])}
            for x in ibans:
                if ib.normalize(x) not in have:
                    sup["confirmed_ibans"].append(x)
                    have.add(ib.normalize(x))

    path = state_dir / CONFIRMED_AT
    raw = _read_json(path)
    if raw is not None:
        if not (isinstance(raw, dict) and all(isinstance(v, dict) and all(isinstance(d, str) for d in v.values())
                                              for v in raw.values())):
            raise _bad(path, "expected {supplier_id: {iban_key: date}}")
        for sid, stamps in raw.items():
            try:
                for d in stamps.values():
                    date.fromisoformat(d)
            except ValueError as exc:
                raise _bad(path, str(exc)) from exc
            if sid in ctx.suppliers:
                ctx.suppliers[sid].setdefault("confirmed_at", {}).update(stamps)
    return ledger


def _public_request(result: dict) -> dict:
    return {**result, "file": None, "xml": None}   # the remittance file carries full IBANs


def save_state(ledger: Ledger, ctx: Context, state_dir: Path, now: datetime) -> None:
    """Write everything atomically. Journal entries without a `ts` are the not-yet-saved ones."""
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)

    _write_atomic(state_dir / LEDGER, json.dumps({
        "schema_version": SCHEMA_VERSION,
        "status": {_key(k): v for k, v in ledger.status.items()},
        "batches": ledger.batches,
        "requests": {rid: _public_request(r) for rid, r in ledger.requests.items()},
        "salt": ledger.salt,
    }, ensure_ascii=False, indent=2) + "\n")

    _write_atomic(state_dir / CONFIRMED, json.dumps(
        {sid: s.get("confirmed_ibans", []) for sid, s in ctx.suppliers.items() if s.get("confirmed_ibans")},
        ensure_ascii=False, indent=2) + "\n")

    _write_atomic(state_dir / CONFIRMED_AT, json.dumps(
        {sid: s["confirmed_at"] for sid, s in ctx.suppliers.items() if s.get("confirmed_at")},
        ensure_ascii=False, indent=2) + "\n")

    fresh = [e for e in ledger.journal if "ts" not in e]
    if fresh:
        with open(state_dir / JOURNAL, "a", encoding="utf-8") as f:
            for e in fresh:
                e["ts"] = now.isoformat()
                f.write(json.dumps({"ts": e["ts"], **{k: v for k, v in e.items() if k != "ts"}},
                                   ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())


def clear_state(state_dir: Path) -> None:
    """Demo reset: delete everything in the state directory except the BoC session."""
    state_dir = Path(state_dir)
    if not state_dir.is_dir():
        return
    for entry in state_dir.iterdir():
        if entry.name in KEEP_ON_RESET:
            continue
        shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
