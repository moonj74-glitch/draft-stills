"""Cap checks with fake prices, isolated logs and fake orders."""
import datetime as dt
import json

from test_attack_retry_write import home, order  # noqa: F401


def test_charge_cannot_understate_verified_cost(order, home):
    run, calls = order
    home.mkdir()
    # A stale charge field says one cent; the recorded tokens verify $1.
    (home / "usage.jsonl").write_text(json.dumps({
        "program": "draft-stills", "time": dt.datetime.now().isoformat(),
        "model": "test-image", "input_tokens": 0, "output_tokens": 500000,
        "cost_usd": 1.0, "cap_charge_usd": 0.01,
    }) + "\n", encoding="utf-8")
    try:
        run(extra=("--monthly-cap", "1.00"))
    except (ValueError, SystemExit):
        pass
    assert not calls


def test_shared_cap_counts_larger_reserve(order, home):
    run, calls = order
    home.mkdir()
    (home / "config.toml").write_text("[common]\nmonthly_cap_usd = 1.0\n", encoding="utf-8")
    (home / "usage.jsonl").write_text(json.dumps({
        "program": "draft-stills", "time": dt.datetime.now().isoformat(),
        "model": "test-image", "input_tokens": 0, "output_tokens": 5000,
        "cost_usd": 0.01, "estimated_cost_usd": 0.90,
    }) + "\n", encoding="utf-8")
    run()
    assert not calls, "90 cents reserved plus 25 cents exceeds the shared dollar"


def test_rounding_cannot_approve_over_cap(order):
    run, calls = order
    run(more=(2,), extra=("--estimate-per-image-usd", "0.1250000002",
                         "--monthly-cap", "0.25"))
    assert len(calls) == 1
