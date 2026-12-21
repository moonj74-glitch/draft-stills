"""Queue 12 regression: a costed ledger line with a missing/unusable date must refuse
the shared-month check, never be silently excluded (undercount). Made-up logs only.
Signed: Vibe Computer Code."""
import datetime as dt
import json

import pytest

from draft_stills import ledger

MONTH = dt.date.today().strftime("%Y-%m")
NOW = dt.datetime.now().isoformat(timespec="seconds")


def _log(tmp_path, rows):
    log = tmp_path / "usage.jsonl"
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return log


def _row(**kw):
    r = {"time": NOW, "program": "shotlist-maker", "intent_id": "i1", "cost_usd": 1.0}
    r.update(kw)
    return r


def _reserve(tmp_path, usd=0.70, when=NOW):
    (tmp_path / "usage.jsonl.reserved.json").write_text(
        json.dumps({"r1": {"time": when, "usd": usd, "program": "sync-pitch-kit", "state": "running"}}))


def test_costed_row_without_date_refuses(tmp_path):
    log = _log(tmp_path, [_row(), {"program": "draft-stills", "intent_id": "c", "cost_usd": 5.0}])
    with pytest.raises(ledger.SharedLedgerError, match="no cost or date"):
        ledger.shared_month(log, month=MONTH)


def test_costed_row_with_malformed_date_refuses(tmp_path):
    log = _log(tmp_path, [_row(time="not-a-date", intent_id="e", cost_usd=2.0)])
    with pytest.raises(ledger.SharedLedgerError, match="no cost or date"):
        ledger.shared_month(log, month=MONTH)


def test_nominally_older_malformed_date_refuses(tmp_path):
    log = _log(tmp_path, [_row(time="2020-13-40T99:99:99", intent_id="old", cost_usd=9.0)])
    with pytest.raises(ledger.SharedLedgerError, match="no cost or date"):
        ledger.shared_month(log, month=MONTH)


def test_undated_latest_intent_row_refuses_even_if_earlier_row_was_dated(tmp_path):
    log = _log(tmp_path, [_row(intent_id="i"), _row(intent_id="i", time=None, cost_usd=0.4, cap_charge_usd=0.5)])
    with pytest.raises(ledger.SharedLedgerError, match="no cost or date"):
        ledger.shared_month(log, month=MONTH)


def test_valid_history_still_counts_and_prior_month_still_excluded(tmp_path):
    log = _log(tmp_path, [
        _row(cost_usd=1.0),
        _row(time="2020-01-15T10:00:00", intent_id="old", cost_usd=9.0),   # valid but prior month
        _row(time=f"{MONTH}-16T10:00:00", intent_id="z", cost_usd=0.0),     # zero counts as zero
        _row(time=f"{MONTH}-16T11:00:00Z", intent_id="z2", cost_usd=None, estimated_cost_usd=0.25),
        _row(time=f"{MONTH}-16T12:00:00", intent_id="cap", cost_usd=None, cap_charge_usd=0.5),
    ])
    assert ledger.shared_month(log, month=MONTH) == pytest.approx(1.0 + 0.0 + 0.25 + 0.5)


def test_missing_log_is_zero_not_error(tmp_path):
    assert ledger.shared_month(tmp_path / "no-such.jsonl", month=MONTH) == 0.0


def test_reserve_with_bad_date_refuses(tmp_path):
    log = _log(tmp_path, [_row()])
    _reserve(tmp_path, 0.70, when="garbage")
    with pytest.raises(ledger.SharedLedgerError, match="reserved"):
        ledger.shared_month(log, month=MONTH)


def test_reserve_with_missing_date_refuses(tmp_path):
    log = _log(tmp_path, [_row()])
    (tmp_path / "usage.jsonl.reserved.json").write_text(
        json.dumps({"r1": {"usd": 0.70, "program": "x"}}))
    with pytest.raises(ledger.SharedLedgerError, match="reserved"):
        ledger.shared_month(log, month=MONTH)


def test_valid_reserve_still_counts(tmp_path):
    log = _log(tmp_path, [_row(cost_usd=1.0)])
    _reserve(tmp_path, 0.70)
    assert ledger.shared_month(log, month=MONTH) == pytest.approx(1.70)
    _reserve(tmp_path, 0.70, when="2020-01-31T00:00:00")
    assert ledger.shared_month(log, month=MONTH) == pytest.approx(1.0)
