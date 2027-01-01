from test_attack_retry_write import order, home  # noqa: F401


def test_equivalent_accent_on_resume_does_not_order_twice(order):
    run, calls = order
    assert run("Café") == 0
    run("Cafe\u0301")
    assert len(calls) == 1
