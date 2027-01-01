"""Bad input is refused before any call, and only whole pictures count. Every provider call is fake."""
import json
import zlib
from pathlib import Path

import pytest

from draft_stills import cli, core
from test_cli import PNG, SHOTLIST, USAGE, home, last_report, paid_args, shot_file  # noqa: F401


@pytest.fixture
def calls(monkeypatch):
    made = []
    monkeypatch.setenv(cli.KEY_ENV, "fake")
    monkeypatch.setattr(cli, "call_image_api", lambda prompt, *a: made.append(prompt) or (PNG, dict(USAGE)))
    return made


def replace_chunk(data, start, payload):
    end = start + 12 + int.from_bytes(data[start:start + 4], "big")
    body = data[start + 4:start + 8] + payload
    return (data[:start] + len(payload).to_bytes(4, "big") + body
            + zlib.crc32(body).to_bytes(4, "big") + data[end:])


@pytest.mark.parametrize("picture", [
    b"", PNG[:-1], b"not a picture", PNG,
    replace_chunk(PNG, 8, bytes(4) + PNG[20:29]),
    replace_chunk(PNG, 8, PNG[16:20] + bytes(4) + PNG[24:29]),
    replace_chunk(PNG, 33, b"broken"),
    replace_chunk(PNG, 33, zlib.compress(bytes(4))),
    PNG[:-1] + b"X",
], ids=["empty", "cut-short", "text", "good", "zero-width", "zero-height",
        "broken-stream", "short-row", "bad-crc"])
def test_resume_picture(tmp_path, home, calls, monkeypatch, capsys, picture):
    # Isolate resume from the Windows-only approved-path policy.
    def approved(path, **kwargs):
        assert Path(path).parent == tmp_path
        return Path(path)

    monkeypatch.setattr(cli.t, "approved", approved)
    out = tmp_path / "out"
    out.mkdir()
    first = out / "001_1.png"
    first.write_bytes(picture)
    (out / "002_3.png").write_bytes(PNG)
    rc = cli.main(paid_args(shot_file(tmp_path), out))
    report = last_report(capsys)
    assert calls == [] and report["api_calls"] == 0
    assert first.read_bytes() == picture and not report["saved"]
    if picture == PNG:
        assert rc == 0 and report["skipped_existing"] == [1, 3]
    else:
        assert rc == 1 and report["skipped_existing"] == [3]
        failure, = report["failed"]
        assert failure["shot"] == 1 and first.name in failure["error"]
        assert "needs a look" in failure["error"]


def test_only_needs_a_number(tmp_path, home, calls):
    with pytest.raises(SystemExit):
        cli.main(paid_args(shot_file(tmp_path), tmp_path / "out", "--only"))
    assert calls == [] and not (tmp_path / "out").exists()


@pytest.mark.parametrize("numbers,named", [(["3", "99"], "99"), (["2"], "2")])  # 2 is a lip-sync shot
def test_only_names_the_shots_it_cannot_make(tmp_path, home, calls, numbers, named):
    with pytest.raises(ValueError, match=f"shot {named} "):
        cli.main(paid_args(shot_file(tmp_path), tmp_path / "out", "--only", *numbers))
    assert calls == []


def test_a_reference_folder_without_pictures_is_refused(tmp_path, home, calls):
    (tmp_path / "boards").mkdir()
    (tmp_path / "boards" / "notes.txt").write_text("x")
    with pytest.raises(ValueError, match="reference folder"):
        cli.main(paid_args(shot_file(tmp_path), tmp_path / "out", "--reference", str(tmp_path / "boards")))
    assert calls == []


def test_preview_names_the_reference_pictures(tmp_path, home, capsys):
    (tmp_path / "boards").mkdir()
    (tmp_path / "boards" / "Other Song.png").write_bytes(PNG)
    cli.main(["--shotlist", str(shot_file(tmp_path)), "--output", str(tmp_path / "out"), "--json",
              "--reference", str(tmp_path / "boards")])
    assert last_report(capsys)["reference_files"] == ["Other Song.png"]


def sections(*shots):
    return {"sections": [{"shots": list(shots)}]}


@pytest.mark.parametrize("data,words", [
    ("{cut", "cut short"), ([1], "no sections"), ({"shot_list": []}, "no sections"), ({"sections": ["x"]}, "section 1"),
    ({"sections": [{"shots": ["x"]}]}, "section 1"), (sections({"image_prompt": "a"}), "without a number"),
    (sections({"shot": True}), "without a number"), (sections({"shot": 1, "image_prompt": 5}), "should be text"),
    (sections({"shot": 1}, {"shot": 1}), "two shots are numbered 1"), (sections({"shot": 1}, {"shot": "1"}), "two shots"),
])
def test_a_damaged_shot_list_says_what_is_wrong(tmp_path, home, data, words):
    f = tmp_path / "s.json"
    f.write_text(data if isinstance(data, str) else json.dumps(data))
    with pytest.raises(ValueError, match=words):
        core.load_shot_list(f)


@pytest.mark.parametrize("sent,words", [(b'{"error": "x"}', "did not send a PNG"), (PNG[:-1], "cut short"), (b"", "did not send"),
                                        (PNG[:40], "cut short")])
def test_only_a_whole_picture_is_saved_and_the_shot_is_not_paid_for_twice(tmp_path, home, calls, monkeypatch, capsys, sent, words):
    monkeypatch.setattr(cli, "call_image_api", lambda prompt, *a: calls.append(prompt) or (sent, dict(USAGE)))
    out = tmp_path / "out"
    assert cli.main(paid_args(shot_file(tmp_path), out)) == 1
    report = last_report(capsys)
    assert report["saved"] == [] and report["generated_files"] == [] and words in report["failed"][0]["error"]
    assert (out / "001_1.png.unusable.tmp").read_bytes() == sent and not list(out.glob("*.png"))
    assert report["actual_spend_usd"] > 0 and report["ledger_status_after"] == "ok"
    assert cli.main(paid_args(shot_file(tmp_path), out)) == 1
    assert "manual review" in last_report(capsys)["failed"][0]["error"] and len(calls) == 1


def test_a_second_run_keeps_the_first_record(tmp_path, home, calls, capsys):
    out = tmp_path / "out"
    cli.main(paid_args(shot_file(tmp_path), out, "--only", "1"))
    first = (out / "run-manifest.json").read_bytes()
    cli.main(paid_args(shot_file(tmp_path), out))
    cli.main(paid_args(shot_file(tmp_path), out))
    assert (out / "run-manifest-1.json").read_bytes() == first
    assert sorted(p.name for p in out.glob("*.json")) == ["run-manifest-1.json", "run-manifest-2.json", "run-manifest.json"]
    assert last_report(capsys)["skipped_existing"] == [1, 3] and len(calls) == 2


def test_the_paid_run_is_still_blocked_for_a_model_with_no_price(tmp_path, home, calls):
    args = ["gpt-image-2" if a == "test-image" else a for a in paid_args(shot_file(tmp_path), tmp_path / "out")]
    with pytest.raises(ValueError, match="PAID RUN BLOCKED"):
        cli.main(args)
    assert calls == []


def test_a_paid_picture_that_cannot_take_its_name_is_kept(tmp_path, home, calls, monkeypatch, capsys):
    monkeypatch.setattr(cli, "call_image_api", lambda prompt, *a: calls.append(prompt) or (PNG, dict(USAGE)))
    real, out = cli._move_new, tmp_path / "out"

    def locked(source, path):
        if path.suffix == ".png":
            raise PermissionError(13, "in use by another program")
        real(source, path)
    monkeypatch.setattr(cli, "_move_new", locked)
    assert cli.main(paid_args(shot_file(tmp_path), out)) == 1
    kept, = out.glob("001_1.png.*.tmp")
    assert kept.read_bytes() == PNG and kept.name in last_report(capsys)["failed"][0]["error"]
    monkeypatch.setattr(cli, "_move_new", real)
    assert cli.main(paid_args(shot_file(tmp_path), out)) == 1 and len(calls) == 1  # never bought again unseen
