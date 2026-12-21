"""Queue 16: read failures fail closed (never $0 / inf), missing means missing.
Made-up logs only; no real ledger, no provider calls. Signed: Vibe Computer Code."""
import datetime as dt
import json
import math
from pathlib import Path

import pytest

from draft_stills import ledger

MONTH = dt.date.today().strftime("%Y-%m")
NOW = dt.datetime.now().isoformat(timespec="seconds")


def _log(tmp_path, rows):
    log = tmp_path / "usage.jsonl"
    log.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return log


def _row(**kw):
    r = {"time": NOW, "program": "shotlist-maker", "intent_id": "i1", "cost_usd": 0.30}
    r.update(kw)
    return r


def _deny(path_name):
    """Patch Path.read_text so reads of the named file raise PermissionError (mocked; no real denial)."""
    real = Path.read_text

    def fake(self, *a, **kw):
        if self.name == path_name:
            raise PermissionError("synthetic denial")
        return real(self, *a, **kw)

    Path.read_text = fake
    return real


def test_shared_month_read_denial_fails_closed_not_zero(tmp_path):
    log = _log(tmp_path, [_row()])
    real = _deny("usage.jsonl")
    try:
        with pytest.raises(ledger.SharedLedgerError, match="can't be opened"):
            ledger.shared_month(log, month=MONTH)
        with pytest.raises(ledger.SharedLedgerError, match="can't be opened"):
            ledger.month_ledger(log, month=MONTH)
    finally:
        Path.read_text = real


def test_reserved_read_denial_fails_closed_never_rewritten(tmp_path):
    log = _log(tmp_path, [_row()])
    rpath = tmp_path / "usage.jsonl.reserved.json"
    rpath.write_text(json.dumps({"r": {"time": NOW, "usd": 0.70, "program": "x"}}), encoding="utf-8")
    before = rpath.read_bytes()
    real = _deny("usage.jsonl.reserved.json")
    try:
        with pytest.raises(ledger.SharedLedgerError, match="can't be opened"):
            ledger.shared_month(log, month=MONTH)
    finally:
        Path.read_text = real
    assert rpath.read_bytes() == before


def test_genuinely_missing_log_is_still_zero(tmp_path):
    assert ledger.shared_month(tmp_path / "no-such.jsonl", month=MONTH) == 0.0
    r = ledger.month_ledger(tmp_path / "no-such.jsonl", month=MONTH)
    assert r["status"] == "ok" and r["cap_charge_usd"] == 0.0


def test_huge_log_plus_huge_reserve_refuses_instead_of_inf(tmp_path):
    # month_ledger only reads draft-stills rows; two of them overflow the total
    log = _log(tmp_path, [_row(program="draft-stills", intent_id="h1", cost_usd=1e308, cap_charge_usd=1e308),
                          _row(program="draft-stills", intent_id="h2", cost_usd=1e308, cap_charge_usd=1e308)])
    (tmp_path / "usage.jsonl.reserved.json").write_text(
        json.dumps({"r": {"time": NOW, "usd": 1e308, "program": "x"}}), encoding="utf-8")
    with pytest.raises(ledger.SharedLedgerError, match="represent"):
        ledger.shared_month(log, month=MONTH)
    with pytest.raises(ledger.SharedLedgerError, match="represent"):
        ledger.month_ledger(log, month=MONTH)
    # a report built from finite parts stays strict-JSON safe
    (tmp_path / "sub").mkdir()
    small = _log(tmp_path / "sub", [_row(program="draft-stills", cap_charge_usd=0.30)])
    (tmp_path / "sub" / "usage.jsonl.reserved.json").write_text("{}", encoding="utf-8")
    r = ledger.month_ledger(small, month=MONTH)
    json.dumps(r, allow_nan=False)
    assert r["cap_charge_usd"] == 0.30


def test_known_zero_and_normal_amounts_unaffected(tmp_path):
    log = _log(tmp_path, [_row(program="draft-stills", cost_usd=0.0, cap_charge_usd=0.30),
                          _row(program="draft-stills", intent_id="i2", cost_usd=0.25, cap_charge_usd=0.40)])
    assert ledger.shared_month(log, month=MONTH) == 0.70  # zero cost counts as zero, caps count
    r = ledger.month_ledger(log, month=MONTH)
    # actuals are unknown without tokens (pre-existing rule); the cap total is exact and finite
    assert r["cap_charge_usd"] == 0.70 and r["unknown_cap_entries"] == 0
    assert math.isfinite(r["cap_charge_usd"])
