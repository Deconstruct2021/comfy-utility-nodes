"""Zero-padded image-sequence names that an NLE can import as one clip."""

from __future__ import annotations

from pathlib import Path

from comfy_utility_nodes.errors import UtilityNodeError
from comfy_utility_nodes.files import FileExistsConflict, PlannedWrite, plan_outputs, resolve_under
from comfy_utility_nodes.filenames import safe_relative_path, sanitize_component


class SequenceError(UtilityNodeError):
    """The sequence settings would not import as one clip."""


def build_frame_name(
    prefix: str,
    frame: int,
    padding: int,
    extension: str,
    separator: str = "_",
) -> str:
    """`plate_000001.png`. The number width never grows silently."""
    if separator not in {"_", "."}:
        raise SequenceError("separator must be '_' or '.'")
    if not isinstance(frame, int) or isinstance(frame, bool) or frame < 0:
        raise SequenceError("frame must be a non-negative integer")
    if not isinstance(padding, int) or isinstance(padding, bool) or not 1 <= padding <= 10:
        raise SequenceError("padding must be from 1 to 10")
    limit = 10**padding - 1
    if frame > limit:
        raise SequenceError(f"frame {frame} does not fit in {padding} digits")
    ext = extension.lstrip(".").lower()
    if ext not in {"png", "tiff"}:
        raise SequenceError("extension must be png or tiff")
    safe = sanitize_component(prefix)
    return f"{safe}{separator}{frame:0{padding}d}.{ext}"


def plan_sequence(
    root: Path,
    folder: str,
    prefix: str,
    start: int,
    count: int,
    padding: int,
    extension: str,
    separator: str,
    policy: str,
) -> list[PlannedWrite]:
    """Plan every frame first. A conflict writes nothing."""
    if policy not in {"fail", "unique_suffix"}:
        raise SequenceError("image sequences accept on_exists fail or unique_suffix")
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        raise SequenceError("a sequence needs at least one frame")
    if not isinstance(start, int) or isinstance(start, bool) or start < 0:
        raise SequenceError("start frame cannot be negative")
    last = start + count - 1
    # build_frame_name checks the width; calling it on the last frame fails first.
    build_frame_name(prefix, last, padding, extension, separator)
    folder_rel = safe_relative_path(folder)
    stem = sanitize_component(prefix)
    number = 2
    while True:
        relatives = [
            f"{folder_rel}/{build_frame_name(stem, start + index, padding, extension, separator)}"
            for index in range(count)
        ]
        if not any(resolve_under(root, relative).exists() for relative in relatives):
            return plan_outputs(root, relatives, "fail")
        if policy == "fail":
            existing = next(
                relative
                for relative in relatives
                if resolve_under(root, relative).exists()
            )
            raise FileExistsConflict(existing)
        stem = f"{sanitize_component(prefix)}_{number}"
        number += 1
        if number > 10000:
            raise FileExistsConflict(relatives[0])
