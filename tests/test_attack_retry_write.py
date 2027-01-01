"""Synthetic CLI orders only. No provider or credentials."""
import json

import pytest

from draft_stills import cli
from test_cli import PNG, USAGE, home, paid_args  # noqa: F401


@pytest.fixture
def order(tmp_path, home, monkeypatch):
    class Calls(list):
        answer = PNG
        interrupt = False

        def __call__(self, prompt, *args):
            self.append(prompt)
            if self.interrupt:
                raise KeyboardInterrupt
            return self.answer, USAGE

    calls = Calls()
    monkeypatch.setattr(cli, "call_image_api", calls)
    monkeypatch.setenv(cli.KEY_ENV, "fake")
    path = tmp_path / "shots.json"

    def run(label=1, prompt="forest", *, more=(), preview=False, extra=()):
        shots = [{"shot": n, "image_prompt": prompt} for n in (label, *more)]
        path.write_text(json.dumps({"sections": [{"shots": shots}]}), encoding="utf-8")
        args = paid_args(path, tmp_path / "out", *extra)
        if preview:
            args.remove("--run")
        return cli.main(args)

    return run, calls


def test_no_reorder_after_paid_picture_fails_to_sync(order, monkeypatch):
    run, calls = order
    sync = cli.os.fsync

    def fail_picture(fd):
        # Only the picture, not the ledger or manifest, has this size.
        if cli.os.fstat(fd).st_size == len(PNG):
            raise OSError("synthetic disk failure")
        sync(fd)

    with monkeypatch.context() as m:
        m.setattr(cli.os, "fsync", fail_picture)
        assert run() == 1
    assert len(calls) == 1
    run()
    assert len(calls) == 1, "the same shot was ordered again without review"
