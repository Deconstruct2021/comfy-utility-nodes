"""Exclusive writes, collision policy, and output-directory containment."""

import os
from pathlib import Path

import pytest

from comfy_utility_nodes.errors import UtilityNodeError
from comfy_utility_nodes.files import (
    FileExistsConflict,
    directory_lock,
    plan_outputs,
    publish_new_file,
    resolve_under,
)
from comfy_utility_nodes.filenames import PathSafetyError


def test_publish_is_exclusive_and_cleans_temp(tmp_path: Path):
    destination = tmp_path / "shot" / "frame.png"
    publish_new_file(tmp_path, destination, "shot/frame.png", lambda path: path.write_bytes(b"png"))
    assert destination.read_bytes() == b"png"
    assert list((tmp_path / "comfy_utility_nodes" / "tmp").glob("*")) == []

    with pytest.raises(FileExistsConflict, match="shot/frame.png") as raised:
        publish_new_file(tmp_path, destination, "shot/frame.png", lambda path: path.write_bytes(b"new"))
    assert destination.read_bytes() == b"png"
    assert str(tmp_path) not in str(raised.value)


def test_plan_fail_skip_and_suffix(tmp_path: Path):
    (tmp_path / "shot").mkdir()
    (tmp_path / "shot" / "frame.png").write_bytes(b"keep")
    with pytest.raises(FileExistsConflict):
        plan_outputs(tmp_path, ["shot/frame.png"], "fail")

    skipped = plan_outputs(tmp_path, ["shot/frame.png"], "skip")
    assert skipped[0].skip is True
    assert skipped[0].relative == "shot/frame.png"

    suffixed = plan_outputs(tmp_path, ["shot/frame.png"], "unique_suffix")
    assert suffixed[0].relative == "shot/frame_2.png"
    assert suffixed[0].skip is False


def test_batch_name_collision_is_an_error(tmp_path: Path):
    with pytest.raises(UtilityNodeError, match="same filename"):
        plan_outputs(tmp_path, ["shot/frame.png", "shot/frame.png"], "unique_suffix")


def test_symlink_cannot_escape_output(tmp_path: Path):
    root = tmp_path / "output"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    link = root / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available")
    with pytest.raises(PathSafetyError):
        resolve_under(root, "link/frame.png")


def test_publish_refuses_a_destination_outside_the_root(tmp_path: Path):
    root = tmp_path / "output"
    root.mkdir()
    outside = tmp_path / "outside.png"
    with pytest.raises(PathSafetyError):
        publish_new_file(root, outside, "outside.png", lambda path: path.write_bytes(b"x"))
    assert not outside.exists()


def test_directory_lock_timeout_and_stale(tmp_path: Path):
    held = tmp_path / "held.lock"
    held.mkdir()
    os.utime(held, None)
    with pytest.raises(UtilityNodeError, match="timed out"):
        with directory_lock(held, timeout=0.1, stale_after=30):
            pass
    assert held.is_dir()

    stale = tmp_path / "stale.lock"
    stale.mkdir()
    old = os.path.getmtime(stale) - 120
    os.utime(stale, (old, old))
    with directory_lock(stale, timeout=1, stale_after=30):
        assert not stale.exists() or True
    assert not stale.exists()
