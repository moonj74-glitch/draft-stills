"""Check saved PNGs before counting a shot as finished, using only the stdlib."""
import struct
import zlib


# Bound scratch memory for damaged or unexpectedly large candidates.
MAX_BYTES = 128 * 1024 * 1024
DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
# Adam7 passes: starting column, starting row, column step, row step.
ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
         (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))


def _whole_rows(header, compressed):
    width, height, depth, color, method, filtering, interlace = header
    if not (0 < width < 2**31 and 0 < height < 2**31):
        return False
    if depth not in DEPTHS.get(color, ()) or method or filtering or interlace > 1:
        return False
    bits = depth * CHANNELS[color]
    layout = []
    for x, y, dx, dy in ADAM7 if interlace else ((0, 0, 1, 1),):
        if width > x and height > y:
            columns = (width - x + dx - 1) // dx
            rows = (height - y + dy - 1) // dy
            layout.append((rows, 1 + (columns * bits + 7) // 8))
    expected = sum(rows * stride for rows, stride in layout)
    if expected > MAX_BYTES:
        return False
    stream = zlib.decompressobj()
    try:
        pixels = stream.decompress(compressed, expected + 1)
    except zlib.error:
        return False
    if not stream.eof or stream.unused_data or len(pixels) != expected:
        return False
    offset = 0
    for rows, stride in layout:
        end = offset + rows * stride
        if any(pixels[i] > 4 for i in range(offset, end, stride)):
            return False
        offset = end
    return True


def readable_png(data: bytes) -> bool:
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return False
    header = None
    palette = started = ended = False
    compressed = bytearray()
    pos = 8
    while pos + 12 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, pos)
        end = pos + 8 + size
        if end + 4 > len(data) or not kind.isalpha():
            return False
        if zlib.crc32(data[pos + 4:end]) != int.from_bytes(data[end:end + 4], "big"):
            return False
        if header is None:
            if kind != b"IHDR" or size != 13:
                return False
            header = struct.unpack_from(">IIBBBBB", data, pos + 8)
        elif kind == b"PLTE":
            if palette or started or header[3] in (0, 4) or not 0 < size <= 768 or size % 3:
                return False
            # shortcut: a palette with gaps is refused, because a pixel could ask for a colour that is not there.
            # Read the pixels instead when a provider that is used sends such pictures.
            if header[3] == 3 and size // 3 != 1 << header[2]:
                return False
            palette = True
        elif kind == b"IDAT":
            if ended or (header[3] == 3 and not palette):
                return False
            started = True
            compressed.extend(data[pos + 8:end])
        elif kind == b"IEND":
            return size == 0 and end + 4 == len(data) and started and _whole_rows(header, compressed)
        elif kind[:1].isupper():
            return False  # unknown critical chunk or duplicate header
        elif started:
            ended = True
        pos = end + 4
    return False
