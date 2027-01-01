from test_attack_retry_write import order, home  # noqa: F401


def test_abbreviated_run_flag_cannot_authorize_spending(order):
    run, calls = order
    # A partial option is not explicit --run approval.
    try:
        run(preview=True, extra=("--ru",))
    except SystemExit as exc:
        assert exc.code == 2
    assert not calls
