"""A small on-disk counter stored under the ComfyUI output directory."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

from comfy_utility_nodes.errors import UtilityNodeError
from comfy_utility_nodes.files import directory_lock, ensure_directory, resolve_under, retry_transient_io
from comfy_utility_nodes.filenames import reject_unsafe_fragment, safe_relative_path, sanitize_component


class CounterError(UtilityNodeError):
    """The counter file could not be read or advanced."""


def counter_relative(subfolder: str, name: str) -> str:
    reject_unsafe_fragment(subfolder, "subfolder")
    reject_unsafe_fragment(name, "name")
    if name.strip() == "":
        raise CounterError("counter name is empty")
    if "/" in name.replace("\\", "/"):
        raise CounterError("counter name must be a single name, not a path")
    folder = safe_relative_path(subfolder)
    return f"{folder}/{sanitize_component(name)}.json"


def allocate_counter(
    root: Path,
    subfolder: str,
    name: str,
    *,
    start: int,
    step: int,
    mode: str,
    padding: int,
) -> tuple[int, str, str]:
    """Return `(value, padded, relative_path)`.

    `start` is used only when the counter file does not exist yet, and when
    mode is `reset`. Later increments continue from the stored value.
    """
    if mode not in {"increment", "read", "reset"}:
        raise CounterError("mode must be increment, read, or reset")
    if isinstance(start, bool) or not isinstance(start, int) or start < 0:
        raise CounterError("start must be a non-negative integer")
    if isinstance(step, bool) or not isinstance(step, int) or step < 1:
        raise CounterError("step must be an integer of at least 1")
    if isinstance(padding, bool) or not isinstance(padding, int) or not 1 <= padding <= 10:
        raise CounterError("padding must be from 1 to 10")

    relative = counter_relative(subfolder, name)
    path = resolve_under(root, relative)
    ensure_directory(path.parent)
    with directory_lock(path.with_name(path.name + ".lock")):
        stored = _read_value(path)
        if mode == "read":
            value = start if stored is None else stored
        elif mode == "reset":
            value = start
        else:
            value = start if stored is None else stored
        padded = _pad(value, padding)
        if mode == "reset":
            _write_value(path, value)
        elif mode == "increment":
            _write_value(path, value + step)
    return value, padded, relative


def _read_value(path: Path) -> int | None:
    def load() -> str | None:
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    text = retry_transient_io(load)
    if text is None:
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CounterError("counter file is not valid JSON; reset it or choose a new name") from exc
    if not isinstance(data, dict) or "value" not in data:
        raise CounterError("counter file is missing a value")
    value = data["value"]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CounterError("counter file has a value that is not a non-negative integer")
    return value


def _write_value(path: Path, value: int) -> None:
    payload = json.dumps({"version": 1, "value": value}, indent=2) + "\n"

    def attempt() -> None:
        # Unique name: threads share a pid, and a failed replace must not reuse
        # a partial another attempt still has open.
        temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.partial")
        try:
            temporary.write_text(payload, encoding="utf-8", newline="\n")
            os.replace(temporary, path)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    retry_transient_io(attempt)


def _pad(value: int, padding: int) -> str:
    if len(str(value)) > padding:
        raise CounterError(f"counter value {value} does not fit in {padding} digits")
    return f"{value:0{padding}d}"
