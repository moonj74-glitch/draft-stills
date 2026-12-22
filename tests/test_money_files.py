"""Damaged usage logs and set-aside files: refused cleanly, never a crash, never a made-up amount, and a paid picture keeps its
receipt. Made-up files and a fake provider only. The same cases for all four programs together are in Shot List Maker's
tests/test_money_files.py."""
import datetime as dt
import json

import pytest

from draft_stills import cli, ledger
from test_cli import PNG, USAGE, home, last_report, paid_args, shot_file  # noqa: F401

NOW = dt.datetime.now().isoformat(timespec="seconds")
DEEP = "[" * 100_000


def line(**more):
    return (json.dumps({"time": NOW, "program": "shotlist-maker", "cost_usd": 0.1, **more}, ensure_ascii=False) + "\n").encode()


BAD_LINES = {"cut short": b'{"time":"20\n', "huge whole number": line(cost_usd=10 ** 400), "huge reserve": line(cap_charge_usd=10 ** 400), "deeply nested": DEEP.encode() + b"\n",
             "two that overflow": line(cost_usd=1e308) * 2, "undated": b'{"cost_usd": 1}\n', "year 1": line(time="0001-01-01T00:00:00")}
BAD_HELD = {"cut short": b'{"a":', "huge whole number": json.dumps({"a": {"time": NOW, "usd": 10 ** 400}}).encode(), "deeply nested": DEEP.encode(),
            "a broken letter": b'{"a": {"time": "' + NOW.encode() + b'", "usd": 1, "item": "caf\xe9"}}', "two of 10^308": json.dumps({k: {"time": NOW, "usd": 10 ** 308} for k in "ab"}).encode()}
SEPARATORS = {"U+2028": "\u2028", "U+2029": "\u2029", "U+0085": "\u0085", "vertical tab": "\x0b"}


def call(usd=0.25):
    return {"time": NOW, "program": "draft-stills", "model": "test-image", "intent_id": "i", "cost_usd": None, "estimated_cost_usd": usd, "cap_charge_usd": usd}


@pytest.mark.parametrize("which,name", [("log", n) for n in BAD_LINES] + [("held", n) for n in BAD_HELD])
def test_damage_is_refused_and_left_as_it_is(tmp_path, which, name):
    log = tmp_path / "usage.jsonl"
    path, data = (log, line() + BAD_LINES[name]) if which == "log" else (tmp_path / "usage.jsonl.reserved.json", BAD_HELD[name])
    path.write_bytes(data)
    with pytest.raises(ledger.SharedLedgerError):
        ledger.shared_month(log)
    assert "no call made" in ledger.reserve_call(log, call(), monthly_cap=20)
    assert path.read_bytes() == data and [p.name for p in tmp_path.iterdir() if p.suffix != ".lock"] == [path.name]


@pytest.mark.parametrize("name", SEPARATORS)
def test_a_pasted_separator_in_a_title_is_part_of_the_title(tmp_path, name):
    log = tmp_path / "usage.jsonl"
    log.write_bytes(line(item=f"Verse{SEPARATORS[name]}Two") + line())
    assert ledger.shared_month(log) == pytest.approx(0.2) and ledger.month_ledger(log)["status"] == "ok"
    assert ledger.reserve_call(log, {**call(), "item": f"shot{SEPARATORS[name]}1"}, monthly_cap=20) is None
    assert ledger.shared_month(log) == pytest.approx(0.45) and ledger.month_ledger(log)["cap_charge_usd"] == 0.25
    log.write_bytes(log.read_bytes() + b'{"cut')
    with pytest.raises(ledger.SharedLedgerError, match="^line 4 of"):
        ledger.shared_month(log)


def test_the_same_id_in_two_programs_is_two_calls(tmp_path):
    log = tmp_path / "usage.jsonl"
    log.write_bytes(line(intent_id="i", cost_usd=0.4) + line(intent_id="i", program="draft-stills", cost_usd=None, cap_charge_usd=1.0) + line(intent_id="i", program="draft-stills", cost_usd=0.2))
    assert ledger.shared_month(log) == pytest.approx(0.6)


@pytest.mark.parametrize("which,name", [("log", n) for n in BAD_LINES] + [("held", n) for n in BAD_HELD])
def test_a_paid_picture_and_its_receipt_survive_files_that_go_bad(tmp_path, home, monkeypatch, capsys, which, name):  # noqa: F811
    monkeypatch.setenv(cli.KEY_ENV, "fake")
    calls = []

    def api(*a):
        calls.append(1)
        if which == "log":
            with open(cli.usage_log(), "ab") as fh:
                fh.write(BAD_LINES[name])
        else:
            (home / "usage.jsonl.reserved.json").write_bytes(BAD_HELD[name])
        return PNG, USAGE

    monkeypatch.setattr(cli, "call_image_api", api)
    out = tmp_path / "out"
    assert cli.main(paid_args(shot_file(tmp_path), out)) == 1
    report, receipt = last_report(capsys), json.loads((out / "run-manifest.json").read_text(), parse_constant=pytest.fail)
    assert len(calls) == 1 == report["api_calls"] and len(receipt["saved"]) == 1 and (out / receipt["generated_files"][0]).read_bytes() == PNG
    assert receipt["cap_charge_usd"] == 0.25 and receipt["failed"][0]["error"].endswith("no call made")
    assert receipt["shared_month_closing_counted_usd"] is None and receipt["shared_month_closing_status"] != "ok"
    assert b'"event":"image_generated"' in cli.usage_log().read_bytes(), "its cost is on record"


def test_a_good_run_says_what_all_programs_have_spent(tmp_path, home, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv(cli.KEY_ENV, "fake")
    monkeypatch.setattr(cli, "call_image_api", lambda *a: (PNG, USAGE))
    home.mkdir()
    cli.usage_log().write_bytes(line(cost_usd=1.0))
    assert cli.main(paid_args(shot_file(tmp_path), tmp_path / "out")) == 0
    receipt = json.loads((tmp_path / "out" / "run-manifest.json").read_text())
    assert receipt["shared_month_closing_counted_usd"] == pytest.approx(1.5) and receipt["month_closing_cap_charge_usd"] == 0.5
    assert receipt["shared_month_closing_status"] == "ok"


@pytest.mark.parametrize("which,name", [("log", n) for n in BAD_LINES] + [("held", n) for n in BAD_HELD])
def test_a_preview_says_the_shared_month_is_not_known(tmp_path, home, capsys, which, name):  # noqa: F811
    home.mkdir()
    (cli.usage_log() if which == "log" else home / "usage.jsonl.reserved.json").write_bytes((BAD_LINES if which == "log" else BAD_HELD)[name])
    cli.main(["--shotlist", str(shot_file(tmp_path)), "--output", str(tmp_path / "out"), "--json"])
    report = last_report(capsys)
    assert report["shared_month_counted_usd"] is None and report["shared_month_status"] != "ok"


def test_a_preview_while_another_program_finishes_never_misses_its_call(tmp_path, monkeypatch):
    log, held = tmp_path / "usage.jsonl", tmp_path / "usage.jsonl.reserved.json"
    held.write_text(json.dumps({"a": {"time": NOW, "usd": 1.0}}))
    real, seen = ledger._read_text_fail_closed, []

    def between(path, *a, **k):
        if seen == [1]:
            log.write_bytes(line(cost_usd=0.9))
            held.write_text("{}")
        seen.append(1)
        return real(path, *a, **k)

    monkeypatch.setattr(ledger, "_read_text_fail_closed", between)
    assert ledger.shared_month(log) == pytest.approx(1.9)
    assert ledger.shared_month(log) == pytest.approx(0.9)


def test_the_first_draft_stills_zero_is_not_a_free_call_in_the_shared_month(tmp_path):
    log = tmp_path / "usage.jsonl"
    log.write_bytes(line(program="draft-stills", cost_usd=0.0, cost_basis="provider dashboard"))
    with pytest.raises(ledger.SharedLedgerError):
        ledger.shared_month(log)
    log.write_bytes(line(program="sync-pitch-kit", cost_usd=0.0))  # another program's $0.00 is a free call
    assert ledger.shared_month(log) == 0
