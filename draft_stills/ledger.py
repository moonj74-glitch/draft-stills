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
import time
from contextlib import contextmanager
from pathlib import Path

from .core import MIN_TRACKABLE_USD


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        result = float(value)
    except OverflowError:  # a whole number with hundreds of digits
        return None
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
    return parsed if parsed.year >= 2000 else None  # older than any paid call: the date is wrong


def _month_of(value: object) -> str | None:
    """The month a ledger line belongs to, or None when nobody can tell.

    A missing, malformed or ambiguous date (including a nominally older line whose
    month cannot be determined) must never be silently dropped from a money check:
    the same rule Shot List Maker's creditcore applies with _check_time. The string's
    own month prefix must agree with the parsed date, so odd spellings can't slip
    through a startswith test.
    """
    if not isinstance(value, str):
        return None
    parsed = _time(value)
    if parsed is None:
        return None
    month = parsed.strftime("%Y-%m")
    return month if value[:7] == month else None


def _parse(text: str) -> object:
    """JSON, or ValueError. Text nested thousands deep makes the parser give up with a different error."""
    def once(pairs: list) -> dict:  # two amounts under one name: nobody can tell which is right, and json keeps the last
        if len({name for name, _ in pairs}) < len(pairs):
            raise ValueError("a name is written twice")
        return dict(pairs)

    try:
        return json.loads(text, object_pairs_hook=once)
    except RecursionError:
        raise ValueError("nested too deeply to read") from None


def _read_text_fail_closed(path: Path, errors: str = "replace") -> str:
    """Direct read; Path.exists() is not trusted (it can report False when access is
    denied, which would look like a missing - and therefore empty - log).

    Only a genuine FileNotFoundError means "missing"; any other OSError retries briefly
    (Windows refuses to swap a file in the instant another program reads it), then
    fails closed as SharedLedgerError. Never writes or repairs anything.
    """
    deadline = time.monotonic() + 2.0
    while True:
        try:
            return path.read_text(encoding="utf-8", errors=errors)
        except FileNotFoundError:
            raise
        except OSError:
            if time.monotonic() >= deadline:
                raise SharedLedgerError(f"{path.name} can't be opened, so the shared month can't be checked") from None
            time.sleep(0.05)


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


def _highest(rows: list[dict]) -> tuple[float, bool]:
    """(the most that any line of one call says it may have cost, whether the call counts at all), for Draft Stills' own lines.

    The later line stands when it knows what the call cost. A line that does not know it never lowers what was set aside,
    and neither does one that is hours older than the line before it. Only the line that says no picture was made takes
    the amount back, and only when no other line says that the call ended differently.
    """
    top, before = 0.0, None
    for row in rows:
        if row.get("event") == "image_call_not_made":
            continue
        given = [_number(row.get("cost_usd")), _number(row.get("cap_charge_usd"))]
        if row.get("cap_charge_usd") is not None:  # today's lines have both, and a charge is never below its reserve
            given.append(_number(row.get("estimated_cost_usd")))
        amount = max([x for x in given if x is not None], default=0.0)
        when = _time(row.get("time"))
        when = when.replace(tzinfo=None) if when else None
        stale = bool(before and when and before - when > dt.timedelta(hours=2))  # more than a clock change
        top = amount if _positive(row.get("cost_usd")) is not None and not stale else max(top, amount)
        before = when if before is None or when and not stale else before
    ended = {row.get("event") for row in rows} - {"image_call_intent"}
    return top, rows[-1].get("event") != "image_call_not_made" or len(ended) > 1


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
    try:
        log_text = _read_text_fail_closed(path)
    except FileNotFoundError:
        result["status"] = "ok"
        return result
    parsed_rows: list[tuple[int, dict, dt.datetime]] = []
    # A record ends at a real line end only. splitlines() would also cut a title at a pasted U+2028 or U+0085.
    for index, raw in enumerate(log_text.split("\n")):
        if not raw.strip():
            continue
        try:
            row = _parse(raw)
            if not isinstance(row, dict):
                raise ValueError("not an object")
        except ValueError:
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
    latest: dict[tuple[str, object], tuple[dict, str]] = {}
    lines: dict[tuple[str, object], list[dict]] = {}
    for index, row, parsed in parsed_rows:
        intent = row.get("intent_id")
        key = ("intent", intent) if isinstance(intent, str) and intent.strip() else ("row", index)
        when = parsed.strftime("%Y-%m")
        if key in latest:  # a line with an older date does not move a call back into an earlier month
            when = max(when, latest[key][1])
        latest[key] = (row, when)
        lines.setdefault(key, []).append(row)
    most = {key: _highest(rows) for key, rows in lines.items()}
    # A call that made no picture cost nothing.
    calls = [(most[key][0], row, when) for key, (row, when) in latest.items() if most[key][1]]
    current = [(top, row) for top, row, when in calls if when == month]
    today = dt.date.today().strftime("%Y-%m")  # later than today: written while the clock was wrong, and still open
    prior = [(top, row) for top, row, when in calls if when < month or when > max(month, today)]
    result["entries"] = len(current)

    # A completion row supersedes its intent; a leftover intent remains visible.
    for top, row in current:
        result["accounted_entries"] += 1
        if "cap_charge_usd" not in row:
            result["legacy_entries"] += 1
        actual = _number(row.get("cost_usd"))
        estimate = _estimate(row)
        cap = _positive(row.get("cap_charge_usd"))
        actual_known = _verified_actual(row, actual)
        # Never below what it is known to have cost. A line without a charge counts at cost or reserve, whichever is higher.
        known = [cap] if cap is not None else [_positive(estimate)]
        cap = max((x for x in [*known, _positive(top), float(actual) if actual_known else None] if x is not None), default=None)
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

    for top, row in prior:
        actual = _number(row.get("cost_usd"))
        estimate = _estimate(row)
        cap = _positive(row.get("cap_charge_usd"))
        actual_known = _verified_actual(row, actual)
        # Never below what it is known to have cost. A line without a charge counts at cost or reserve, whichever is higher.
        known = [cap] if cap is not None else [_positive(estimate)]
        cap = max((x for x in [*known, _positive(top), float(actual) if actual_known else None] if x is not None), default=None)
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
        if not math.isfinite(result[key]):
            # a nonfinite total would be invalid JSON (inf) and meaningless; refuse instead
            raise SharedLedgerError(f"{path.name} holds more than can be represented as a total, "
                                    "so the month can't be checked")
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
    with open(path, "ab+") as handle:  # after a line that was cut short, start a fresh one
        if handle.seek(0, os.SEEK_END):
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                payload = b"\n" + payload
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
    try:
        written = os.write(descriptor, payload)
        if written != len(payload):
            raise OSError(f"short ledger write: {written} of {len(payload)} bytes")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


# ---- The month shared with Shot List Maker and Sync Pitch Kit ---------------------------------
# They write to the same usage.jsonl. Before a call each of them takes "usage.jsonl.lock", reads the month
# fresh, and sets the call's highest cost aside in "usage.jsonl.reserved.json". Draft Stills takes the same
# lock and counts what they set aside. Its own money is set aside by its intent row, which they count at
# cap_charge_usd, so it is not written to their file as well (that would count it twice).

SHARED_CAP_DEFAULT = 150.0  # the same default the other two programs use


class SharedLedgerError(ValueError):
    """The shared month can't be checked, so nothing may be spent."""


@contextmanager
def shared_ledger_lock(log_path: str | os.PathLike[str], wait: float = 30.0):
    """The short lock every program sharing this log takes to check and write. The system drops it on a crash."""
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "a+b") as handle:
        end = time.monotonic() + wait
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > end:
                    raise SharedLedgerError("another program has held the shared usage log for too long; nothing was sent") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def _reserved_by_others(log_path: Path, month: str) -> float:
    path = log_path.with_name(log_path.name + ".reserved.json")
    try:
        raw = _read_text_fail_closed(path, errors="strict")
    except FileNotFoundError:
        return 0.0  # genuinely missing: nothing is set aside
    except UnicodeDecodeError:  # no program writes this, so something else changed the file: don't trust its amounts
        raise SharedLedgerError(f"{path.name} can't be read, so the shared month can't be checked") from None
    try:
        total = 0.0
        for row in _parse(raw).values():
            usd = _number(row["usd"])
            when = _month_of(row.get("time"))
            if usd is None or when is None:
                raise ValueError("usd or time")
            if when == month:
                total += usd
        if not math.isfinite(total):
            raise SharedLedgerError(f"{path.name} holds more than can be represented as a total, "
                                    "so the shared month can't be checked")
        return total
    except (ValueError, TypeError, KeyError, AttributeError):
        raise SharedLedgerError(f"{path.name} can't be read, so the shared month can't be checked") from None


def shared_month(log_path: str | os.PathLike[str], month: str | None = None) -> float:
    """Everything that counts against the shared monthly cap: each program's logged calls at cost or reserve,
    whichever is higher, plus what the others have set aside. A line nobody can price stops the check."""
    month = month or dt.date.today().strftime("%Y-%m")
    path = Path(log_path)
    # Before the log: a program finishing a call writes the log first and clears its amount second, so a preview that
    # takes no lock can for a moment count that call twice, never miss it. The check before a call holds the lock.
    held = _reserved_by_others(path, month)
    charges: dict[object, tuple[str, float]] = {}
    own: dict[object, list[dict]] = {}
    try:
        log_text = _read_text_fail_closed(path)
    except FileNotFoundError:
        log_text = None  # genuinely missing log: no logged runs this month
    if log_text is not None:
        for index, raw in enumerate(log_text.split("\n")):
            if not raw.strip():
                continue
            try:
                row = _parse(raw)
                keys = ("cost_usd", "cap_charge_usd")
                cost = row.get("cost_usd")
                if row.get("program") == "draft-stills" and type(cost) in (int, float) and cost == 0:
                    keys = ("cap_charge_usd",)  # the first Draft Stills' $0.00 meant no price, not a free call
                given = [row[key] for key in keys if row.get(key) is not None]
                if row.get("estimated_cost_usd") is not None and (
                        not given or row.get("program") == "draft-stills" and row.get("cap_charge_usd") is None):
                    given.append(row["estimated_cost_usd"])
                amounts = [_number(value) for value in given]
                if not amounts or None in amounts:
                    raise ValueError("no usable cost")
                when = _month_of(row.get("time"))
                if when is None:
                    raise ValueError("no usable date")
            except (ValueError, TypeError, AttributeError):
                raise SharedLedgerError(f"line {index + 1} of {path.name} has no cost or date that can be read, "
                                        "so the shared month can't be checked") from None
            intent = row.get("intent_id")
            # Only the program that made a call writes about it: the same id under another program is another call.
            key = (str(row.get("program") or "?"), intent) if isinstance(intent, str) and intent.strip() else index
            usd = max(amounts)
            if row.get("program") == "draft-stills":
                own.setdefault(key, []).append(row)
                top, counts = _highest(own[key])
                usd = max(usd, top) if counts else usd
                when = max(when, charges[key][0]) if key in charges else when
            charges[key] = (when, usd)
    total = sum(usd for when, usd in charges.values() if when == month) + held
    if not math.isfinite(total):
        raise SharedLedgerError(f"{path.name} holds more than can be represented as a total, "
                                "so the shared month can't be checked")
    return total


def shared_cap(log_path: str | os.PathLike[str]) -> float:
    """The shared monthly cap from [common] in the config.toml beside the log (read only), or its default."""
    path = Path(log_path)
    config = path.with_name("config.toml")
    if not config.exists():
        return SHARED_CAP_DEFAULT
    try:
        import tomllib
        common = tomllib.loads(config.read_text(encoding="utf-8")).get("common", {})
        cap, log = common.get("monthly_cap_usd", SHARED_CAP_DEFAULT), common.get("usage_log")
    except ImportError:
        raise SharedLedgerError("reading the shared cap from config.toml needs Python 3.11 or newer") from None
    except (ValueError, AttributeError, OSError) as exc:
        raise SharedLedgerError(f"config.toml can't be read, so the shared cap isn't known: {exc}") from None
    if _number(cap) is None:
        raise SharedLedgerError(f"monthly_cap_usd in config.toml is not an amount: {cap!r}")
    if log and Path(os.path.normcase(os.path.abspath(log))) != Path(os.path.normcase(os.path.abspath(path))):
        raise SharedLedgerError("config.toml sends the other programs' spending to a different usage log, so the month isn't shared")
    return float(cap)


def reserve_call(log_path: str | os.PathLike[str], row: dict, *, monthly_cap: float, append=None) -> str | None:
    """Check both caps and write the call's intent row in one step. Returns why not, or None when it is written.
    Raises only when the row itself can't be written, and then nothing may be sent either."""
    reserve = row["cap_charge_usd"]
    try:
        with shared_ledger_lock(log_path):
            current = month_ledger(log_path)
            if current["status"] != "ok":
                return "ledger reconciliation required; no call made"
            spent = current["cap_charge_usd"]
            # rounded: three times 0.10 is a hair over 0.30 in binary
            if not round(spent + reserve, 12) <= monthly_cap:
                return (f"monthly cap ${monthly_cap:.2f} would be exceeded "
                        f"(${spent:.6f} charged + ${reserve:.6f} reserve); no call made")
            cap, month = shared_cap(log_path), shared_month(log_path)
            if not round(month + reserve, 12) <= cap:
                return (f"shared monthly cap ${cap:.2f} would be exceeded by all programs together "
                        f"(${month:.6f} counted + ${reserve:.6f} reserve); no call made")
            (append or append_ledger_row)(log_path, row)
            return None
    except SharedLedgerError as exc:
        return f"{exc}; no call made"


@contextmanager
def paid_ledger_lock(log_path: str | os.PathLike[str]):
    """Keep a second draft-stills paid run from starting; held for the whole run.

    The other credit programs share the short shared_ledger_lock instead.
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
