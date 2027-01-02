"""Claude (claude-opus-5-6), 2027-01-01. The fault GPT found in the sister programs: a file put in the place of the unfinished
one was published as the picture, or deleted. Every file step is tried as the moment of the exchange. Made-up files only."""
import os

import pytest

from draft_stills import cli
from test_attack_retry_write import PNG, home, order  # noqa: F401

STEPS = ["write", "fsync", "link", "lstat", "rename", "unlink"]


def exchange_at(m, step, turn, before, folder):
    """Put a strange file in the place of every unfinished one, at one moment."""
    real, rename = getattr(os, step), os.rename
    seen = {"n": 0, "busy": False, "done": 0}

    def exchange():
        seen["busy"] = True
        for part in [p for p in folder.iterdir() if p.name.startswith(("001_1.png", "picture.png")) and p.suffix == ".tmp"
                     and ".away." not in p.name]:  # that name is new and random a moment before the file goes: nobody can know it
            other = folder / f"other{seen['done']}"
            other.write_bytes(b"not ours")
            try:
                rename(part, folder / f"moved{seen['done']}")
                rename(other, part)
                seen["done"] += 1
            except PermissionError:  # Windows: the file is held, nobody can take its place
                assert os.name == "nt"
        seen["busy"] = False

    def act(*args, **kwargs):
        if seen["busy"]:
            return real(*args, **kwargs)
        seen["n"] += 1
        now = seen["n"] == turn and folder.exists()
        if now and before:
            exchange()
        try:
            return real(*args, **kwargs)
        finally:
            if now and not before:
                exchange()

    m.setattr(os, step, act)
    return seen


@pytest.mark.parametrize("paid", [True, False])
@pytest.mark.parametrize("step", STEPS)
def test_only_our_own_picture_is_named_or_removed(tmp_path, monkeypatch, step, paid):
    for turn in range(1, 9):
        for before in (True, False):
            folder = tmp_path / f"{turn}{before}"
            folder.mkdir()
            dest = folder / "picture.png"
            with monkeypatch.context() as m:
                seen = exchange_at(m, step, turn, before, folder)
                try:
                    cli._exclusive_bytes(dest, PNG, paid=paid)
                except OSError:
                    pass
            inside = [p.read_bytes() for p in folder.iterdir()]
            assert not dest.exists() or dest.read_bytes() == PNG, (turn, before)
            assert inside.count(b"not ours") >= seen["done"], (turn, before)
            assert not paid or PNG in inside, (turn, before)


@pytest.mark.parametrize("step", ["link", "lstat", "fsync"])
@pytest.mark.parametrize("turn", range(1, 13))
def test_a_paid_picture_survives_an_exchange_and_is_not_ordered_again(order, tmp_path, monkeypatch, step, turn):  # noqa: F811
    run, calls = order
    out = tmp_path / "out"
    with monkeypatch.context() as m:
        seen = exchange_at(m, step, turn, True, out)
        run()
    inside = [p.read_bytes() for p in out.iterdir()]
    picture = out / "001_1.png"
    assert not picture.exists() or picture.read_bytes() == PNG
    assert inside.count(b"not ours") >= seen["done"]
    assert not calls or PNG in inside
    before = len(calls)
    run()
    assert len(calls) <= max(1, before)


def test_the_started_record_removes_only_itself(tmp_path):
    remove, _ = cli._write_plan(tmp_path, tmp_path / "shots.json", "Zub", [])
    plan, = tmp_path.glob("run-manifest-started-*.json")
    assert b"Zub" in plan.read_bytes()  # others may read it during the run
    os.rename(plan, tmp_path / "moved")
    plan.write_bytes(b"not ours")
    remove()
    assert plan.read_bytes() == b"not ours"
    plan.unlink()
    os.rename(tmp_path / "moved", plan)
    remove()
    assert not list(tmp_path.iterdir())


def test_an_older_record_moves_only_itself_and_never_over_another(tmp_path):
    old, kept = tmp_path / "run-manifest.json", tmp_path / "run-manifest-1.json"
    old.write_bytes(b"old")
    kept.write_bytes(b"kept")
    with pytest.raises(FileExistsError):
        cli._move_new(old, kept)
    assert old.read_bytes() == b"old" and kept.read_bytes() == b"kept"
    kept.unlink()
    cli._move_new(old, kept)
    assert kept.read_bytes() == b"old" and not old.exists()
