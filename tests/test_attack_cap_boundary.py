from test_attack_retry_write import order, home  # noqa: F401


def test_third_ten_cent_reserve_fits_thirty_cent_cap(order):
    run, calls = order
    run(1, more=(2, 3, 4), extra=("--estimate-per-image-usd", "0.10",
                                  "--monthly-cap", "0.30"))
    assert len(calls) == 3, "stop before shot four, not before shot three"
