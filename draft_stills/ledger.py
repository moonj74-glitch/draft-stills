"""Durable numeric draft-stills cap ledger. Signed: Vibe Computer Code.

New calls use a write-ahead intent_id. The latest row for an intent supersedes its
earlier rows, so a crash after the provider call leaves a numeric reserve and an
unknown actual instead of an invisible spend. Unknowns are never converted to zero.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
from contextlib import contextmanager
from pathlib import Path

from .core import MIN_TRACKABLE_USD


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) and result >= 0 else None


def _positive(value: object) -> float | None:
    result = _number(value)
    return result if result is not None and result >= MIN_TRACKABLE_USD else None


_LEGACY_ESTIMATE = re.compile(
    r"^ESTIMATE \$([0-9]+(?:\.[0-9]+)?)(?:\s+\(model price DO NOT KNOW[^)]*\))?$"
)


def _estimate(row: dict) -> float | None:
    """Read structured estimates, or only the exact documented legacy format."""
    structured = _number(row.get("estimated_cost_usd"))
    if structured is not None:
        return structured
    match = _LEGACY_ESTIMATE.fullmatch(str(row.get("cost_basis") or ""))
    return _positive(float(match.group(1))) if match else None


def _time(value: object) -> dt.datetime | None:
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return parsed if parsed.year >= 1 else None


def _verified_actual(row: dict, actual: float | None) -> bool:
    """Recompute actual from tokens and recorded/current prices; status alone is insufficient."""
    if _positive(actual) is None:
        return False
    input_tokens = _number(row.get("input_tokens"))
    output_tokens = _number(row.get("output_tokens"))
    if input_tokens is None or output_tokens is None or input_tokens + output_tokens <= 0:
        return False
    pin = _number(row.get("input_price_per_mtok"))
    pout = _number(row.get("output_price_per_mtok"))
    if pin is None or pout is None:
        from .core import PRICE_PER_MTOK
        price = PRICE_PER_MTOK.get(str(row.get("model") or ""))
        if price is None:
            return False
        pin, pout = price
    expected = (input_tokens * pin + output_tokens * pout) / 1_000_000
    return expected > 0 and math.isclose(float(actual), expected, rel_tol=1e-6, abs_tol=1e-12)


def month_ledger(log_path: str | os.PathLike[str], month: str | None = None) -> dict:
    """Read one month, counting only the latest global row per write-ahead intent.

    unknown_cap_entries have no positive trustworthy numeric charge;
    unknown_actual_entries have no recomputable actual provider cost. Either blocks
    a new paid run. Bad JSON/time is explicit and also blocks rather than disappearing.
    Unresolved prior-month intents are carried as blocking reconciliation state without
    being silently added to the new month's numeric spend.
    """
    month = month or dt.date.today().strftime("%Y-%m")
    path = Path(log_path)
    result = {
        "month": month, "entries": 0, "accounted_entries": 0,
        "actual_spend_usd": 0.0, "estimated_spend_usd": 0.0, "cap_charge_usd": 0.0,
        "unknown_cap_entries": 0, "unknown_actual_entries": 0,
        "unreadable_entries": 0, "unattributed_entries": 0, "legacy_entries": 0,
        "prior_unresolved_entries": 0, "prior_unresolved_cap_charge_usd": 0.0,
        "prior_unknown_cap_entries": 0, "prior_unknown_actual_entries": 0,
        "actual_spend_status": "VERIFIED_NUMERIC_TOTAL",
    }
    if not path.exists():
        result["status"] = "ok"
        return result
    parsed_rows: list[tuple[int, dict, dt.datetime]] = []
    for index, raw in enumerate(path.read_text(encoding="utf-8").splitlines()):
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
            if not isinstance(row, dict):
                raise ValueError("not an object")
        except (json.JSONDecodeError, ValueError):
            result["unreadable_entries"] += 1
            result["unattributed_entries"] += 1
            result["unknown_cap_entries"] += 1
            result["unknown_actual_entries"] += 1
            continue
        if row.get("program") != "draft-stills":
            continue
        parsed = _time(row.get("time"))
        if parsed is None:
            result["unreadable_entries"] += 1
            result["unattributed_entries"] += 1
            result["unknown_cap_entries"] += 1
            result["unknown_actual_entries"] += 1
            continue
        parsed_rows.append((index, row, parsed))

    # Supersede intents across the whole log, then select the requested month.
    latest: dict[tuple[str, object], tuple[int, dict, dt.datetime]] = {}
    for index, row, parsed in parsed_rows:
        intent = row.get("intent_id")
        key = ("intent", intent) if isinstance(intent, str) and intent.strip() else ("row", index)
        latest[key] = (index, row, parsed)
    current = [(index, row) for index, row, parsed in latest.values()
               if parsed.strftime("%Y-%m") == month]
    prior = [(index, row) for index, row, parsed in latest.values()
             if parsed.strftime("%Y-%m") < month]
    result["entries"] = len(current)

    # A completion row supersedes its intent; a leftover intent remains visible.
    for _, row in current:
        result["accounted_entries"] += 1
        if "cap_charge_usd" not in row:
            result["legacy_entries"] += 1
        actual = _number(row.get("cost_usd"))
        estimate = _estimate(row)
        cap = _positive(row.get("cap_charge_usd"))
        actual_known = _verified_actual(row, actual)
        if cap is None and actual_known:
            cap = float(actual)
        if cap is None:
            cap = _positive(estimate)
        if actual_known:
            result["actual_spend_usd"] += float(actual)
        else:
            result["unknown_actual_entries"] += 1
        if estimate is not None:
            result["estimated_spend_usd"] += estimate
        if cap is None:
            result["unknown_cap_entries"] += 1
        else:
            result["cap_charge_usd"] += cap

    for _, row in prior:
        actual = _number(row.get("cost_usd"))
        estimate = _estimate(row)
        cap = _positive(row.get("cap_charge_usd"))
        actual_known = _verified_actual(row, actual)
        if cap is None and actual_known:
            cap = float(actual)
        if cap is None:
            cap = _positive(estimate)
        if actual_known and cap is not None:
            continue
        result["prior_unresolved_entries"] += 1
        if cap is None:
            result["prior_unknown_cap_entries"] += 1
        else:
            result["prior_unresolved_cap_charge_usd"] += cap
        if not actual_known:
            result["prior_unknown_actual_entries"] += 1
    for key in ("actual_spend_usd", "estimated_spend_usd", "cap_charge_usd",
                "prior_unresolved_cap_charge_usd"):
        result[key] = float(result[key])  # never round a small positive charge to zero
    result["status"] = (
        "ok" if not (result["unknown_cap_entries"] or result["unknown_actual_entries"]
                     or result["unreadable_entries"] or result["prior_unresolved_entries"])
        else "RECONCILIATION_REQUIRED"
    )
    if result["unknown_actual_entries"] or result["unreadable_entries"]:
        result["actual_spend_status"] = "VERIFIED_SUBSET__ACTUAL_TOTAL_DO_NOT_KNOW"
    elif result["prior_unknown_actual_entries"]:
        result["actual_spend_status"] = "CURRENT_MONTH_VERIFIED_SUBSET__PRIOR_ACTUAL_DO_NOT_KNOW"
    return result


def month_spend(log_path: str | os.PathLike[str]) -> float:
    """Current-month numeric cap charges; inspect month_ledger for unknown/prior blocks."""
    return month_ledger(log_path)["cap_charge_usd"]


def append_ledger_row(log_path: str | os.PathLike[str], row: dict) -> None:
    """Append and fsync one intent/completion row; never rewrite earlier history."""
    if not isinstance(row.get("intent_id"), str) or not row["intent_id"].strip():
        raise ValueError("intent_id is required for every new ledger row")
    if _time(row.get("time")) is None:
        raise ValueError("a valid ISO time is required")
    for key in ("estimated_cost_usd", "cap_charge_usd"):
        if _positive(row.get(key)) is None:
            raise ValueError(f"{key} must be a finite positive number")
    if row.get("cost_usd") is not None and _positive(row.get("cost_usd")) is None:
        raise ValueError("cost_usd must be null or a finite positive number")
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
    try:
        written = os.write(descriptor, payload)
        if written != len(payload):
            raise OSError(f"short ledger write: {written} of {len(payload)} bytes")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


@contextmanager
def paid_ledger_lock(log_path: str | os.PathLike[str]):
    """Serialize draft-stills paid check/call/append sequences on this PC.

    Other credit programs do not yet participate in this lock; that cross-program
    limitation remains explicit rather than claimed away.
    """
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".draft-stills.lock")
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0), 0o600)
    acquired = False
    try:
        if os.fstat(descriptor).st_size == 0:
            os.write(descriptor, b"0")
        os.lseek(descriptor, 0, os.SEEK_SET)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                acquired = True
            except OSError as exc:
                raise ValueError("Another draft-stills paid run holds the ledger lock") from exc
        else:
            import fcntl
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except OSError as exc:
                raise ValueError("Another draft-stills paid run holds the ledger lock") from exc
        yield
    finally:
        if acquired:
            if os.name == "nt":
                import msvcrt
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)
