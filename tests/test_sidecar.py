"""Sidecar JSON, text, and CSV. These tests do not import ComfyUI."""

import csv
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from comfy_utility_nodes.files import FileExistsConflict
from comfy_utility_nodes.sidecar import (
    CSV_COLUMNS,
    RECORD_KEYS,
    SidecarError,
    build_record,
    record_to_text,
    write_sidecars,
)

NOW = datetime(2026, 12, 7, 20, 15, 0, tzinfo=timezone.utc)


def _record(**overrides):
    fields = {
        "file": "project/shot/2026-12-07_shot_0001.png",
        "prompt": "prompt text",
        "negative": "negative text",
        "seed": 7,
        "steps": 20,
        "cfg": 7.5,
        "sampler": "sampler",
        "model": "model-name",
        "width": 1280,
        "height": 720,
        "timestamp": "2026-12-07T20:15:00+00:00",
        "project": "project",
        "shot": "shot",
    }
    fields.update(overrides)
    return build_record(**fields)


def test_record_fields_and_text():
    record = _record(prompt="line one\nline two", cfg=7)
    assert tuple(record) == RECORD_KEYS
    assert record["generator"] == "comfy-utility-nodes"
    assert record["cfg"] == 7
    text = record_to_text(record)
    assert "resolution: 1280x720" in text
    assert "prompt: line one\\nline two" in text
    assert text.endswith("\n")


def test_json_and_text_do_not_overwrite(tmp_path: Path):
    image = tmp_path / "project" / "shot"
    image.mkdir(parents=True)
    (image / "frame.png").write_bytes(b"png")
    record = _record(file="project/shot/frame.png")
    written = write_sidecars(tmp_path, [record], write_txt=True, csv_relative=None, on_exists="fail", now=NOW)
    json_path = tmp_path / written["json_paths"][0]
    original = json_path.read_text(encoding="utf-8")
    payload = json.loads(original)
    assert payload["seed"] == 7
    assert payload["timestamp"] == "2026-12-07T20:15:00+00:00"
    assert "\n" in original and "\r" not in original

    with pytest.raises(FileExistsConflict):
        write_sidecars(tmp_path, [record], write_txt=True, csv_relative=None, on_exists="fail", now=NOW)
    assert json_path.read_text(encoding="utf-8") == original

    second = write_sidecars(
        tmp_path, [record], write_txt=False, csv_relative=None, on_exists="unique_suffix", now=NOW
    )
    assert second["json_paths"] == ["project/shot/frame_2.json"]
    assert (tmp_path / "project/shot/frame_2.json").is_file()


def test_csv_appends_quoted_rows_and_rejects_a_foreign_header(tmp_path: Path):
    image = tmp_path / "shot"
    image.mkdir()
    (image / "frame.png").write_bytes(b"png")
    first = _record(file="shot/frame.png", prompt='say "hello", friend\nnext')
    second = _record(file="shot/frame.png", seed=8, prompt="café")
    # The second image path is the same file; JSON would collide, so this test
    # writes the CSV by calling write_sidecars once per distinct sidecar name.
    write_sidecars(
        tmp_path,
        [first],
        write_txt=False,
        csv_relative="logs/renders.csv",
        on_exists="fail",
        now=NOW,
    )
    write_sidecars(
        tmp_path,
        [second],
        write_txt=False,
        csv_relative="logs/renders",
        on_exists="unique_suffix",
        now=NOW,
    )
    log = tmp_path / "logs" / "renders.csv"
    with log.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    assert rows[0] == list(CSV_COLUMNS)
    assert len(rows) == 3
    assert rows[1][CSV_COLUMNS.index("prompt")] == 'say "hello", friend\nnext'
    assert rows[2][CSV_COLUMNS.index("prompt")] == "café"
    assert rows[2][CSV_COLUMNS.index("seed")] == "8"
    assert b"\r\n" not in log.read_bytes()

    foreign = tmp_path / "logs" / "other.csv"
    foreign.write_text("something,else\n", encoding="utf-8")
    before = foreign.read_bytes()
    with pytest.raises(SidecarError, match="header"):
        write_sidecars(
            tmp_path,
            [first],
            write_txt=False,
            csv_relative="logs/other.csv",
            on_exists="unique_suffix",
            now=NOW,
        )
    assert foreign.read_bytes() == before
    assert (tmp_path / "shot" / "frame.json").is_file()
    assert not (tmp_path / "shot" / "frame_3.json").exists()


def test_csv_prefixes_formula_cells(tmp_path: Path):
    image = tmp_path / "shot"
    image.mkdir()
    (image / "frame.png").write_bytes(b"png")
    record = _record(file="shot/frame.png", prompt="=cmd", negative="+plus", sampler="-sub", model="@name")
    write_sidecars(tmp_path, [record], write_txt=False, csv_relative="logs/renders.csv", on_exists="fail", now=NOW)
    with (tmp_path / "logs" / "renders.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    assert rows[1][CSV_COLUMNS.index("prompt")] == "'=cmd"
    assert rows[1][CSV_COLUMNS.index("negative")] == "'+plus"
    assert rows[1][CSV_COLUMNS.index("sampler")] == "'-sub"
    assert rows[1][CSV_COLUMNS.index("model")] == "'@name"
    assert rows[0][0] == "timestamp"


def test_type_checks():
    with pytest.raises(SidecarError):
        _record(seed=-1)
    with pytest.raises(SidecarError):
        _record(width=0)
    with pytest.raises(SidecarError):
        _record(cfg=float("nan"))
