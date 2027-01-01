from test_attack_retry_write import order, home, PNG  # noqa: F401


def test_png_header_and_end_without_pixels_is_not_success(order):
    run, calls = order
    # Signature and valid IEND only: no header or image data.
    calls.answer = PNG[:8] + PNG[-12:]
    assert run() != 0
