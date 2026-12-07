"""Filesystem helpers. Writes stay under the ComfyUI output directory."""

from __future__ import annotations

import os
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from comfy_utility_nodes.errors import UtilityNodeError
from comfy_utility_nodes.filenames import (
    PathSafetyError,
    safe_relative_path,
    with_numeric_suffix,
)

# Leave room for a typical output prefix on Windows without relying on long paths.
_MAX_ABSOLUTE = 240
_SUFFIX_LIMIT = 10000


class FileExistsConflict(UtilityNodeError):
    """A destination already exists. Nothing is overwritten."""

    def __init__(self, relative: str):
        self.relative = relative
        super().__init__(
            f"refusing to overwrite {relative}. "
            "Use a different name, advance the counter, or choose unique_suffix."
        )


@dataclass(frozen=True)
class PlannedWrite:
    relative: str
    destination: Path
    skip: bool = False


def default_output_directory() -> Path:
    """ComfyUI's output directory. Fails clearly when ComfyUI is not running."""
    try:
        import folder_paths
    except ImportError as exc:
        raise UtilityNodeError(
            "ComfyUI output directory is not available. Run this node inside ComfyUI."
        ) from exc
    return Path(folder_paths.get_output_directory())


def resolve_under(root: Path, relative: str) -> Path:
    """Absolute path for a relative name, or an error if it escapes `root`."""
    safe = safe_relative_path(relative)
    root_resolved = root.resolve()
    candidate = root_resolved.joinpath(*safe.split("/"))
    # Resolve existing parents so a symlink cannot point outside the output tree.
    candidate_resolved = candidate.resolve()
    if not _is_within(root_resolved, candidate_resolved):
        raise PathSafetyError("path escapes the output directory")
    if len(str(candidate_resolved)) > _MAX_ABSOLUTE:
        raise PathSafetyError(
            "resolved path is too long for a portable Windows save; shorten the template"
        )
    return candidate_resolved


def plan_outputs(root: Path, relatives: list[str], policy: str) -> list[PlannedWrite]:
    """Choose destinations before any image is written."""
    if policy not in {"fail", "unique_suffix", "skip"}:
        raise UtilityNodeError(f"unsupported on_exists value {policy!r}")
    if len(relatives) != len(set(relatives)):
        raise UtilityNodeError(
            "two outputs share the same filename. Add {batch} or {counter} to the template."
        )
    planned: list[PlannedWrite] = []
    taken: set[str] = set()
    for relative in relatives:
        candidate = relative
        number = 2
        while True:
            destination = resolve_under(root, candidate)
            blocked = candidate in taken or destination.exists()
            if not blocked:
                taken.add(candidate)
                planned.append(PlannedWrite(candidate, destination, skip=False))
                break
            if policy == "fail":
                raise FileExistsConflict(candidate)
            if policy == "skip":
                # Skip only an existing file. A clash inside this batch is a template bug.
                if candidate in taken:
                    raise UtilityNodeError(
                        "two outputs share the same filename. Add {batch} or {counter} to the template."
                    )
                taken.add(candidate)
                planned.append(PlannedWrite(candidate, destination, skip=True))
                break
            candidate = with_numeric_suffix(relative, number)
            number += 1
            if number > _SUFFIX_LIMIT:
                raise FileExistsConflict(relative)
    return planned


def publish_new_file(root: Path, destination: Path, relative: str, write) -> None:
    """Write to a temp file, then link it into place. Existing files stay put."""
    root_resolved = root.resolve()
    parent = destination.parent.resolve()
    if not _is_within(root_resolved, parent):
        raise PathSafetyError("refusing to create a folder outside the output directory")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = temporary_path(root)
    try:
        write(temporary)
        if not temporary.is_file():
            raise UtilityNodeError("the writer did not create a file")
        _fsync(temporary)
        _commit_exclusive(temporary, destination, relative)
    finally:
        temporary.unlink(missing_ok=True)


def remove_created(paths: list[Path]) -> None:
    """Delete files this call created after a later file failed."""
    for path in reversed(paths):
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            continue


def temporary_path(root: Path) -> Path:
    folder = root.resolve() / "comfy_utility_nodes" / "tmp"
    folder.mkdir(parents=True, exist_ok=True)
    if not _is_within(root.resolve(), folder):
        raise PathSafetyError("temporary folder escapes the output directory")
    return folder / f"{os.getpid()}-{uuid.uuid4().hex}.partial"


@contextmanager
def directory_lock(lock_dir: Path, *, timeout: float = 5.0, stale_after: float = 30.0):
    """A mkdir lock that works on Windows, macOS, and Linux."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            lock_dir.mkdir()
            break
        except FileExistsError:
            if _lock_is_stale(lock_dir, stale_after):
                try:
                    lock_dir.rmdir()
                except OSError:
                    pass
                continue
            if time.monotonic() >= deadline:
                raise UtilityNodeError(
                    f"timed out waiting for {lock_dir.name}; another save may still be writing"
                ) from None
            time.sleep(0.02)
    try:
        yield
    finally:
        try:
            lock_dir.rmdir()
        except OSError:
            pass


def _commit_exclusive(temporary: Path, destination: Path, relative: str) -> None:
    try:
        os.link(temporary, destination)
        return
    except FileExistsError:
        raise FileExistsConflict(relative) from None
    except OSError:
        pass
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    try:
        descriptor = os.open(destination, flags, 0o644)
    except FileExistsError:
        raise FileExistsConflict(relative) from None
    try:
        with os.fdopen(descriptor, "wb") as handle:
            with temporary.open("rb") as source:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        destination.unlink(missing_ok=True)
        raise


def _fsync(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _lock_is_stale(lock_dir: Path, stale_after: float) -> bool:
    try:
        age = time.time() - lock_dir.stat().st_mtime
    except FileNotFoundError:
        return False
    return age > stale_after


def _is_within(root: Path, candidate: Path) -> bool:
    try:
        candidate.relative_to(root)
    except ValueError:
        return False
    return True
