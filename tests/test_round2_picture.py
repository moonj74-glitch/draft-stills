"""One synthetic indexed pixel, with no palette entry for its color."""
import struct
import zlib

from test_attack_retry_write import PNG, home, order  # noqa: F401


def test_missing_palette_entry_is_not_success(order):
    run, calls = order

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 3, 0, 0, 0)
    calls.answer = (PNG[:8] + chunk(b"IHDR", header)
                    + chunk(b"PLTE", bytes(3))  # only index 0 exists
                    + chunk(b"IDAT", zlib.compress(b"\x00\x01"))  # uses index 1
                    + chunk(b"IEND", b""))
    assert run() != 0
