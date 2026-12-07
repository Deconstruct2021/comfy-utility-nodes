"""Filename templates and Windows-safe relative paths.

Every operating system gets the same sanitising, so a folder made on macOS or
Linux still imports on Windows. Paths stay relative to the ComfyUI output
directory. This module does not touch the filesystem.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from pathlib import PurePosixPath

from comfy_utility_nodes.errors import UtilityNodeError

MAX_COMPONENT = 120
MAX_RELATIVE = 180

# Device names are reserved on Windows with or without an extension.
# Superscript ¹²³ are included because Windows maps them onto 123.
_RESERVED = re.compile(
    r"^(CON|PRN|AUX|NUL|COM(?:[1-9]|[¹²³])|LPT(?:[1-9]|[¹²³]))(\..*)?$",
    re.IGNORECASE,
)
_TOKEN = re.compile(
    r"\{\{|\}\}|\{([A-Za-z_][A-Za-z0-9_]*)(?::([0-9]{1,2}))?\}|[{}]"
)
_TIME_TOKENS = re.compile(
    r"\{(date|time|year|month|day|hour|minute|second)(?::[0-9]{1,2})?\}"
)
_DRIVE = re.compile(r"^[A-Za-z]:")
_INVALID = re.compile(r'[<>:"/\\|?*]')
_KNOWN_EXTENSIONS = {".png", ".tif", ".tiff", ".jpg", ".jpeg", ".webp"}


class TemplateError(UtilityNodeError):
    """The filename template cannot be rendered."""


class PathSafetyError(UtilityNodeError):
    """The path would leave the output directory or break on Windows."""


def local_now() -> datetime:
    """Local time with its UTC offset, so tests can replace this clock."""
    return datetime.now().astimezone()


def format_timestamp(now: datetime) -> str:
    """ISO-8601 local time to the second, with a numeric offset."""
    _require_aware(now)
    return now.isoformat(timespec="seconds")


def time_tokens_present(template: str) -> bool:
    return isinstance(template, str) and _TIME_TOKENS.search(template) is not None


def format_template(template: str, values: dict | None = None, *, now: datetime) -> str:
    """Replace `{name}` and `{name:04}` tokens. Unknown tokens raise."""
    if not isinstance(template, str) or template.strip() == "":
        raise TemplateError("filename template is empty")
    _require_aware(now)
    scope = {**_automatic_tokens(now), **_clean_values(values or {})}
    parts: list[str] = []
    cursor = 0
    for match in _TOKEN.finditer(template):
        parts.append(template[cursor : match.start()])
        cursor = match.end()
        token = match.group(0)
        if token == "{{":
            parts.append("{")
            continue
        if token == "}}":
            parts.append("}")
            continue
        if token in {"{", "}"}:
            raise TemplateError("template has an unmatched brace; escape braces as {{ and }}")
        name = match.group(1)
        width = match.group(2)
        if name not in scope:
            raise TemplateError(f"unknown or missing token {{{name}}}")
        parts.append(_format_value(scope[name], width, name))
    parts.append(template[cursor:])
    return "".join(parts)


def sanitize_component(name: str) -> str:
    """One path segment that is legal on Windows, macOS, and Linux."""
    text = unicodedata.normalize("NFC", str(name))
    cleaned = []
    for char in text:
        category = unicodedata.category(char)
        if category == "Cf":
            continue
        if category == "Cc" or _INVALID.match(char):
            cleaned.append("_")
        else:
            cleaned.append(char)
    text = "".join(cleaned).strip(" .")
    if _RESERVED.match(text):
        text = f"_{text}"
    if text in {"", ".", ".."}:
        text = "untitled"
    if len(text) > MAX_COMPONENT:
        text = text[:MAX_COMPONENT].rstrip(" .")
        if _RESERVED.match(text) or text == "":
            text = "untitled"
    return text


def safe_relative_path(formatted: str) -> str:
    """Turn rendered text into a relative POSIX path under the output folder."""
    if not isinstance(formatted, str) or "\x00" in formatted:
        raise PathSafetyError("path contains a null character")
    raw = formatted.replace("\\", "/")
    if _DRIVE.match(raw):
        raise PathSafetyError("drive paths are not allowed; files stay in the output directory")
    parts: list[str] = []
    for part in raw.split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            raise PathSafetyError("parent segments are not allowed")
        if _DRIVE.match(part):
            raise PathSafetyError("drive paths are not allowed; files stay in the output directory")
        parts.append(sanitize_component(part))
    if not parts:
        raise PathSafetyError("path is empty")
    relative = "/".join(parts)
    if len(relative) > MAX_RELATIVE:
        raise PathSafetyError("relative path is too long for a portable filename")
    return _guard_reserved_name(relative)


def ensure_extension(relative: str, extension: str) -> str:
    """Append the chosen extension. A matching trailing extension is kept once."""
    ext = extension.lstrip(".").lower()
    if ext not in {"png", "tiff"}:
        raise TemplateError("extension must be png or tiff")
    path = PurePosixPath(relative)
    suffix = path.suffix.lower()
    if path.name in {"", ".", ".."}:
        raise TemplateError("filename is empty")
    if suffix in _KNOWN_EXTENSIONS:
        result = str(path.with_suffix(f".{ext}"))
    elif relative.endswith(f".{ext}"):
        result = relative
    else:
        result = f"{relative}.{ext}"
    # The extension can be what makes the basename reserved (COM1.png).
    return _guard_reserved_name(result)


def render_relative(
    template: str,
    values: dict | None = None,
    *,
    now: datetime,
    extension: str | None = None,
) -> str:
    """Render a template and return a safe relative path."""
    reject_unsafe_fragment(template, "template")
    for key, value in (values or {}).items():
        if isinstance(value, str):
            reject_unsafe_fragment(value, key)
    rendered = format_template(template, values, now=now)
    relative = safe_relative_path(rendered)
    if extension is not None:
        relative = ensure_extension(relative, extension)
    return relative


def render_component(template: str, values: dict | None = None, *, now: datetime) -> str:
    """Render a template that must stay a single path segment."""
    relative = render_relative(template, values, now=now)
    if "/" in relative:
        raise TemplateError("this name must be a single file name; put folders in the folder template")
    return relative


def with_numeric_suffix(relative: str, number: int) -> str:
    path = PurePosixPath(relative)
    if number < 2:
        raise TemplateError("numeric suffix starts at 2")
    return str(path.with_name(f"{path.stem}_{number}{path.suffix}"))


def reject_unsafe_fragment(text: str, label: str) -> None:
    """Reject absolute paths and `..` before a template is rendered."""
    if not isinstance(text, str):
        raise PathSafetyError(f"{label} must be text")
    if "\x00" in text:
        raise PathSafetyError(f"{label} contains a null character")
    if text == "":
        return
    if text.startswith("\\\\") or text.startswith("//"):
        raise PathSafetyError(f"{label} must stay inside the output directory")
    slashed = text.replace("\\", "/")
    if slashed.startswith("/"):
        raise PathSafetyError(f"{label} must stay inside the output directory")
    if _DRIVE.match(text) or _DRIVE.match(slashed):
        raise PathSafetyError(f"{label} must stay inside the output directory")
    for part in slashed.split("/"):
        if part == "..":
            raise PathSafetyError(f"{label} cannot contain ..")


def _automatic_tokens(now: datetime) -> dict[str, str]:
    # `now` is already in the zone the caller wants. local_now() passes local time.
    return {
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H%M%S"),
        "year": f"{now.year:04d}",
        "month": f"{now.month:02d}",
        "day": f"{now.day:02d}",
        "hour": f"{now.hour:02d}",
        "minute": f"{now.minute:02d}",
        "second": f"{now.second:02d}",
    }


def _clean_values(values: dict) -> dict:
    cleaned = {}
    for key, value in values.items():
        if value is None:
            continue
        if not isinstance(key, str) or not key.isidentifier():
            raise TemplateError(f"invalid token name {key!r}")
        cleaned[key] = value
    return cleaned


def _format_value(value, width: str | None, name: str) -> str:
    if isinstance(value, bool) or value is None:
        raise TemplateError(f"{{{name}}} has no value")
    if width is None:
        if isinstance(value, float):
            if value != value or value in {float("inf"), float("-inf")}:
                raise TemplateError(f"{{{name}}} is not a finite number")
            return format(round(value, 6), "g")
        return str(value)
    pad = int(width)
    if pad < 1:
        raise TemplateError("pad width must be at least 1")
    number = _integer(value, name)
    if number < 0:
        raise TemplateError(f"{{{name}}} cannot be a negative padded number")
    if len(str(number)) > pad:
        raise TemplateError(f"{{{name}}} value {number} does not fit in {pad} digits")
    return f"{number:0{pad}d}"


def _integer(value, name: str) -> int:
    if isinstance(value, bool):
        raise TemplateError(f"{{{name}}} is not an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
        return int(value)
    raise TemplateError(f"{{{name}}} is not an integer and cannot be padded")


def _guard_reserved_name(relative: str) -> str:
    path = PurePosixPath(relative)
    if _RESERVED.match(path.name):
        return str(path.with_name(f"_{path.name}"))
    return relative


def _require_aware(now: datetime) -> None:
    if now.tzinfo is None or now.tzinfo.utcoffset(now) is None:
        raise TemplateError("clock value must include a timezone")
