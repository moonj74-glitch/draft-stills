"""Synthetic orders only; reuse the original fake client and temporary ledger."""
import json
from pathlib import Path

import pytest

from draft_stills import cli
from test_attack_retry_write import PNG, home, order  # noqa: F401
from test_cli import paid_args


def test_empty_write_blocks_reorder(order, monkeypatch):
    run, calls = order
    real_open = open

    def full_disk(path, mode, *args, **kwargs):
        if mode == "wb" and ".png." in Path(path).name:
            raise OSError("disk full before first byte")
        return real_open(path, mode, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(cli, "open", full_disk, raising=False)
        assert run() == 1 and len(calls) == 1
    run()
    assert len(calls) == 1


def test_pre_upgrade_accent_not_reordered(order, tmp_path):
    run, calls = order
    out = tmp_path / "out"
    out.mkdir()
    label = "Cafe\u0301"
    # Before NFC normalization the combining accent was stripped.
    (out / "001_Cafe.png").write_bytes(PNG)
    (out / "run-manifest.json").write_text(json.dumps({
        "saved": [label], "generated_files": ["001_Cafe.png"],
    }), encoding="utf-8")
    run(label)
    assert not calls


def test_clock_rollback_keeps_pending_order_blocked(order, home):
    run, calls = order
    home.mkdir()
    # The clock was ahead when the first order stopped without a completion.
    (home / "usage.jsonl").write_text(json.dumps({
        "program": "draft-stills", "event": "image_call_intent",
        "item": "shot 1", "intent_id": "pending", "cap_charge_usd": 0.25,
        "time": "2099-01-01T12:00:00",
    }) + "\n", encoding="utf-8")
    try:
        run()
    except (ValueError, SystemExit):
        pass
    assert not calls


def test_duplicate_accent_labels_stop_before_first_order(order):
    run, calls = order
    # The two spellings are already treated as one shot on resume.
    try:
        run("Café", more=("Cafe\u0301",))
    except (ValueError, SystemExit):
        pass
    assert not calls


def test_no_identity_guess_after_receipt_failure(order, monkeypatch):
    run, calls = order
    with monkeypatch.context() as m:
        def no_receipt(*args):
            raise OSError("receipt could not be saved")

        m.setattr(cli, "_write_manifest", no_receipt)
        with pytest.raises(OSError, match="receipt"):
            run("A/B", "forest")
    assert calls == ["forest"]
    assert run("A B", "ocean") != 0, "unowned forest candidate accepted as ocean"


def test_different_project_same_number_not_reused(order, tmp_path):
    run, calls = order
    assert run(1, "forest") == 0
    other = tmp_path / "different-song.json"
    other.write_text(json.dumps({"song_title": "Ocean", "sections": [
        {"shots": [{"shot": 1, "image_prompt": "ocean"}]}
    ]}), encoding="utf-8")
    assert cli.main(paid_args(other, tmp_path / "out")) != 0


def test_same_list_file_with_another_title_is_another_song(order, tmp_path):
    """Found by GPT. Added by the Claude Code PC seat."""
    _, calls = order
    path = tmp_path / "list.json"

    def run(title):
        path.write_text(json.dumps({**({"song_title": title} if title else {}), "sections": [
            {"shots": [{"shot": 1, "image_prompt": "forest"}]}]}), encoding="utf-8")
        return cli.main(paid_args(path, tmp_path / "out"))
    assert run(None) == 0 and run("Forest") == 0 and run("Ocean") != 0 and len(calls) == 1
