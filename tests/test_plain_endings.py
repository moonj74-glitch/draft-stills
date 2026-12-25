"""A wrong name, folder or file must end in one plain sentence, never a traceback.
Vibe Computer Code found the walls of code by hand on Windows (VCC-SUITE-03, 2026-12-25).

Written by Claude (claude-opus-5-6)."""
from pathlib import Path

import pytest

from draft_stills import cli


def strict(p, exists=False, folder=False, **_):
    """The shared path rule, as it behaves on Jason's computer."""
    q = Path(p).resolve(strict=exists)
    if not exists and q.exists() and not folder:
        raise ValueError("Output already exists; use --resume only for an existing job.")
    return q


@pytest.fixture(autouse=True)
def rules(monkeypatch):
    monkeypatch.setattr(cli.t, "approved", strict)


def stopped(capsys, args):
    code = cli.run([str(a) for a in args])
    said = capsys.readouterr().err.strip()
    assert code == 2 and said.startswith("draft-stills stopped: ") and "\n" not in said and "Traceback" not in said, said
    return said


GOOD = '{"song_title": "Test", "sections": [{"shots": [{"shot": 1, "image_prompt": "a red barn"}]}]}'


@pytest.mark.parametrize("text,word", [("", "typo or is cut short"), ("{\"sections\": [", "typo or is cut short"),
                                       ("[]", "no sections"), ('{"sections": [{"shots": [{"shot": 1}]}]}', "No usable image prompts")])
def test_a_bad_shot_list(tmp_path, capsys, monkeypatch, text, word):
    monkeypatch.setattr(cli.t, "fail", lambda m: (_ for _ in ()).throw(ValueError(m)), raising=False)
    f = tmp_path / "shots.json"
    f.write_text(text, encoding="utf-8")
    assert word in stopped(capsys, ["--shotlist", f, "--output", tmp_path / "out"])
    assert not (tmp_path / "out").exists()


def test_a_missing_shot_list(tmp_path, capsys):
    assert "cannot find" in stopped(capsys, ["--shotlist", tmp_path / "none.json", "--output", tmp_path / "out"])


def test_a_good_list_still_previews(tmp_path, capsys):
    f = tmp_path / "shots.json"
    f.write_text(GOOD, encoding="utf-8")
    assert cli.run(["--shotlist", str(f), "--output", str(tmp_path / "out")]) == 0
