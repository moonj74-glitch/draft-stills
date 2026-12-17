import json

import pytest

from draft_stills import cli


SHOTLIST = {
    "shot_list": {
        "sections": [
            {"section": "Verse 1", "shots": [
                {"shot": 1, "kind": "still", "image_prompt": "Painted porch, 16:9"},
                {"shot": 2, "kind": "lip_sync", "image_prompt": "", "lyric_line": "a line"},
                {"shot": 3, "kind": "hero_motion", "image_prompt": "Door opens", "motion_prompt": "push-in"},
            ]},
        ]
    }
}


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    monkeypatch.setenv("CLAUDE_CREDIT_TOOLS_HOME", str(h))
    return h


def test_preview_json_is_machine_readable(tmp_path, home, capsys):
    shot = tmp_path / "Song - Shot List.json"
    shot.write_text(json.dumps(SHOTLIST), encoding="utf-8")
    out = tmp_path / "stills"
    rc = cli.main(["--shotlist", str(shot), "--output", str(out), "--json"])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "preview" and report["api_calls"] == 0
    assert report["shots"] == 2  # lip-sync shot without a prompt is skipped
    assert [p["shot"] for p in report["plan"]] == [1, 3]
    assert report["plan"][1]["prompt"].startswith("Start frame for a motion shot.")
    assert not out.exists()  # preview wrote nothing


def test_preview_human_lists_plan_lines(tmp_path, home, capsys):
    shot = tmp_path / "Song - Shot List.json"
    shot.write_text(json.dumps(SHOTLIST), encoding="utf-8")
    rc = cli.main(["--shotlist", str(shot), "--output", str(tmp_path / "stills")])
    assert rc == 0
    text = capsys.readouterr().out
    assert '"api_calls": 0' in text and "shot 1 (still)" in text


def test_only_filters_shots(tmp_path, home, capsys):
    shot = tmp_path / "Song - Shot List.json"
    shot.write_text(json.dumps(SHOTLIST), encoding="utf-8")
    rc = cli.main(["--shotlist", str(shot), "--output", str(tmp_path / "s"), "--only", "3", "--json"])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert [p["shot"] for p in report["plan"]] == [3]
