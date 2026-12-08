"""Convert ComfyUI image batches and write PNG or 16-bit TIFF.

NumPy and Pillow are imported only when a save runs. ComfyUI already
installs both. The TIFF writer itself is stdlib so the file layout can be
tested without Pillow.
"""

from __future__ import annotations

import struct
from pathlib import Path

from comfy_utility_nodes.errors import UtilityNodeError

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_MAX_BATCH = 100_000


def iter_batch(images):
    shape = getattr(images, "shape", None)
    if shape is None or len(shape) != 4:
        raise UtilityNodeError("expected a ComfyUI IMAGE batch shaped BHWC")
    count = int(shape[0])
    if count < 1:
        raise UtilityNodeError("image batch is empty")
    if count > _MAX_BATCH:
        raise UtilityNodeError(f"batch of {count} images is above the { _MAX_BATCH } frame limit")
    for index in range(count):
        yield images[index]


def image_shape(image) -> tuple[int, int, int]:
    """Return width, height, channels for one HWC image."""
    shape = getattr(image, "shape", None)
    if shape is None or len(shape) not in (2, 3):
        raise UtilityNodeError("expected an image shaped HWC")
    if len(shape) == 2:
        height, width, channels = int(shape[0]), int(shape[1]), 1
    else:
        height, width, channels = int(shape[0]), int(shape[1]), int(shape[2])
    if width < 1 or height < 1:
        raise UtilityNodeError("image is empty")
    if channels not in (1, 3, 4):
        raise UtilityNodeError(f"expected 1, 3, or 4 channels, got {channels}")
    return width, height, channels


def encode_image(image, bit_depth: int) -> tuple[bytes, int, int, int]:
    """Quantise a 0–1 image. Values outside 0–1 are clipped. Non-finite values raise."""
    array = _as_array(image)
    numpy = _numpy()
    if array.ndim == 2:
        array = array[:, :, numpy.newaxis]
    if array.ndim != 3:
        raise UtilityNodeError("expected an image shaped HWC")
    height, width, channels = (int(array.shape[0]), int(array.shape[1]), int(array.shape[2]))
    if width < 1 or height < 1:
        raise UtilityNodeError("image is empty")
    if bit_depth == 8:
        if channels not in (1, 3, 4):
            raise UtilityNodeError(f"PNG supports 1, 3, or 4 channels, got {channels}")
        scale = 255.0
        maximum = 255
        dtype = numpy.uint8
    elif bit_depth == 16:
        if channels not in (3, 4):
            raise UtilityNodeError("16-bit TIFF supports RGB or RGBA images")
        scale = 65535.0
        maximum = 65535
        dtype = numpy.dtype("<u2")
    else:
        raise UtilityNodeError("bit depth must be 8 or 16")
    samples = numpy.asarray(array, dtype=numpy.float64)
    if not numpy.isfinite(samples).all():
        raise UtilityNodeError("image contains a non-finite value")
    quantised = numpy.floor(samples * scale + 0.5)
    quantised = numpy.clip(quantised, 0, maximum).astype(dtype, copy=False)
    raw = numpy.ascontiguousarray(quantised).tobytes()
    return raw, width, height, channels


def write_image(path: Path, raw: bytes, width: int, height: int, channels: int, kind: str, metadata: dict | None) -> None:
    if kind == "png":
        write_png(path, raw, width, height, channels, metadata)
        return
    if kind == "tiff16":
        write_tiff16(path, raw, width, height, channels)
        return
    raise UtilityNodeError(f"unsupported image kind {kind}")


def write_png(path: Path, raw: bytes, width: int, height: int, channels: int, metadata: dict | None) -> None:
    try:
        from PIL import Image
        from PIL.PngImagePlugin import PngInfo
    except ImportError as exc:
        raise UtilityNodeError("Pillow is required to save PNG files. ComfyUI installs it with the app.") from exc
    mode = {1: "L", 3: "RGB", 4: "RGBA"}.get(channels)
    if mode is None:
        raise UtilityNodeError(f"PNG supports 1, 3, or 4 channels, got {channels}")
    expected = width * height * channels
    if len(raw) != expected:
        raise UtilityNodeError("PNG byte count does not match the image size")
    image = Image.frombytes(mode, (width, height), raw)
    info = None
    if metadata:
        info = PngInfo()
        for key, value in metadata.items():
            info.add_text(str(key), str(value))
    image.save(path, format="PNG", compress_level=4, pnginfo=info)


def write_tiff16(path: Path, raw: bytes, width: int, height: int, channels: int) -> None:
    """Uncompressed little-endian 16-bit RGB or RGBA TIFF, one strip."""
    if channels not in (3, 4):
        raise UtilityNodeError("16-bit TIFF supports RGB or RGBA images")
    if width < 1 or height < 1:
        raise UtilityNodeError("image is empty")
    if width > 2**32 - 1 or height > 2**32 - 1:
        raise UtilityNodeError("image dimensions do not fit in a TIFF")
    expected = width * height * channels * 2
    if len(raw) != expected:
        raise UtilityNodeError("TIFF byte count does not match the image size")
    if expected > 2**32 - 1:
        raise UtilityNodeError("image is too large for a single-strip TIFF")
    path.write_bytes(tiff16_bytes(raw, width, height, channels))


def tiff16_bytes(raw: bytes, width: int, height: int, channels: int) -> bytes:
    bits = struct.pack("<" + "H" * channels, *([16] * channels))
    sample_format = struct.pack("<" + "H" * channels, *([1] * channels))
    bits_offset = 8
    format_offset = _align(bits_offset + len(bits), 2)
    image_offset = _align(format_offset + len(sample_format), 4)
    ifd_offset = _align(image_offset + len(raw), 2)

    entries: list[tuple[int, int, int, int]] = [
        (256, 4, 1, width),
        (257, 4, 1, height),
        (258, 3, channels, bits_offset),
        (259, 3, 1, 1),
        (262, 3, 1, 2),
        (273, 4, 1, image_offset),
        (274, 3, 1, 1),
        (277, 3, 1, channels),
        (278, 4, 1, height),
        (279, 4, 1, len(raw)),
        (284, 3, 1, 1),
    ]
    if channels == 4:
        entries.append((338, 3, 1, 2))
    entries.append((339, 3, channels, format_offset))
    entries.sort(key=lambda item: item[0])

    ifd = struct.pack("<H", len(entries))
    for tag, kind, count, value in entries:
        ifd += struct.pack("<HHII", tag, kind, count, value)
    ifd += struct.pack("<I", 0)

    blob = bytearray(ifd_offset + len(ifd))
    blob[0:2] = b"II"
    blob[2:4] = struct.pack("<H", 42)
    blob[4:8] = struct.pack("<I", ifd_offset)
    blob[bits_offset : bits_offset + len(bits)] = bits
    blob[format_offset : format_offset + len(sample_format)] = sample_format
    blob[image_offset : image_offset + len(raw)] = raw
    blob[ifd_offset : ifd_offset + len(ifd)] = ifd
    return bytes(blob)


def read_tiff_size(data: bytes) -> tuple[int, int]:
    if len(data) < 8:
        raise UtilityNodeError("file is not a TIFF")
    if data[:2] == b"II":
        endian = "<"
    elif data[:2] == b"MM":
        endian = ">"
    else:
        raise UtilityNodeError("file is not a TIFF")
    magic = struct.unpack(endian + "H", data[2:4])[0]
    if magic != 42:
        raise UtilityNodeError("BigTIFF is not read by this pack")
    offset = struct.unpack(endian + "I", data[4:8])[0]
    count = struct.unpack(endian + "H", data[offset : offset + 2])[0]
    width = height = None
    entry = offset + 2
    for _ in range(count):
        tag, kind, _count, value = struct.unpack(endian + "HHII", data[entry : entry + 12])
        if tag == 256:
            width = _tiff_value(kind, value, endian)
        elif tag == 257:
            height = _tiff_value(kind, value, endian)
        entry += 12
    if not width or not height:
        raise UtilityNodeError("TIFF is missing a width or height")
    return width, height


def read_png_size(data: bytes) -> tuple[int, int]:
    if len(data) < 24 or data[:8] != _PNG_SIGNATURE or data[12:16] != b"IHDR":
        raise UtilityNodeError("file is not a PNG")
    width, height = struct.unpack(">II", data[16:24])
    if width < 1 or height < 1:
        raise UtilityNodeError("PNG dimensions are empty")
    return width, height


def read_image_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    if data.startswith(_PNG_SIGNATURE):
        return read_png_size(data)
    if data[:2] in {b"II", b"MM"}:
        return read_tiff_size(data)
    raise UtilityNodeError(
        "could not read the image size; set width and height on the sidecar node"
    )


def _tiff_value(kind: int, value: int, endian: str) -> int:
    if kind == 3:
        if endian == "<":
            return value & 0xFFFF
        return (value >> 16) & 0xFFFF
    return value


def _align(value: int, boundary: int) -> int:
    return (value + boundary - 1) & ~(boundary - 1)


def _numpy():
    try:
        import numpy as np
    except ImportError as exc:
        raise UtilityNodeError("NumPy is required to save images. ComfyUI installs it with the app.") from exc
    return np


def _as_array(image):
    numpy = _numpy()
    if hasattr(image, "detach"):
        image = image.detach()
    if hasattr(image, "cpu"):
        image = image.cpu()
    if hasattr(image, "numpy"):
        image = image.numpy()
    return numpy.asarray(image)
