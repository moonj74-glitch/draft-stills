"""The two faults a full code check found on 2026-12-26. Made-up files and a fake provider only."""
import io
import socket
import urllib.error

import pytest

from draft_stills import cli, ledger
from test_cli import PNG, USAGE, home, last_report, paid_args, shot_file  # noqa: F401


def http(code, body=b"{}"):
    return urllib.error.HTTPError("https://example.invalid", code, "no", {}, io.BytesIO(body))


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv(cli.KEY_ENV, "made-up")


def test_a_folder_that_cannot_take_the_picture_costs_nothing(tmp_path, home, key, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(cli, "call_image_api", lambda *a, **k: calls.append(1) or (PNG, USAGE))

    def refuse(**_):
        raise PermissionError("no room for this name")
    monkeypatch.setattr(cli.tempfile, "mkstemp", refuse)
    try:
        cli.main(paid_args(shot_file(tmp_path), tmp_path / "out"))
    except (OSError, SystemExit):
        pass  # this fake also refuses the run's record; a real long name only refuses the picture
    assert calls == [] and not cli.usage_log().exists()


def test_a_name_too_long_for_windows_is_told_before_the_call(tmp_path, home, key, monkeypatch, capsys):
    shots = tmp_path / "Song - Shot List.json"
    shots.write_text(shot_file(tmp_path).read_text("utf-8").replace('"shot": 1', '"shot": "' + "a" * 245 + '"', 1), "utf-8")
    monkeypatch.setattr(cli, "call_image_api", lambda *a, **k: pytest.fail("nothing may be sent"))
    cli.main(paid_args(shots, tmp_path / "out"))
    assert "no API call" in str(last_report(capsys))
    assert not cli.usage_log().exists()


@pytest.mark.parametrize("error", [http(401), http(429), http(400, b'{"error": {"code": "invalid_size"}}'),
                                   urllib.error.URLError(socket.gaierror(11001, "offline")), FileNotFoundError("reference.png")],
                         ids=["wrong key", "too many", "bad request", "offline", "no reference"])
def test_a_call_that_made_no_picture_does_not_block_the_next_run(tmp_path, home, key, monkeypatch, capsys, error):
    def fail(*_a, **_k):
        raise error
    shots, out = shot_file(tmp_path), tmp_path / "out"
    monkeypatch.setattr(cli, "call_image_api", fail)
    assert cli.main(paid_args(shots, out)) != 0
    assert "nothing was charged" in str(last_report(capsys))
    month = ledger.month_ledger(cli.usage_log())
    assert month["status"] == "ok" and month["cap_charge_usd"] == 0
    assert not list(out.glob("*.tmp"))
    monkeypatch.setattr(cli, "call_image_api", lambda *a, **k: (PNG, USAGE))
    assert cli.main(paid_args(shots, out)) == 0
    assert len(list(out.glob("*.png"))) == 2


@pytest.mark.parametrize("error", [http(500), http(400, b'{"error": {"code": "moderation_blocked"}}'), TimeoutError("slow"),
                                   urllib.error.URLError(TimeoutError("slow"))], ids=["server", "refused picture", "slow", "slow start"])
def test_a_call_that_may_have_cost_money_still_blocks(tmp_path, home, key, monkeypatch, capsys, error):
    def fail(*_a, **_k):
        raise error
    monkeypatch.setattr(cli, "call_image_api", fail)
    cli.main(paid_args(shot_file(tmp_path), tmp_path / "out"))
    assert ledger.month_ledger(cli.usage_log())["status"] == "RECONCILIATION_REQUIRED"
