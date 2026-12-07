"""JSON, text, and CSV metadata next to rendered files."""

from __future__ import annotations

import csv
import json
import math
from datetime import datetime
from pathlib import Path

from comfy_utility_nodes import __version__
from comfy_utility_nodes.errors import UtilityNodeError
from comfy_utility_nodes.files import directory_lock, plan_outputs, publish_new_file, remove_created
from comfy_utility_nodes.filenames import format_timestamp, reject_unsafe_fragment, safe_relative_path

CSV_COLUMNS = (
    "timestamp",
    "file",
    "project",
    "shot",
    "seed",
    "steps",
    "cfg",
    "sampler",
    "model",
    "width",
    "height",
    "prompt",
    "negative",
)

RECORD_KEYS = (
    "generator",
    "generator_version",
    "timestamp",
    "file",
    "project",
    "shot",
    "prompt",
    "negative",
    "seed",
    "steps",
    "cfg",
    "sampler",
    "model",
    "width",
    "height",
)


class SidecarError(UtilityNodeError):
    """Metadata could not be written."""


def build_record(
    *,
    file: str,
    prompt: str,
    negative: str,
    seed: int,
    steps: int,
    cfg: float,
    sampler: str,
    model: str,
    width: int,
    height: int,
    timestamp: str,
    project: str = "",
    shot: str = "",
) -> dict:
    """One render, in a stable field order. `file` is relative to the output directory."""
    record = {
        "generator": "comfy-utility-nodes",
        "generator_version": __version__,
        "timestamp": timestamp,
        "file": safe_relative_path(file),
        "project": _text(project, "project"),
        "shot": _text(shot, "shot"),
        "prompt": _text(prompt, "prompt"),
        "negative": _text(negative, "negative"),
        "seed": _non_negative_int(seed, "seed"),
        "steps": _non_negative_int(steps, "steps"),
        "cfg": _cfg(cfg),
        "sampler": _text(sampler, "sampler"),
        "model": _text(model, "model"),
        "width": _positive_int(width, "width"),
        "height": _positive_int(height, "height"),
    }
    if tuple(record) != RECORD_KEYS:
        raise SidecarError("metadata record fields are out of order")
    return record


def record_to_text(record: dict) -> str:
    """One field per line. Line breaks inside a value are escaped."""
    lines = [
        f"timestamp: {_one_line(record['timestamp'])}",
        f"file: {_one_line(record['file'])}",
        f"project: {_one_line(record['project'])}",
        f"shot: {_one_line(record['shot'])}",
        f"prompt: {_one_line(record['prompt'])}",
        f"negative: {_one_line(record['negative'])}",
        f"seed: {record['seed']}",
        f"steps: {record['steps']}",
        f"cfg: {record['cfg']}",
        f"sampler: {_one_line(record['sampler'])}",
        f"model: {_one_line(record['model'])}",
        f"resolution: {record['width']}x{record['height']}",
        f"generator: {record['generator']} {record['generator_version']}",
    ]
    return "\n".join(lines) + "\n"


def record_to_json(record: dict) -> str:
    return json.dumps(record, indent=2, ensure_ascii=False) + "\n"


def write_sidecars(
    root: Path,
    records: list[dict],
    *,
    write_txt: bool,
    csv_relative: str | None,
    on_exists: str,
    now: datetime | None = None,
) -> dict[str, list[str] | str]:
    """Write JSON (and optional text) beside each file, then append the CSV log.

    `now` is accepted so callers can show they used one clock for the whole run.
    Timestamps already live on the records.
    """
    del now  # records carry the timestamp; the argument documents the shared clock
    if not records:
        raise SidecarError("no files to describe")
    if on_exists not in {"fail", "unique_suffix"}:
        raise SidecarError("sidecar on_exists must be fail or unique_suffix")

    json_rels = [_json_relative(record["file"]) for record in records]
    txt_rels = [_txt_relative(record["file"]) for record in records] if write_txt else []
    planned_json = plan_outputs(root, json_rels, on_exists)
    planned_txt = plan_outputs(root, txt_rels, on_exists) if write_txt else []

    created: list[Path] = []
    try:
        for planned, record in zip(planned_json, records, strict=True):
            payload = record_to_json(record)
            publish_new_file(
                root,
                planned.destination,
                planned.relative,
                lambda path, payload=payload: path.write_text(payload, encoding="utf-8", newline="\n"),
            )
            created.append(planned.destination)
        if write_txt:
            for planned, record in zip(planned_txt, records, strict=True):
                payload = record_to_text(record)
                publish_new_file(
                    root,
                    planned.destination,
                    planned.relative,
                    lambda path, payload=payload: path.write_text(payload, encoding="utf-8", newline="\n"),
                )
                created.append(planned.destination)
        csv_written = ""
        if csv_relative:
            csv_written = append_csv(root, csv_relative, records)
    except Exception:
        remove_created(created)
        raise

    return {
        "json_paths": [item.relative for item in planned_json],
        "txt_paths": [item.relative for item in planned_txt],
        "csv_path": csv_written,
    }


def append_csv(root: Path, csv_relative: str, records: list[dict]) -> str:
    """Append rows. The header is written once and must match if the file exists."""
    reject_unsafe_fragment(csv_relative, "csv_path")
    relative = safe_relative_path(csv_relative)
    if not relative.endswith(".csv"):
        relative = f"{relative}.csv"
    destination = _destination(root, relative)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with directory_lock(destination.with_name(destination.name + ".lock")):
        new_file = not destination.exists() or destination.stat().st_size == 0
        if not new_file:
            with destination.open("r", encoding="utf-8", newline="") as handle:
                header = handle.readline().rstrip("\r\n")
            expected = ",".join(CSV_COLUMNS)
            if header != expected:
                raise SidecarError(
                    "csv log header does not match this pack; choose a new csv path"
                )
        with destination.open("a", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            if new_file:
                writer.writerow(CSV_COLUMNS)
            for record in records:
                writer.writerow([_csv_cell(record[column]) for column in CSV_COLUMNS])
            handle.flush()
    return relative


def _json_relative(image_relative: str) -> str:
    path = _image_path(image_relative)
    return str(path.with_suffix(".json"))


def _txt_relative(image_relative: str) -> str:
    path = _image_path(image_relative)
    return str(path.with_suffix(".txt"))


def _image_path(image_relative: str):
    from pathlib import PurePosixPath

    return PurePosixPath(safe_relative_path(image_relative))


def _destination(root: Path, relative: str) -> Path:
    from comfy_utility_nodes.files import resolve_under

    return resolve_under(root, relative)


def _text(value, label: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise SidecarError(f"{label} must be text")
    if len(value) > 1_000_000:
        raise SidecarError(f"{label} is too long")
    return value


def _non_negative_int(value, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SidecarError(f"{label} must be a non-negative integer")
    return value


def _positive_int(value, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise SidecarError(f"{label} must be a positive integer")
    return value


def _cfg(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SidecarError("cfg must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise SidecarError("cfg must be a finite number")
    return round(number, 6)


def _csv_cell(value) -> str:
    """Stop a spreadsheet treating a leading = + - or @ as a formula."""
    text = "" if value is None else str(value)
    if text.startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _one_line(value: str) -> str:
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
    )


def timestamp_for(now: datetime) -> str:
    return format_timestamp(now)
