import json

import pytest

from draft_stills import cli


SHOTLIST = {
    "shot_list": {
        "song_title": "Test Song",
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


def test_run_resumes_and_survives_a_failed_shot(tmp_path, home, capsys, monkeypatch):
    shot = tmp_path / "Song - Shot List.json"
    shot.write_text(json.dumps(SHOTLIST), encoding="utf-8")
    out = tmp_path / "stills"
    out.mkdir()
    (out / "001_1.png").write_bytes(b"already here")  # shot 1 already done

    calls = []

    def fake_api(prompt, key, size, refs=None, model=None, quality=None):
        calls.append(prompt)
        if "Door opens" in prompt:
            raise RuntimeError("provider hiccup")
        return b"\x89PNG new"

    monkeypatch.setenv("BACKGROUND_OPENAI_API_KEY", "fake-key")
    monkeypatch.setattr(cli, "call_image_api", fake_api)
    rc = cli.main(["--shotlist", str(shot), "--output", str(out), "--run", "--json"])
    report = json.loads(capsys.readouterr().out.strip().splitlines()[-1])  # summary is one compact JSON line
    assert rc == 1  # one shot failed
    assert report["skipped_existing"] == [1]
    assert report["failed"][0]["shot"] == 3
    assert (out / "001_1.png").read_bytes() == b"already here"  # untouched


def test_reference_images_sent_as_edit_request(tmp_path, home, capsys, monkeypatch):
    from draft_stills.core import build_edit_body, find_reference_images

    refs_dir = tmp_path / "boards"
    refs_dir.mkdir()
    (refs_dir / "Test Song.png").write_bytes(b"\x89PNG ref")
    (refs_dir / "other.jpg").write_bytes(b"\xff\xd8 ref2")
    shot = tmp_path / "Song - Shot List.json"
    shot.write_text(json.dumps(SHOTLIST), encoding="utf-8")

    refs = find_reference_images(refs_dir, "Test Song")
    assert [p.name for p in refs] == ["Test Song.png"]  # named match wins
    assert len(find_reference_images(refs_dir)) == 2      # no title -> all images

    url, ctype, body = build_edit_body("a prompt", refs)
    assert url.endswith("/v1/images/edits")
    assert ctype.startswith("multipart/form-data")
    assert b'name="image[]"; filename="Test Song.png"' in body and b"\x89PNG ref" in body
    assert b'name="prompt"' in body and b"a prompt" in body

    captured = {}

    def fake_api(prompt, key, size, refs=None, model=None, quality=None):
        captured["prompt"] = prompt
        captured["refs"] = refs
        return b"\x89PNG new", {"input_tokens": 100, "output_tokens": 2000, "total_tokens": 2100}

    monkeypatch.setenv("BACKGROUND_OPENAI_API_KEY", "fake")
    monkeypatch.setattr(cli, "call_image_api", fake_api)
    rc = cli.main(["--shotlist", str(shot), "--output", str(tmp_path / "out"),
                   "--reference", str(refs_dir), "--run"])
    assert rc == 0
    assert len(captured["refs"]) == 1 and "reference image" in captured["prompt"]
    report = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert report["saved"] == [1, 3] and report["failed"] == []


def test_per_image_cap_stops_before_spend(tmp_path, home, capsys, monkeypatch):
    shot = tmp_path / "Song - Shot List.json"
    shot.write_text(json.dumps(SHOTLIST), encoding="utf-8")
    home.mkdir(parents=True, exist_ok=True)
    log = home / "usage.jsonl"
    month = __import__("datetime").date.today().strftime("%Y-%m")
    log.write_text(json.dumps({"time": f"{month}-01T10:00:00", "program": "draft-stills",
                                "cost_usd": 19.9}) + "\n", encoding="utf-8")

    calls = []

    def fake_api(prompt, key, size, refs=None, model=None, quality=None):
        calls.append(prompt)
        return b"\x89PNG", {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}

    monkeypatch.setenv("BACKGROUND_OPENAI_API_KEY", "fake")
    monkeypatch.setattr(cli, "call_image_api", fake_api)
    rc = cli.main(["--shotlist", str(shot), "--output", str(tmp_path / "out"),
                   "--run", "--monthly-cap", "20.0", "--json"])
    report = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 1 and calls == []  # cap would be exceeded: zero API calls made
    assert report["failed"] and "cap" in report["failed"][0]["error"]
    assert (tmp_path / "out" / "run-manifest.json").exists()
