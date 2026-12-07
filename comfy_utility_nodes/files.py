"""Filesystem helpers. Writes stay under the ComfyUI output directory."""

from __future__ import annotations

import os
import stat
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
    """Absolute path for a relative name, or an error if it escapes `root`.

    Directories and symlinks are resolved so a link cannot leave the output
    tree. A regular file is kept as parent-plus-name. Resolving that file on
    Windows opens it, which races with ``os.replace`` and can disagree with
    the parent about ``\\\\?\\`` or 8.3 prefixes.
    """
    safe = safe_relative_path(relative)
    root_resolved = _normalize(retry_transient_io(lambda: root.resolve()))
    current = root_resolved
    parts = safe.split("/")
    for part in parts:
        current = _anchor(current / part, root_resolved)
    if len(str(current)) > _MAX_ABSOLUTE:
        raise PathSafetyError(
            "resolved path is too long for a portable Windows save; shorten the template"
        )
    return current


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
    root_resolved = _normalize(root.resolve())
    parent = _normalize(destination.parent.resolve())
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
    root_resolved = _normalize(root.resolve())
    folder = root_resolved / "comfy_utility_nodes" / "tmp"
    folder.mkdir(parents=True, exist_ok=True)
    # Resolve after create so a symlinked comfy_utility_nodes directory is visible.
    resolved = _normalize(folder.resolve())
    if not _is_within(root_resolved, resolved):
        try:
            resolved.rmdir()
        except OSError:
            pass
        raise PathSafetyError("temporary folder escapes the output directory")
    return resolved / f"{os.getpid()}-{uuid.uuid4().hex}.partial"


def ensure_directory(path: Path) -> None:
    """Create a directory, retrying the Windows access-denied race."""

    def attempt() -> None:
        path.mkdir(parents=True, exist_ok=True)

    retry_transient_io(attempt)


@contextmanager
def directory_lock(lock_dir: Path, *, timeout: float = 5.0, stale_after: float = 30.0):
    """A mkdir lock that works on Windows, macOS, and Linux.

    Windows can return access denied, not "already exists", when one thread
    creates the lock directory while another is still deleting it.
    """
    deadline = time.monotonic() + timeout
    while True:
        held = False
        try:
            lock_dir.mkdir()
            break
        except FileExistsError:
            held = True
        except OSError as exc:
            if not is_sharing_error(exc):
                raise
            held = True
        if held:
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
    # Windows rejects os.fsync on a handle opened read-only (EBADF, errno 9).
    flags = os.O_RDWR
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    descriptor = os.open(path, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def is_sharing_error(exc: BaseException) -> bool:
    """True for Windows sharing violations and other transient permission errors."""
    if not isinstance(exc, OSError):
        return False
    winerror = getattr(exc, "winerror", None)
    # 5 access denied, 32 sharing violation, 33 lock violation.
    if winerror in {5, 32, 33}:
        return True
    return isinstance(exc, PermissionError) or exc.errno in {1, 13, 16}


def retry_transient_io(action, *, attempts: int = 40, delay: float = 0.01):
    """Retry `action` when the OS reports a sharing or permission clash."""
    last: OSError | None = None
    for _ in range(attempts):
        try:
            return action()
        except OSError as exc:
            if not is_sharing_error(exc):
                raise
            last = exc
            time.sleep(delay)
    raise UtilityNodeError("the file was busy; try again") from last


def _lock_is_stale(lock_dir: Path, stale_after: float) -> bool:
    try:
        age = time.time() - lock_dir.stat().st_mtime
    except FileNotFoundError:
        return False
    except OSError as exc:
        if is_sharing_error(exc):
            return False
        raise
    return age > stale_after


def _anchor(path: Path, root_resolved: Path) -> Path:
    def attempt() -> Path:
        try:
            info = path.lstat()
        except FileNotFoundError:
            return _lexical_inside(path, root_resolved)
        try:
            link = path.is_symlink()
        except FileNotFoundError:
            return _lexical_inside(path, root_resolved)
        if stat.S_ISLNK(info.st_mode) or link or stat.S_ISDIR(info.st_mode):
            return _resolved_inside(path, root_resolved)
        # Regular file, including one another thread is replacing. Do not
        # resolve() it: that opens the file and the containment check then
        # compares two different Windows path spellings.
        return _lexical_inside(path, root_resolved)

    return retry_transient_io(attempt)


def _lexical_inside(path: Path, root_resolved: Path) -> Path:
    if not _is_within(root_resolved, path):
        raise PathSafetyError("path escapes the output directory")
    return path


def _resolved_inside(path: Path, root_resolved: Path) -> Path:
    try:
        resolved = path.resolve()
    except FileNotFoundError:
        return _lexical_inside(path, root_resolved)
    resolved = _normalize(resolved)
    if not _is_within(root_resolved, resolved):
        raise PathSafetyError("path escapes the output directory")
    return resolved


def _normalize(path: Path) -> Path:
    """One spelling for containment checks, including Windows ``\\\\?\\`` paths."""
    text = os.path.abspath(os.fspath(path))
    if os.name == "nt":
        if text.startswith("\\\\?\\UNC\\"):
            text = "\\\\" + text[len("\\\\?\\UNC\\") :]
        elif text.startswith("\\\\?\\"):
            text = text[4:]
        text = os.path.normcase(text)
    return Path(text)


def _is_within(root: Path, candidate: Path) -> bool:
    root_text = os.fspath(_normalize(root))
    candidate_text = os.fspath(_normalize(candidate))
    try:
        Path(candidate_text).relative_to(root_text)
    except ValueError:
        return False
    return True
