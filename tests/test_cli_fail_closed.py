"""Queue 18: preview/report and closing manifest survive an unreadable ledger;
paid runs still fail closed before any provider call. Synthetic only. Signed: Vibe Computer Code."""
import json
from pathlib import Path

import pytest

from draft_stills import cli
from draft_stills.ledger import SharedLedgerError
from test_cli import PNG, USAGE, home, last_report, paid_args, shot_file  # noqa: F401


def _deny_log():
    real = Path.read_text

    def fake(self, *a, **kw):
        if self.name == "usage.jsonl":
            raise PermissionError("synthetic denial")
        return real(self, *a, **kw)

    Path.read_text = fake
    return real


def test_preview_with_unreadable_ledger_reports_unknown_not_crash(tmp_path, home, capsys):
    out = tmp_path / "stills"
    home.mkdir(parents=True, exist_ok=True)
    (home / "usage.jsonl").write_text('{"time": "2026-12-20T10:00:00", "program": "draft-stills", "intent_id": "x", "cost_usd": 0.3}\n')
    real = _deny_log()
    try:
        rc = cli.main(["--shotlist", str(shot_file(tmp_path)), "--output", str(out), "--json"])
    finally:
        Path.read_text = real
    assert rc == 0, "preview must not crash on an unreadable ledger"
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "preview" and report["api_calls"] == 0
    assert report["month_cap_charge_usd"] is None and report["month_spent_usd"] is None
    assert "can't be opened" in report["ledger_status"]
    json.dumps(report, allow_nan=False)


def test_paid_run_with_unreadable_ledger_fails_closed_before_provider(tmp_path, home, capsys, monkeypatch):
    out = tmp_path / "stills"
    home.mkdir(parents=True, exist_ok=True)
    (home / "usage.jsonl").write_text('{"time": "2026-12-20T10:00:00", "program": "draft-stills", "intent_id": "x", "cost_usd": 0.3}\n')
    seen = []
    monkeypatch.setattr(cli, "call_image_api", lambda *a, **kw: seen.append(1) or (PNG, USAGE))
    real = _deny_log()
    try:
        with pytest.raises(ValueError, match="PAID RUN BLOCKED: ledger reconciliation required"):
            cli.main(paid_args(shot_file(tmp_path), out))
    finally:
        Path.read_text = real
    assert seen == [], "no provider call may happen when the ledger is unknown"
    report = json.loads(capsys.readouterr().out)
    assert report["api_calls"] == 0 and report["month_cap_charge_usd"] is None
    assert not out.exists()


def test_closing_manifest_still_written_when_closing_ledger_unreadable(tmp_path, home, capsys, monkeypatch):
    monkeypatch.setenv(cli.KEY_ENV, "synthetic")
    out = tmp_path / "stills"
    home.mkdir(parents=True, exist_ok=True)
    log = home / "usage.jsonl"
    # verified actual (tokens x test prices = 0.0005) so the run gate passes; cap covers it
    log.write_text('{"time": "2026-12-20T10:00:00", "program": "draft-stills", "intent_id": "seed", "model": "test-image", "cost_usd": 0.0005, "cap_charge_usd": 0.3, "estimated_cost_usd": 0.3, "input_tokens": 100, "output_tokens": 200}\n')
    monkeypatch.setattr(cli, "call_image_api", lambda *a, **kw: (PNG, USAGE))
    # let the run proceed, then fail only the closing ledger read
    real_rml = cli.read_month_ledger
    calls = {"n": 0}

    def fake_rml(*a, **kw):
        calls["n"] += 1
        if calls["n"] > 2:  # opening report + post-lock re-read ok; closing read fails
            raise SharedLedgerError("usage.jsonl can't be opened, so the shared month can't be checked")
        return real_rml(*a, **kw)

    monkeypatch.setattr(cli, "read_month_ledger", fake_rml)
    rc = cli.main(paid_args(shot_file(tmp_path), out))
    assert rc == 0
    manifest_path = out / "run-manifest.json"
    assert manifest_path.exists(), "a recoverable receipt must exist even when the closing ledger is unreadable"
    manifest = json.loads(manifest_path.read_text())
    assert manifest["api_calls"] == 2  # fake provider ran; generation itself was not faked away
    assert manifest["ledger_closing_error"] and "can't be opened" in manifest["ledger_closing_error"]
    assert manifest["month_closing_cap_charge_usd"] is None
    assert manifest["ledger_status_after"] == manifest["ledger_closing_error"]
    json.dumps(manifest, allow_nan=False)
    # the log itself was never rewritten by the report path
    assert log.read_text().count("\n") >= 1


def test_normal_preview_and_run_unaffected(tmp_path, home, capsys, monkeypatch):
    monkeypatch.setenv(cli.KEY_ENV, "synthetic")
    out = tmp_path / "stills"
    monkeypatch.setattr(cli, "call_image_api", lambda *a, **kw: (PNG, USAGE))
    rc = cli.main(["--shotlist", str(shot_file(tmp_path)), "--output", str(out), "--json"])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ledger_status"] == "ok" and report["month_cap_charge_usd"] == 0.0
    rc = cli.main(paid_args(shot_file(tmp_path), out))
    assert rc == 0
    manifest = json.loads((out / "run-manifest.json").read_text())
    assert manifest["ledger_closing_error"] is None
    assert manifest["ledger_status_after"] == "ok"
