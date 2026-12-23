"""A damaged or oddly typed shot list is refused with a plain message (ValueError), never a crash."""
import json

import pytest

from draft_stills import core


def test_deeply_nested_file_is_refused(tmp_path):
    f = tmp_path / "Deep - Shot List.json"
    f.write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")
    with pytest.raises(ValueError, match="nested too deeply"):
        core.load_shot_list(f)


@pytest.mark.parametrize("title", [1999, ["Song"], {"name": "Song"}, True])
def test_song_title_must_be_text(tmp_path, title):
    f = tmp_path / "Odd - Shot List.json"
    f.write_text(json.dumps({"shot_list": {"song_title": title, "sections": [
        {"shots": [{"shot": 1, "image_prompt": "a porch"}]}]}}), encoding="utf-8")
    with pytest.raises(ValueError, match="song title should be text"):
        core.load_shot_list(f)


def test_text_or_missing_title_still_loads(tmp_path):
    for body in ({"song_title": "Test Song"}, {}):
        f = tmp_path / "Ok - Shot List.json"
        f.write_text(json.dumps({"shot_list": {**body, "sections": [{"shots": [{"shot": 1}]}]}}), encoding="utf-8")
        assert core.load_shot_list(f)["sections"][0]["shots"][0]["shot"] == 1
