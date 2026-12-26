"""Synthetic CLI/ledger tests; every provider call is fake. Signed: Vibe Computer Code."""
import base64
import datetime as dt
import json
import os
from pathlib import Path

import pytest

from draft_stills import cli, core
from draft_stills.ledger import month_ledger

SHOTLIST = {
    "shot_list": {
        "song_title": "Test Song",
        "sections": [
            {"section": "Verse 1", "shots": [
                {"shot": 1, "kind": "still", "image_prompt": "Painted porch, 16:9"},
                {"shot": 2, "kind": "lip_sync", "image_prompt": "", "lyric_line": "a line"},
                {"shot": 3, "kind": "hero_motion", "image_prompt": "Door opens", "motion_prompt": "push-in",
                 "end_frame_prompt": "Door fully open"},
            ]},
        ]
    }
}
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPj/HwADAgH/p9pTBQAAAABJRU5ErkJggg==")
USAGE = {"input_tokens": 100, "output_tokens": 200, "total_tokens": 300}  # $0.0005 at test prices


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    monkeypatch.setenv("CLAUDE_CREDIT_TOOLS_HOME", str(h))
    monkeypatch.setitem(core.PRICE_PER_MTOK, "test-image", (1.0, 2.0))
    return h


def shot_file(tmp_path):
    shot = tmp_path / "Song - Shot List.json"
    shot.write_text(json.dumps(SHOTLIST), encoding="utf-8")
    return shot


def paid_args(shot, out, *extra):
    return ["--shotlist", str(shot), "--output", str(out), "--run", "--json",
            "--model", "test-image", "--estimate-per-image-usd", "0.25", *extra]


def last_report(capsys):
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_preview_json_is_machine_readable(tmp_path, home, capsys):
    out = tmp_path / "stills"
    rc = cli.main(["--shotlist", str(shot_file(tmp_path)), "--output", str(out), "--json"])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "preview" and report["api_calls"] == 0 and report["planned_api_calls"] == 0
    assert report["shots"] == 2 and [p["shot"] for p in report["plan"]] == [1, 3]
    assert report["plan"][1]["prompt"].startswith("Start frame for a motion shot.")
    assert "Door fully open" not in report["plan"][1]["prompt"]
    assert report["plan"][1]["end_frame_prompt"] == "Door fully open"
    assert report["plan"][1]["motion_prompt"] == "push-in"
    assert report["plan"][1]["end_frame_status"] == "NOT_GENERATED__ANIMATION_HANDOFF_REQUIRED"
    assert len(report["animation_handoff"]) == 3
    assert report["animation_handoff"][1]["shot"] == 2  # lip-sync/skipped shots remain owned
    assert report["animation_handoff"][2]["end_frame_prompt"] == "Door fully open"
    assert report["estimated_cost_per_image_usd"] is None
    assert report["ledger_status"] == "ok"
    assert not out.exists()


def test_preview_human_lists_plan_lines(tmp_path, home, capsys):
    rc = cli.main(["--shotlist", str(shot_file(tmp_path)), "--output", str(tmp_path / "stills")])
    assert rc == 0
    text = capsys.readouterr().out
    assert '"api_calls": 0' in text and "shot 1 (still)" in text


def test_only_filters_shots(tmp_path, home, capsys):
    rc = cli.main(["--shotlist", str(shot_file(tmp_path)), "--output", str(tmp_path / "s"), "--only", "3", "--json"])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert [p["shot"] for p in report["plan"]] == [3]


def test_preview_explicit_reserve_is_numeric_but_not_a_quote(tmp_path, home, capsys):
    rc = cli.main(["--shotlist", str(shot_file(tmp_path)), "--output", str(tmp_path / "s"),
                   "--estimate-per-image-usd", "0.25", "--json"])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["estimated_cost_per_image_usd"] == 0.25
    assert report["planned_estimated_spend_usd"] == 0.5
    assert "NOT_PROVIDER_QUOTE" in report["estimate_basis"]
    assert "UPPER_BOUND_NOT_PROVEN" in report["estimate_basis"]


def test_unknown_model_price_blocks_before_folder_or_call(tmp_path, home, monkeypatch):
    calls = []
    monkeypatch.setenv("BACKGROUND_OPENAI_API_KEY", "fake")
    monkeypatch.setattr(cli, "call_image_api", lambda *args: calls.append(args))
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="PAID RUN BLOCKED"):
        cli.main(["--shotlist", str(shot_file(tmp_path)), "--output", str(out), "--run",
                  "--model", "gpt-image-2", "--estimate-per-image-usd", "0.25"])
    assert calls == [] and not out.exists()


def test_unknown_legacy_ledger_blocks_even_with_test_price_and_reserve(tmp_path, home, monkeypatch):
    home.mkdir(parents=True)
    month = dt.date.today().strftime("%Y-%m")
    (home / "usage.jsonl").write_text(json.dumps({
        "time": f"{month}-01T10:00:00", "program": "draft-stills", "model": "gpt-image-2", "cost_usd": None,
    }) + "\n", encoding="utf-8")
    calls = []
    monkeypatch.setenv("BACKGROUND_OPENAI_API_KEY", "fake")
    monkeypatch.setattr(cli, "call_image_api", lambda *args: calls.append(args))
    with pytest.raises(ValueError, match="reconciliation"):
        cli.main(paid_args(shot_file(tmp_path), tmp_path / "out"))
    assert calls == []


def test_legacy_zero_without_usage_is_not_accepted_as_free(tmp_path):
    log = tmp_path / "usage.jsonl"
    month = dt.date.today().strftime("%Y-%m")
    log.write_text(json.dumps({"time": f"{month}-01", "program": "draft-stills", "cost_usd": 0.0,
                               "cost_status": "actual__price_known"}) + "\n")
    ledger = month_ledger(log)
    assert ledger["actual_spend_usd"] == 0.0
    assert ledger["unknown_actual_entries"] == 1 and ledger["unknown_cap_entries"] == 1
    assert ledger["status"] == "RECONCILIATION_REQUIRED"
    assert ledger["actual_spend_status"] == "VERIFIED_SUBSET__ACTUAL_TOTAL_DO_NOT_KNOW"


def test_run_resumes_and_failed_call_logs_unknown_then_stops(tmp_path, home, capsys, monkeypatch):
    shot = shot_file(tmp_path)
    out = tmp_path / "stills"
    out.mkdir()
    (out / "001_1.png").write_bytes(b"already here")
    calls = []

    def fake_api(prompt, key, size, refs=None, model=None, quality=None):
        calls.append(prompt)
        raise RuntimeError("provider hiccup")

    monkeypatch.setenv("BACKGROUND_OPENAI_API_KEY", "fake-key")
    monkeypatch.setattr(cli, "call_image_api", fake_api)
    rc = cli.main(paid_args(shot, out))
    report = last_report(capsys)
    assert rc == 1 and len(calls) == 1
    assert report["skipped_existing"] == [1] and report["failed"][0]["shot"] == 3
    assert report["api_calls"] == 1 and report["unpriced_api_calls"] == 1
    assert report["actual_spend_usd"] is None and report["verified_actual_spend_usd"] == 0.0
    assert report["estimated_spend_usd"] == 0.25
    assert report["cap_charge_usd"] == 0.25 and report["ledger_status_after"] == "RECONCILIATION_REQUIRED"
    assert (out / "001_1.png").read_bytes() == b"already here"
    ledger = month_ledger(home / "usage.jsonl")
    assert ledger["cap_charge_usd"] == 0.25 and ledger["unknown_actual_entries"] == 1


def test_reference_folder_uses_shared_approved_path_boundary(tmp_path, home, monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "find_reference_images", lambda *args: calls.append(args))
    with pytest.raises(ValueError):
        cli.main(["--shotlist", str(shot_file(tmp_path)), "--output", str(tmp_path / "out"),
                  "--reference", r"\\server\share\private", "--json"])
    assert calls == [] and not (tmp_path / "out").exists()


def test_reference_images_sent_as_edit_request_and_numeric_ledger(tmp_path, home, capsys, monkeypatch):
    from draft_stills.core import build_edit_body, find_reference_images
    refs_dir = tmp_path / "boards"
    refs_dir.mkdir()
    (refs_dir / "Test Song.png").write_bytes(b"\x89PNG ref")
    (refs_dir / "other.jpg").write_bytes(b"\xff\xd8 ref2")
    shot = shot_file(tmp_path)
    refs = find_reference_images(refs_dir, "Test Song")
    assert [p.name for p in refs] == ["Test Song.png"]
    assert len(find_reference_images(refs_dir)) == 2
    url, ctype, body = build_edit_body("a prompt", refs)
    assert url.endswith("/v1/images/edits") and ctype.startswith("multipart/form-data")
    assert b'name="image[]"; filename="Test Song.png"' in body and b"\x89PNG ref" in body

    captured = {}
    def fake_api(prompt, key, size, refs=None, model=None, quality=None):
        captured["prompt"] = prompt
        captured["refs"] = refs
        return PNG, USAGE

    monkeypatch.setenv("BACKGROUND_OPENAI_API_KEY", "fake")
    monkeypatch.setattr(cli, "call_image_api", fake_api)
    rc = cli.main(paid_args(shot, tmp_path / "out", "--reference", str(refs_dir)))
    report = last_report(capsys)
    assert rc == 0 and len(captured["refs"]) == 1 and "reference image" in captured["prompt"]
    assert report["saved"] == [1, 3] and report["failed"] == [] and report["api_calls"] == 2
    assert report["actual_spend_usd"] == pytest.approx(0.001)
    assert report["estimated_spend_usd"] == 0.5 and report["cap_charge_usd"] == 0.5
    rows = [json.loads(line) for line in (home / "usage.jsonl").read_text().splitlines()]
    completions = [row for row in rows if row["event"] == "image_generated"]
    assert len(rows) == 4 and len(completions) == 2  # one write-ahead intent + one completion per call
    assert all(isinstance(row["estimated_cost_usd"], (int, float)) for row in rows)
    assert all(isinstance(row["cap_charge_usd"], (int, float)) for row in rows)
    assert all(row["cost_status"] == "actual__price_known" for row in completions)
    assert len({row["intent_id"] for row in rows}) == 2
    assert month_ledger(home / "usage.jsonl")["status"] == "ok"
    manifest = json.loads((tmp_path / "out" / "run-manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["animation_handoff"]) == 3
    hero = manifest["animation_handoff"][2]
    assert hero["end_frame_prompt"] == "Door fully open" and hero["motion_prompt"] == "push-in"
    assert hero["end_frame_status"] == "NOT_GENERATED__ANIMATION_HANDOFF_REQUIRED"
    assert "START FRAMES ONLY" in manifest["animation_handoff_note"]


def test_per_image_cap_stops_before_spend(tmp_path, home, capsys, monkeypatch):
    shot = shot_file(tmp_path)
    home.mkdir(parents=True, exist_ok=True)
    month = dt.date.today().strftime("%Y-%m")
    (home / "usage.jsonl").write_text(json.dumps({
        "time": f"{month}-01T10:00:00", "program": "draft-stills", "model": "test-image",
        "cost_usd": 0.0005, "estimated_cost_usd": 19.9, "cap_charge_usd": 19.9,
        "cost_status": "actual__price_known", "input_tokens": 100, "output_tokens": 200,
        "input_price_per_mtok": 1.0, "output_price_per_mtok": 2.0,
    }) + "\n", encoding="utf-8")
    calls = []
    monkeypatch.setenv("BACKGROUND_OPENAI_API_KEY", "fake")
    monkeypatch.setattr(cli, "call_image_api", lambda *args: calls.append(args) or (PNG, USAGE))
    rc = cli.main(paid_args(shot, tmp_path / "out", "--monthly-cap", "20.0"))
    report = last_report(capsys)
    assert rc == 1 and calls == [] and report["api_calls"] == 0
    assert report["failed"] and "cap" in report["failed"][0]["error"]
    assert (tmp_path / "out" / "run-manifest.json").exists()


def test_numeric_cap_charge_persists_across_runs(tmp_path, home, capsys, monkeypatch):
    shot = shot_file(tmp_path)
    monkeypatch.setenv("BACKGROUND_OPENAI_API_KEY", "fake")
    monkeypatch.setattr(cli, "call_image_api", lambda *args: (PNG, USAGE))
    rc = cli.main(paid_args(shot, tmp_path / "first", "--only", "1"))
    first = last_report(capsys)
    assert rc == 0 and first["cap_charge_usd"] == 0.25

    calls = []
    monkeypatch.setattr(cli, "call_image_api", lambda *args: calls.append(args) or (PNG, USAGE))
    rc = cli.main(paid_args(shot, tmp_path / "second", "--only", "3", "--monthly-cap", "0.30"))
    second = last_report(capsys)
    assert rc == 1 and calls == [] and second["api_calls"] == 0
    assert second["month_opening_cap_charge_usd"] == 0.25
    assert second["month_closing_cap_charge_usd"] == 0.25
    assert "cap" in second["failed"][0]["error"]


def test_actual_above_reserve_is_charged_and_stops_next_call(tmp_path, home, capsys, monkeypatch):
    monkeypatch.setenv("BACKGROUND_OPENAI_API_KEY", "fake")
    monkeypatch.setattr(cli, "call_image_api", lambda *args: (PNG, USAGE))
    out = tmp_path / "out"
    rc = cli.main(paid_args(shot_file(tmp_path), out, "--estimate-per-image-usd", "0.0001"))
    report = last_report(capsys)
    assert rc == 1 and report["api_calls"] == 1 and report["saved"] == [1]
    assert report["actual_spend_usd"] == pytest.approx(0.0005)
    assert report["cap_charge_usd"] == pytest.approx(0.0005)
    assert "exceeded reserve" in report["failed"][0]["error"]
    assert not (out / "002_3.png").exists()
    row = json.loads((home / "usage.jsonl").read_text().splitlines()[-1])
    assert row["event"] == "image_generated"
    assert row["estimate_exceeded"] is True and row["cap_charge_usd"] == pytest.approx(0.0005)


def test_missing_usage_marks_actual_unknown_and_stops(tmp_path, home, capsys, monkeypatch):
    monkeypatch.setenv("BACKGROUND_OPENAI_API_KEY", "fake")
    monkeypatch.setattr(cli, "call_image_api", lambda *args: (PNG, {}))
    out = tmp_path / "out"
    rc = cli.main(paid_args(shot_file(tmp_path), out))
    report = last_report(capsys)
    assert rc == 1 and report["api_calls"] == 1 and report["unpriced_api_calls"] == 1
    assert report["saved"] == [1] and report["ledger_status_after"] == "RECONCILIATION_REQUIRED"
    assert not (out / "002_3.png").exists()


def test_completion_append_failure_leaves_blocking_write_ahead_intent(tmp_path, home, capsys, monkeypatch):
    monkeypatch.setenv("BACKGROUND_OPENAI_API_KEY", "fake")
    monkeypatch.setattr(cli, "call_image_api", lambda *args: (PNG, USAGE))
    real_append = cli._append_call_row
    def fail_completion(**kwargs):
        if kwargs["event"] != "image_call_intent":
            raise OSError("synthetic ledger full")
        return real_append(**kwargs)
    monkeypatch.setattr(cli, "_append_call_row", fail_completion)
    rc = cli.main(paid_args(shot_file(tmp_path), tmp_path / "out", "--only", "1"))
    report = last_report(capsys)
    assert rc == 1 and report["api_calls"] == 1 and report["ledger_completion_failures"] == 1
    assert report["ledger_status_after"] == "RECONCILIATION_REQUIRED"
    ledger = month_ledger(home / "usage.jsonl")
    assert ledger["cap_charge_usd"] == 0.25 and ledger["unknown_actual_entries"] == 1
    rows = [json.loads(line) for line in (home / "usage.jsonl").read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["event"] == "image_call_intent"


def test_intent_append_failure_makes_no_provider_call(tmp_path, home, capsys, monkeypatch):
    monkeypatch.setenv("BACKGROUND_OPENAI_API_KEY", "fake")
    calls = []
    monkeypatch.setattr(cli, "call_image_api", lambda *args: calls.append(args))
    monkeypatch.setattr(cli, "append_ledger_row", lambda *args: (_ for _ in ()).throw(OSError("synthetic full")))
    rc = cli.main(paid_args(shot_file(tmp_path), tmp_path / "out", "--only", "1"))
    report = last_report(capsys)
    assert rc == 1 and calls == [] and report["api_calls"] == 0
    assert "no API call" in report["failed"][0]["error"]


def test_resume_with_different_only_filter_never_repays_existing_shot(tmp_path, home, capsys, monkeypatch):
    shot = shot_file(tmp_path)
    out = tmp_path / "out"
    monkeypatch.setenv("BACKGROUND_OPENAI_API_KEY", "fake")
    monkeypatch.setattr(cli, "call_image_api", lambda *args: (PNG, USAGE))
    rc = cli.main(paid_args(shot, out))
    assert rc == 0
    last_report(capsys)
    calls = []
    monkeypatch.setattr(cli, "call_image_api", lambda *args: calls.append(args) or (PNG, USAGE))
    rc = cli.main(paid_args(shot, out, "--only", "3"))
    report = last_report(capsys)
    assert rc == 0 and calls == [] and report["api_calls"] == 0
    assert report["skipped_existing"] == [3] and report["saved"] == []
    assert (out / "002_3.png").exists()


def test_only_plan_uses_stable_source_index(tmp_path, home, capsys):
    rc = cli.main(["--shotlist", str(shot_file(tmp_path)), "--output", str(tmp_path / "s"),
                   "--only", "3", "--json"])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["plan"][0]["file"] == "002_3.png"


def test_tiny_positive_reserve_is_never_rounded_to_zero(tmp_path, home, capsys, monkeypatch):
    monkeypatch.setitem(core.PRICE_PER_MTOK, "test-image", (0.00001, 0.00002))
    monkeypatch.setenv("BACKGROUND_OPENAI_API_KEY", "fake")
    monkeypatch.setattr(cli, "call_image_api", lambda *args: (PNG, USAGE))
    rc = cli.main(paid_args(shot_file(tmp_path), tmp_path / "out", "--only", "1",
                            "--estimate-per-image-usd", "0.0000001"))
    report = last_report(capsys)
    assert rc == 0 and report["estimated_spend_usd"] == 0.0000001
    assert report["cap_charge_usd"] == 0.0000001
    ledger = month_ledger(home / "usage.jsonl")
    assert ledger["estimated_spend_usd"] == 0.0000001 and ledger["cap_charge_usd"] == 0.0000001
    row = [json.loads(line) for line in (home / "usage.jsonl").read_text().splitlines()][-1]
    assert row["estimated_cost_usd"] == 0.0000001 and row["cap_charge_usd"] == 0.0000001


def test_bad_time_is_flagged_not_silently_dropped(tmp_path):
    log = tmp_path / "usage.jsonl"
    log.write_text(json.dumps({"time": "garbage", "program": "draft-stills", "cap_charge_usd": 1.0,
                               "estimated_cost_usd": 1.0}) + "\n")
    ledger = month_ledger(log)
    assert ledger["unreadable_entries"] == 1 and ledger["unattributed_entries"] == 1
    assert ledger["unknown_cap_entries"] == 1 and ledger["status"] == "RECONCILIATION_REQUIRED"


@pytest.fixture(params=["windows", "elsewhere"])
def system(request, monkeypatch, tmp_path_factory):
    """Publish files the way each system does. Off Windows, a stand-in gives rename Windows' refusal to replace."""
    windows = request.param == "windows"
    monkeypatch.setattr(cli, "WINDOWS", windows)
    if windows:
        real = os.rename
        def rename(source, path):
            if Path(path).exists():
                raise FileExistsError(183, "Cannot create a file when that file already exists")
            real(source, path)
        monkeypatch.setattr(cli.os, "rename", rename)
        monkeypatch.setattr(cli.os, "link", lambda *args: (_ for _ in ()).throw(PermissionError(5, "Access is denied")))
    elif os.name == "nt":
        probe = tmp_path_factory.mktemp("links") / "a"
        probe.write_bytes(b"x")
        try:
            os.link(probe, probe.with_name("b"))
        except OSError:
            pytest.skip("hard links are not allowed here, and Windows does not use them")
    return "rename" if windows else "link"


def test_a_picture_is_published_whole_and_alone(tmp_path, system):
    cli._exclusive_bytes(tmp_path / "candidate.png", b"whole")
    assert [(p.name, p.read_bytes()) for p in tmp_path.iterdir()] == [("candidate.png", b"whole")]


def test_an_existing_picture_is_never_replaced(tmp_path, system):
    dest = tmp_path / "candidate.png"
    dest.write_bytes(b"approved")
    with pytest.raises(FileExistsError):
        cli._exclusive_bytes(dest, b"new", paid=False)
    assert dest.read_bytes() == b"approved" and [p.name for p in tmp_path.iterdir()] == ["candidate.png"]


def test_atomic_image_failure_leaves_no_partial_destination(tmp_path, monkeypatch, system):
    dest = tmp_path / "candidate.png"
    monkeypatch.setattr(cli.os, system, lambda *args: (_ for _ in ()).throw(OSError("synthetic failure")))
    with pytest.raises(OSError):
        cli._exclusive_bytes(dest, b"partial", paid=False)
    assert not dest.exists() and list(tmp_path.glob("*.tmp")) == []


def test_replace_is_never_used(tmp_path, home, monkeypatch, system):
    monkeypatch.setattr(cli.os, "replace", lambda *args: pytest.fail("os.replace overwrites"))
    monkeypatch.setenv(cli.KEY_ENV, "fake")
    monkeypatch.setattr(cli, "call_image_api", lambda *args: (PNG, USAGE))
    for _ in range(2):
        assert cli.main(paid_args(shot_file(tmp_path), tmp_path / "out")) == 0
    assert (tmp_path / "out" / "run-manifest-1.json").is_file()


def test_paid_ledger_lock_is_exclusive(tmp_path):
    from draft_stills.ledger import paid_ledger_lock
    log = tmp_path / "usage.jsonl"
    with paid_ledger_lock(log):
        with pytest.raises(ValueError, match="lock"):
            with paid_ledger_lock(log):
                pass


def test_sanitized_stem_collision_stops_instead_of_misattributing(tmp_path):
    (tmp_path / "001_a_b.png").write_bytes(b"other shot")
    existing, error = cli._existing_candidate(tmp_path, {"shot": "a_b", "source_index": 2})
    assert existing is not None and "collision" in error


def test_mixed_type_duplicate_also_requires_manual_review(tmp_path):
    (tmp_path / "001_1.png").write_bytes(b"string-side shot")
    existing, error = cli._existing_candidate(tmp_path, {"shot": 1, "source_index": 2})
    assert existing is not None and "manual review" in error


def test_orphaned_temp_blocks_resume_instead_of_repayment(tmp_path):
    temp = tmp_path / "002_3.png.orphan.tmp"
    temp.write_bytes(b"complete but unpublished")
    existing, error = cli._existing_candidate(tmp_path, {"shot": 3, "source_index": 2})
    assert existing == temp and "interrupted image temp" in error
    assert temp.exists()  # preserved for manual recovery, never silently deleted


def test_cross_month_completion_supersedes_prior_intent(tmp_path):
    log = tmp_path / "usage.jsonl"
    current_month = dt.date.today().strftime("%Y-%m")
    previous_month = (dt.date.today().replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")
    intent = {"time": f"{previous_month}-28T23:59:00", "program": "draft-stills",
              "intent_id": "cross-month", "event": "image_call_intent", "model": "test-image",
              "cost_usd": None, "estimated_cost_usd": 0.25, "cap_charge_usd": 0.25}
    done = {"time": f"{current_month}-01T00:01:00", "program": "draft-stills",
            "intent_id": "cross-month", "event": "image_generated", "model": "test-image",
            "cost_usd": 0.0005, "estimated_cost_usd": 0.25, "cap_charge_usd": 0.25,
            "input_tokens": 100, "output_tokens": 200,
            "input_price_per_mtok": 1.0, "output_price_per_mtok": 2.0}
    log.write_text(json.dumps(intent) + "\n" + json.dumps(done) + "\n", encoding="utf-8")
    previous = month_ledger(log, previous_month)
    current = month_ledger(log, current_month)
    assert previous["entries"] == 0 and previous["prior_unresolved_entries"] == 0
    assert current["entries"] == 1 and current["accounted_entries"] == 1
    assert current["cap_charge_usd"] == 0.25 and current["actual_spend_usd"] == 0.0005
    assert current["status"] == "ok" and current["prior_unresolved_entries"] == 0


def test_prior_unresolved_intent_blocks_next_month_before_call(tmp_path, home, monkeypatch):
    home.mkdir(parents=True)
    previous_month = (dt.date.today().replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")
    intent = {"time": f"{previous_month}-28T23:59:00", "program": "draft-stills",
              "intent_id": "unresolved-prior", "event": "image_call_intent", "model": "test-image",
              "cost_usd": None, "estimated_cost_usd": 0.25, "cap_charge_usd": 0.25}
    (home / "usage.jsonl").write_text(json.dumps(intent) + "\n", encoding="utf-8")
    ledger = month_ledger(home / "usage.jsonl")
    assert ledger["entries"] == 0 and ledger["cap_charge_usd"] == 0.0
    assert ledger["prior_unresolved_entries"] == 1
    assert ledger["prior_unresolved_cap_charge_usd"] == 0.25
    assert ledger["prior_unknown_actual_entries"] == 1
    assert ledger["status"] == "RECONCILIATION_REQUIRED"

    calls = []
    monkeypatch.setenv("BACKGROUND_OPENAI_API_KEY", "fake")
    monkeypatch.setattr(cli, "call_image_api", lambda *args: calls.append(args))
    with pytest.raises(ValueError, match="reconciliation"):
        cli.main(paid_args(shot_file(tmp_path), tmp_path / "out"))
    assert calls == [] and not (tmp_path / "out").exists()
