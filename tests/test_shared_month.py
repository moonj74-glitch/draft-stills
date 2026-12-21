"""One month shared by Draft Stills, Shot List Maker and Sync Pitch Kit: made-up ledgers, fake calls, no key."""
import datetime as dt
import json
import os
import subprocess
import sys
import threading
import uuid
from pathlib import Path

import pytest

from draft_stills import cli, ledger
from test_cli import PNG, USAGE, home, last_report, paid_args, shot_file  # noqa: F401

REPO = Path(__file__).resolve().parent.parent
NOW = dt.datetime.now().isoformat(timespec="seconds")
OTHERS = [(REPO.parent / "shotlist-maker", "shotlist_maker"), (REPO.parent / "sync-pitch-kit", "pitchkit")]


@pytest.fixture
def log(tmp_path):
    return tmp_path / "usage.jsonl"


def row(usd=0.25, **more):
    return {"time": dt.datetime.now().isoformat(timespec="seconds"), "program": "draft-stills", "model": "test-image",
            "intent_id": uuid.uuid4().hex, "cost_usd": None, "estimated_cost_usd": usd, "cap_charge_usd": usd, **more}


def other(log, *rows):
    with open(log, "a", encoding="utf-8") as fh:
        fh.writelines(json.dumps({"time": NOW, "program": "shotlist-maker", **r}) + "\n" for r in rows)


def set_aside(log, usd, when=NOW):
    log.with_name("usage.jsonl.reserved.json").write_text(json.dumps({"a": {"time": when, "usd": usd, "program": "x"}}))


# ---- what counts

def test_every_program_is_counted_once_at_cost_or_reserve(log):
    other(log, {"cost_usd": 1.0}, {"cost_usd": 0.1, "cap_charge_usd": 0.25}, {"cost_usd": 9.0, "time": "2020-01-01T00:00:00"},
          {"intent_id": "i", "cost_usd": None, "cap_charge_usd": 0.5}, {"intent_id": "i", "cost_usd": 0.4, "cap_charge_usd": 0.5})
    set_aside(log, 2.0)
    assert ledger.shared_month(log) == pytest.approx(1.0 + 0.25 + 0.5 + 2.0)
    set_aside(log, 2.0, "2020-01-31T00:00:00")
    assert ledger.shared_month(log) == pytest.approx(1.75)


@pytest.mark.parametrize("fill", [lambda log: other(log, {"cost_usd": 149.9}), lambda log: set_aside(log, 149.9)])
def test_the_others_spending_stops_a_call_before_it_is_made(log, fill):
    fill(log)
    before = log.read_bytes() if log.exists() else None
    assert "all programs together" in ledger.reserve_call(log, row(), monthly_cap=20)
    assert (log.read_bytes() if log.exists() else None) == before
    assert ledger.reserve_call(log, row(0.05), monthly_cap=20) is None


def test_its_own_cap_still_holds(log):
    assert ledger.reserve_call(log, row(), monthly_cap=0.2).startswith("monthly cap $0.20")
    assert not log.exists()


def test_the_shared_cap_comes_from_the_others_config(log):
    config = log.with_name("config.toml")
    config.write_text(f"[common]\nmonthly_cap_usd = 1.0\nusage_log = {json.dumps(str(log))}\n")
    other(log, {"cost_usd": 0.9})
    assert "$1.00" in ledger.reserve_call(log, row(), monthly_cap=20)
    for bad in ("[common]\nmonthly_cap_usd = nan\n", '[common]\nmonthly_cap_usd = "x"\n', "[common]\nmonthly_cap_usd = -1\n", "[cut",
                '[common]\nusage_log = "/elsewhere/usage.jsonl"\n'):
        config.write_text(bad)
        assert "no call made" in ledger.reserve_call(log, row(), monthly_cap=20)
        assert config.read_text() == bad


@pytest.mark.parametrize("text", ["{cut", "[]", '{"a": {}}', '{"a": {"usd": NaN, "time": "x"}}', '{"a": {"usd": -1, "time": "x"}}'])
def test_a_reservation_file_that_cannot_be_read_stops_the_call(log, text):
    path = log.with_name("usage.jsonl.reserved.json")
    path.write_text(text)
    assert "can't be read" in ledger.reserve_call(log, row(), monthly_cap=20)
    assert path.read_text() == text and not log.exists()


@pytest.mark.parametrize("bad", [{}, {"cost_usd": None}, {"cost_usd": "x"}, {"cost_usd": -1}])
def test_another_programs_line_without_a_cost_stops_the_call(log, bad):
    other(log, {"cost_usd": 0.1}, bad)
    assert "line 2 of usage.jsonl" in ledger.reserve_call(log, row(), monthly_cap=20)


def test_a_stuck_lock_stops_the_call(log, monkeypatch):
    with ledger.shared_ledger_lock(log):
        ticks = iter(range(0, 10_000, 10))
        monkeypatch.setattr(ledger.time, "monotonic", lambda: next(ticks))
        monkeypatch.setattr(ledger.time, "sleep", lambda s: None)
        assert "nothing was sent" in ledger.reserve_call(log, row(), monthly_cap=20)


# ---- through the program itself

def test_a_call_in_progress_is_already_counted(tmp_path, home, monkeypatch, capsys):
    monkeypatch.setenv(cli.KEY_ENV, "fake")
    seen = []
    monkeypatch.setattr(cli, "call_image_api", lambda *a: seen.append(ledger.shared_month(cli.usage_log())) or (PNG, USAGE))
    assert cli.main(paid_args(shot_file(tmp_path), tmp_path / "out")) == 0
    assert seen == [0.25, 0.5]


def test_a_full_shared_month_makes_no_call(tmp_path, home, monkeypatch, capsys):
    monkeypatch.setenv(cli.KEY_ENV, "fake")
    monkeypatch.setattr(cli, "call_image_api", lambda *a: pytest.fail("a call was made"))
    home.mkdir()
    other(cli.usage_log(), {"cost_usd": 149.9})
    assert cli.main(paid_args(shot_file(tmp_path), tmp_path / "out")) == 1
    report = last_report(capsys)
    assert report["api_calls"] == 0 and "all programs together" in report["failed"][0]["error"]


def test_an_outcome_that_cannot_be_written_blocks_the_next_run(tmp_path, home, monkeypatch, capsys):
    monkeypatch.setenv(cli.KEY_ENV, "fake")
    calls = []

    def api(*a):
        calls.append(1)
        monkeypatch.setattr(cli, "shared_ledger_lock", lambda *a: (_ for _ in ()).throw(ledger.SharedLedgerError("stuck")))
        return PNG, USAGE

    monkeypatch.setattr(cli, "call_image_api", api)
    assert cli.main(paid_args(shot_file(tmp_path), tmp_path / "out")) == 1
    assert "completion append failed: stuck" in last_report(capsys)["failed"][0]["error"] and len(calls) == 1
    with pytest.raises(ValueError, match="reconciliation"):
        cli.main(paid_args(shot_file(tmp_path), tmp_path / "out2"))


def test_a_preview_shows_the_shared_month_and_writes_nothing(tmp_path, home, capsys):
    shot = shot_file(tmp_path)
    preview = ["--shotlist", str(shot), "--output", str(tmp_path / "out"), "--json"]
    cli.main(preview)
    assert last_report(capsys)["shared_month_status"] == "ok" and not home.exists()
    home.mkdir()
    other(cli.usage_log(), {})
    cli.main(preview)
    report = last_report(capsys)
    assert "line 1" in report["shared_month_status"] and report["shared_month_counted_usd"] is None
    assert [p.name for p in home.iterdir()] == ["usage.jsonl"]


# ---- races

def test_many_at_once_cannot_all_have_the_last_of_the_month(log):
    other(log, {"cost_usd": 149.5})
    gate, won = threading.Barrier(8), []

    def one():
        gate.wait()
        if ledger.reserve_call(log, row(0.4), monthly_cap=20) is None:
            won.append(1)

    threads = [threading.Thread(target=one) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(won) == 1


STILLS = """
import sys, time, uuid, datetime as dt
from pathlib import Path
sys.path.insert(0, {root!r})
from draft_stills.ledger import append_ledger_row, reserve_call, shared_ledger_lock
log = Path({log!r}); n = 0
while not Path({go!r}).exists(): time.sleep(0.005)
while True:
    row = dict(time=dt.datetime.now().isoformat(), program="draft-stills", model="gpt-image-1", intent_id=uuid.uuid4().hex,
               cost_usd=None, estimated_cost_usd=0.4, cap_charge_usd=0.4)
    if reserve_call(log, row, monthly_cap=1000): break
    n += 1
    time.sleep(0.003)
    with shared_ledger_lock(log):
        append_ledger_row(log, dict(row, cost_usd=0.4, input_tokens=50000, output_tokens=0, input_price_per_mtok=8.0, output_price_per_mtok=32.0))
    time.sleep(0.003)
print(n)
"""
OTHER = """
import importlib, sys, time
from pathlib import Path
sys.path.insert(0, {root!r})
cc = importlib.import_module({name!r} + ".creditcore")
b = cc.Budget(1000, 20.0, cc.UsageLog(Path({log!r}))); n = 0
while not Path({go!r}).exists(): time.sleep(0.005)
while True:
    try: rid = b.reserve(0.5, "x", {name!r})
    except cc.BudgetExceeded: break
    n += 1
    time.sleep(0.003)
    b.settle(rid, 0.3, {{"program": {name!r}, "cost_usd": 0.3}})
    time.sleep(0.003)
print(n)
"""


@pytest.mark.skipif(not all((root / name / "creditcore.py").is_file() and "def reserve(" in (root / name / "creditcore.py").read_text(encoding="utf-8")
                            for root, name in OTHERS), reason="Shot List Maker and Sync Pitch Kit are not checked out beside this repo")
def test_racing_the_real_shot_list_maker_and_pitch_kit(log, tmp_path):
    go = tmp_path / "go"
    log.with_name("config.toml").write_text("[common]\nmonthly_cap_usd = 20.0\n")
    code = [STILLS.format(root=str(REPO), log=str(log), go=str(go))]
    code += [OTHER.format(root=str(root), name=name, log=str(log), go=str(go)) for root, name in OTHERS]
    running = [subprocess.Popen([sys.executable, "-c", c], stdout=subprocess.PIPE, stderr=subprocess.PIPE) for c in code]
    go.write_text("")
    made = []
    for p in running:
        out, err = p.communicate(timeout=90)
        assert p.returncode == 0, err.decode()
        made.append(int(out))
    spent = ledger.shared_month(log)
    assert spent == pytest.approx(made[0] * 0.4 + (made[1] + made[2]) * 0.3) and 19.0 < spent <= 20.0
    assert all(made), f"one program never got a turn: {made}"
    assert len(log.read_text().splitlines()) == made[0] * 2 + made[1] + made[2]
    assert json.loads(log.with_name("usage.jsonl.reserved.json").read_text()) == {}
