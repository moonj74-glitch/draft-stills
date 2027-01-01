import json

import pytest

from test_attack_retry_write import order, home  # noqa: F401


def test_interrupted_second_order_does_not_leave_current_success(order, tmp_path):
    run, calls = order
    assert run(1) == 0
    calls.interrupt = True
    with pytest.raises(KeyboardInterrupt):
        run(1, more=(2,))
    current = tmp_path / "out" / "run-manifest.json"
    if current.exists():
        receipt = json.loads(current.read_text(encoding="utf-8"))
        assert receipt["failed"] or receipt.get("interrupted"), receipt["saved"]
