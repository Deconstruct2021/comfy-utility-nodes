"""Sequence names keep a fixed width and do not write a partial range."""

from pathlib import Path

import pytest

from comfy_utility_nodes.files import FileExistsConflict
from comfy_utility_nodes.sequence import SequenceError, build_frame_name, plan_sequence


def test_frame_names():
    assert build_frame_name("plate", 1, 6, "png") == "plate_000001.png"
    assert build_frame_name("plate", 1001, 6, "tiff", ".") == "plate.001001.tiff"
    assert build_frame_name("plate", 0, 4, "png") == "plate_0000.png"
    assert build_frame_name("CON", 1, 6, "png", ".") == "_CON.000001.png"
    assert build_frame_name("NUL", 1, 6, "png") == "_NUL_000001.png"


def test_frame_name_rejects_overflow_and_bad_settings():
    with pytest.raises(SequenceError, match="does not fit"):
        build_frame_name("plate", 10000, 4, "png")
    with pytest.raises(SequenceError):
        build_frame_name("plate", -1, 4, "png")
    with pytest.raises(SequenceError):
        build_frame_name("plate", 1, 0, "png")
    with pytest.raises(SequenceError):
        build_frame_name("plate", 1, 6, "exr")
    with pytest.raises(SequenceError):
        build_frame_name("plate", 1, 6, "png", "-")


def test_plan_sequence_paths(tmp_path: Path):
    planned = plan_sequence(tmp_path, "project/shot", "plate", 1, 3, 6, "png", "_", "fail")
    assert [item.relative for item in planned] == [
        "project/shot/plate_000001.png",
        "project/shot/plate_000002.png",
        "project/shot/plate_000003.png",
    ]
    assert all(item.skip is False for item in planned)


def test_plan_sequence_writes_nothing_when_any_frame_exists(tmp_path: Path):
    existing = tmp_path / "project" / "shot"
    existing.mkdir(parents=True)
    (existing / "plate_000002.png").write_bytes(b"keep")
    with pytest.raises(FileExistsConflict) as raised:
        plan_sequence(tmp_path, "project/shot", "plate", 1, 3, 6, "png", "_", "fail")
    assert "plate_000002.png" in str(raised.value)
    assert not (existing / "plate_000001.png").exists()
    assert (existing / "plate_000002.png").read_bytes() == b"keep"


def test_plan_sequence_suffix_keeps_padding_aligned(tmp_path: Path):
    folder = tmp_path / "project" / "shot"
    folder.mkdir(parents=True)
    (folder / "plate_000001.png").write_bytes(b"keep")
    planned = plan_sequence(tmp_path, "project/shot", "plate", 1, 2, 6, "png", "_", "unique_suffix")
    assert [item.relative for item in planned] == [
        "project/shot/plate_2_000001.png",
        "project/shot/plate_2_000002.png",
    ]


def test_last_frame_must_fit_before_any_plan(tmp_path: Path):
    with pytest.raises(SequenceError, match="does not fit"):
        plan_sequence(tmp_path, "project/shot", "plate", 9999, 2, 4, "png", "_", "fail")
    assert not (tmp_path / "project").exists()
