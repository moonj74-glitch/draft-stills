"""Claude (claude-opus-5-6), 2027-01-01. The five faults Perplexity Computer found in 35f3424, rebuilt here from its list,
because its own tests never left its cloud. Made-up songs, a fake provider and made-up spending records only."""
import datetime as dt
import json

import pytest

from draft_stills import cli, ledger
from test_attack_retry_write import home, order  # noqa: F401
from test_cli import PNG, USAGE, last_report, paid_args

NOW = dt.datetime.now().isoformat(timespec="seconds")


def record(tmp_path, *rows):
    log = tmp_path / "usage.jsonl"
    log.write_text("".join(r if isinstance(r, str) else json.dumps({"time": NOW, "program": "draft-stills", **r}) + "\n" for r in rows))
    return log


def call(event, usd, cost=None, **more):
    return {"intent_id": "a", "event": event, "estimated_cost_usd": usd, "cap_charge_usd": usd, "cost_usd": cost, **more}


# ---- 1: two amounts in one line

@pytest.mark.parametrize("program", ["draft-stills", "shotlist-maker"])
@pytest.mark.parametrize("amounts", ['"cost_usd": 10, "cost_usd": 0.01', '"cap_charge_usd": 10, "cap_charge_usd": 0.01'])
def test_an_amount_written_twice_closes_the_month(tmp_path, program, amounts):
    log = record(tmp_path, '{"time": "%s", "program": "%s", %s}\n' % (NOW, program, amounts))
    with pytest.raises(ledger.SharedLedgerError):
        ledger.shared_month(log)
    assert ledger.month_ledger(log)["status"] != "ok"


def test_a_set_aside_amount_written_twice_closes_the_month(tmp_path):
    log = record(tmp_path)
    (tmp_path / "usage.jsonl.reserved.json").write_text('{"a": {"time": "%s", "usd": 10, "usd": 0.01}}' % NOW)
    with pytest.raises(ledger.SharedLedgerError):
        ledger.shared_month(log)


# ---- 3: a small old charge over a larger reserve

@pytest.mark.parametrize("rows, counted", [
    ([call("image_call_intent", 0.9), call("image_call_failed", 0.01)], 0.9),
    ([call("image_call_failed", 0.9, cap_charge_usd=0.01)], 0.9),
    ([call("image_call_intent", 0.9), call("image_generated", 0.01, cost=0.01, time="2020-01-01T00:00:00")], 0.9),
    ([call("image_call_intent", 0.9), call("image_generated", 0.9, cost=0.2)], 0.9),
    ([call("image_call_failed", 0.9), call("image_call_not_made", 0.9, cap_charge_usd=1e-9)], 0.9),
    ([call("image_call_intent", 0.9), call("image_call_not_made", 0.9, cap_charge_usd=1e-9)], 0)])
def test_a_smaller_line_never_frees_what_was_set_aside(tmp_path, rows, counted):
    log = record(tmp_path, *rows)
    assert ledger.shared_month(log) == pytest.approx(counted, abs=1e-6)
    assert ledger.month_ledger(log)["cap_charge_usd"] == pytest.approx(counted, abs=1e-6)


def test_a_cost_known_later_replaces_an_estimate_as_in_the_other_programs(tmp_path):
    log = record(tmp_path, {"intent_id": "a", "cost_usd": None, "cap_charge_usd": 0.4},
                 {"intent_id": "a", "cost_usd": 0.1, "cap_charge_usd": 0.1})
    assert ledger.shared_month(log) == pytest.approx(0.1)


# ---- 2: stopped after the answer, before the picture is there

@pytest.mark.parametrize("stop", [KeyboardInterrupt, MemoryError])
@pytest.mark.parametrize("where", ["before the first byte", "before its name"])
def test_a_paid_picture_is_not_ordered_again_after_a_stop(order, home, tmp_path, monkeypatch, stop, where):  # noqa: F811
    run, calls = order

    def fail(*_a, **_k):
        raise stop

    with monkeypatch.context() as m:
        if where == "before the first byte":
            m.setattr(cli, "picture_problem", fail)
        else:
            real = cli._move_new
            m.setattr(cli, "_move_new", lambda a, b: fail() if b.suffix == ".png" else real(a, b))
        with pytest.raises(stop):
            run()
    left = list((tmp_path / "out").glob("*.png.*.tmp"))
    assert len(left) == 1 and (where != "before its name" or left[0].read_bytes() == PNG)
    cli.usage_log().unlink()  # as after a person has put the spending record right
    run()
    assert len(calls) == 1


def test_a_call_in_progress_leaves_its_mark(order, tmp_path, monkeypatch):  # noqa: F811
    run, _ = order
    seen = []
    monkeypatch.setattr(cli, "call_image_api",
                        lambda *a: seen.extend(p.name for p in (tmp_path / "out").iterdir()) or (PNG, USAGE))
    assert run() == 0
    assert any(n.endswith(".unusable.tmp") for n in seen) and any("started" in n for n in seen)
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["001_1.png", "run-manifest.json"]


# ---- 4 and 5: whose picture is it?

def shots(tmp_path, name, title, *rows):
    path = tmp_path / name
    path.write_text(json.dumps({"song_title": title, "sections": [{"shots": [{"shot": n, "image_prompt": p} for n, p in rows]}]}))
    return paid_args(path, tmp_path / "out")


def test_another_song_does_not_inherit_a_picture_whose_record_was_never_written(order, tmp_path, monkeypatch, capsys):  # noqa: F811
    _, calls = order
    with monkeypatch.context() as m:
        m.setattr(cli, "_write_manifest", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError):
            cli.main(shots(tmp_path, "one.json", "Zub", (1, "forest")))
    assert cli.main(shots(tmp_path, "two.json", "Karn", (1, "forest"))) != 0
    assert "pictures for Zub" in str(last_report(capsys)) and len(calls) == 1
    assert cli.main(shots(tmp_path, "one.json", "Zub", (1, "forest"))) == 0 and len(calls) == 1


def test_scenes_turned_round_do_not_keep_each_others_pictures(order, tmp_path, capsys):  # noqa: F811
    _, calls = order
    assert cli.main(shots(tmp_path, "one.json", "Zub", (1, "forest"), (2, "ocean"))) == 0
    assert cli.main(shots(tmp_path, "one.json", "Zub", (1, "ocean"), (2, "forest"))) != 0
    report = last_report(capsys)
    assert len(report["failed"]) == 2 and not report["skipped_existing"] and len(calls) == 2
    assert cli.main(shots(tmp_path, "one.json", "Zub", (1, "forest"), (2, "ocean"))) == 0 and len(calls) == 2


def test_a_picture_moved_away_is_made_anew(order, tmp_path):  # noqa: F811
    _, calls = order
    assert cli.main(shots(tmp_path, "one.json", "Zub", (1, "forest"))) == 0
    (tmp_path / "out" / "001_1.png").rename(tmp_path / "kept.png")
    for _ in range(2):
        assert cli.main(shots(tmp_path, "one.json", "Zub", (1, "ocean"))) == 0
    assert calls == ["forest", "ocean"]
