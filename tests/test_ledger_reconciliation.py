"""Legacy reconciliation regressions. Signed: Vibe Computer Code; no provider calls."""

import datetime as dt
import json

import pytest

from draft_stills.ledger import append_ledger_row, month_ledger

MONTH = dt.date.today().strftime("%Y-%m")


def write_rows(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def legacy(model="gpt-image-2", basis="ESTIMATE $0.25 (model price DO NOT KNOW; tokens logged)"):
    return {
        "time": f"{MONTH}-01T10:14:08", "program": "draft-stills", "item": "shot 1",
        "model": model, "cost_usd": None if model == "gpt-image-2" else 0.0,
        "cost_basis": basis,
    }


def test_exact_legacy_estimate_is_numeric_but_actual_stays_unknown(tmp_path):
    log = tmp_path / "usage.jsonl"
    write_rows(log, [legacy(), legacy(model="gpt-image-1", basis="provider dashboard; image call made")])
    result = month_ledger(log, MONTH)
    assert result["entries"] == 2
    assert result["estimated_spend_usd"] == 0.25
    assert result["cap_charge_usd"] == 0.25
    assert result["unknown_cap_entries"] == 1  # the old zero is not trusted as free
    assert result["unknown_actual_entries"] == 2
    assert result["actual_spend_usd"] == 0.0  # known subset only, not a $0 claim
    assert result["status"] == "RECONCILIATION_REQUIRED"


def test_ambiguous_legacy_text_is_not_parsed_as_money(tmp_path):
    log = tmp_path / "usage.jsonl"
    write_rows(log, [legacy(basis="ESTIMATE $0.25-ish; unverified text")])
    result = month_ledger(log, MONTH)
    assert result["estimated_spend_usd"] == 0.0
    assert result["cap_charge_usd"] == 0.0
    assert result["unknown_cap_entries"] == 1


def test_second_legacy_row_cannot_reset_first_estimate(tmp_path):
    log = tmp_path / "usage.jsonl"
    write_rows(log, [legacy()])
    assert month_ledger(log, MONTH)["cap_charge_usd"] == 0.25
    with log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(legacy()) + "\n")
    result = month_ledger(log, MONTH)
    assert result["cap_charge_usd"] == 0.5
    assert result["estimated_spend_usd"] == 0.5
    assert month_ledger(log, MONTH) == result


def test_every_new_row_requires_numeric_estimate_and_cap(tmp_path):
    log = tmp_path / "usage.jsonl"
    with pytest.raises(ValueError, match="estimated_cost_usd"):
        append_ledger_row(log, {
            "time": f"{MONTH}-01T10:00:00", "program": "draft-stills",
            "intent_id": "missing-estimate", "cap_charge_usd": 0.25, "cost_usd": None,
        })
    assert not log.exists()


# Signed: Vibe Computer Code.
