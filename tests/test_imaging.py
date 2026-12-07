"""8-bit and 16-bit encoding, plus the stdlib TIFF layout."""

import struct

import pytest

np = pytest.importorskip("numpy")

from comfy_utility_nodes.errors import UtilityNodeError
from comfy_utility_nodes.imaging import (
    encode_image,
    read_png_size,
    read_tiff_size,
    tiff16_bytes,
    write_png,
    write_tiff16,
)


def test_quantise_and_clip():
    image = np.array([[[0.0, 0.5, 1.0]]], dtype=np.float64)
    raw, width, height, channels = encode_image(image, 8)
    assert (width, height, channels) == (1, 1, 3)
    assert raw == bytes([0, 128, 255])

    raw16, _, _, _ = encode_image(image, 16)
    assert struct.unpack("<HHH", raw16) == (0, 32768, 65535)

    clipped = np.array([[[-0.25, 1.5, 0.5]]], dtype=np.float64)
    raw, _, _, _ = encode_image(clipped, 8)
    assert raw[0] == 0
    assert raw[1] == 255

    with pytest.raises(UtilityNodeError, match="non-finite"):
        encode_image(np.array([[[np.nan, 0.0, 0.0]]]), 8)
    with pytest.raises(UtilityNodeError, match="16-bit"):
        encode_image(np.zeros((2, 2), dtype=np.float32), 16)


def test_tiff16_round_trip(tmp_path):
    raw = struct.pack("<HHH", 0, 32768, 65535)
    data = tiff16_bytes(raw, 1, 1, 3)
    assert data[:2] == b"II"
    assert read_tiff_size(data) == (1, 1)
    assert _strip(data, 1, 1, 3) == raw

    path = tmp_path / "frame.tiff"
    rgba = struct.pack("<HHHH", 1, 2, 3, 4)
    write_tiff16(path, rgba, 1, 1, 4)
    stored = path.read_bytes()
    assert read_tiff_size(stored) == (1, 1)
    assert _strip(stored, 1, 1, 4) == rgba
    assert _tag(stored, 338) == 2


def test_png_round_trip(tmp_path):
    pytest.importorskip("PIL")
    from PIL import Image

    image = np.zeros((2, 3, 3), dtype=np.float32)
    image[0, 0] = (1, 0, 0)
    raw, width, height, channels = encode_image(image, 8)
    path = tmp_path / "frame.png"
    write_png(path, raw, width, height, channels, {"note": "metadata"})
    assert read_png_size(path.read_bytes()) == (3, 2)
    with Image.open(path) as opened:
        assert opened.size == (3, 2)
        assert opened.getpixel((0, 0)) == (255, 0, 0)
        assert opened.info["note"] == "metadata"


def _strip(data: bytes, width: int, height: int, channels: int) -> bytes:
    offset = _tag(data, 273)
    count = _tag(data, 279)
    assert count == width * height * channels * 2
    return data[offset : offset + count]


def _tag(data: bytes, wanted: int) -> int:
    offset = struct.unpack("<I", data[4:8])[0]
    count = struct.unpack("<H", data[offset : offset + 2])[0]
    entry = offset + 2
    for _ in range(count):
        tag, kind, _count, value = struct.unpack("<HHII", data[entry : entry + 12])
        if tag == wanted:
            if kind == 3:
                return value & 0xFFFF
            return value
        entry += 12
    raise AssertionError(f"missing tiff tag {wanted}")
