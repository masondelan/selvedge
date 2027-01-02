"""Opt-in experimental Explorer export; no automatic snapshot creation.

Only caller-provided, detached snapshots are read. Export is deliberately
restricted to an existing private POSIX directory outside the selected
repository. Same-user processes and the directory owner must be trusted. Mode bits
are not a complete ACL audit; path rechecks detect observed changes but
cannot guarantee against a concurrent owner moving a directory after them.
No path is removed on error: a partially created output is truncated by
descriptor if possible, rather than unlinking a name that could be replaced.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .explorer_render import MAX_HTML_BYTES, ExplorerRenderError, render_explorer_html
from .explorer_snapshot import ExplorerError, read_explorer_snapshot


class ExplorerExportError(ValueError):
    """Stable, content-free export failure."""

    def __init__(self, code: str, message: str, *, incomplete: bool = False):
        super().__init__(message)
        self.code = code
        self.incomplete = incomplete


def _supported() -> bool:
    return (
        os.name == "posix"
        and all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_EXCL"))
        and os.open in os.supports_dir_fd
        and os.stat in os.supports_dir_fd
        and os.stat in os.supports_follow_symlinks
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod")
        and hasattr(os, "ftruncate")
    )


def _absolute(raw: str) -> Path:
    if (not isinstance(raw, str) or not raw.startswith("/") or "\x00" in raw
            or (raw != "/" and any(part in ("", ".", "..") for part in raw[1:].split("/")))):
        raise ExplorerExportError("unsafe_path", "Use an absolute local path without traversal.")
    return Path(raw)


def _inode(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


@contextmanager
def _walk(path: Path, *, forbid: tuple[int, int] | None = None,
          trusted: bool = False) -> Iterator[int]:
    """Walk every component without following symlinks, validating ancestry."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    uid = os.geteuid()
    fd = os.open("/", flags)
    try:
        for component in ("", *path.parts[1:]):
            if component:
                child = os.open(component, flags, dir_fd=fd)
                os.close(fd)
                fd = child
            info = os.fstat(fd)
            if forbid == _inode(info):
                raise ExplorerExportError("output_in_repo", "Choose an output outside the selected repository.")
            if trusted:
                # A root/user-owned sticky ancestor (e.g. /tmp) is okay;
                # the selected leaf directory itself must be private.
                writable = bool(info.st_mode & (stat.S_IWGRP | stat.S_IWOTH))
                if info.st_uid not in (0, uid) or (writable and not info.st_mode & stat.S_ISVTX):
                    raise ExplorerExportError("unsafe_output_parent", "Choose a trusted private output directory.")
        yield fd
    finally:
        os.close(fd)


def _private_parent(fd: int) -> tuple[int, int]:
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ExplorerExportError("unsafe_output_parent", "Output directory must be owned by you with mode 0700.")
    return _inode(info)


def _absent(parent: int, name: str) -> None:
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise ExplorerExportError("output_exists", "Output already exists; choose a new filename.")


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        count = os.write(fd, view)
        if count <= 0:
            raise OSError("no write progress")
        view = view[count:]


def _write_private(parent: int, path: Path, data: bytes, *, root: Path,
                   repo_id: tuple[int, int], parent_id: tuple[int, int]) -> None:
    """Write only a new private file, never delete or overwrite a pathname."""
    try:
        fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=parent)
    except FileExistsError:
        raise ExplorerExportError("output_exists", "Output already exists; choose a new filename.") from None
    except OSError:
        raise ExplorerExportError("unsafe_output", "Could not create the selected private output.") from None
    try:
        os.fchmod(fd, 0o600)
        _write_all(fd, data)
        os.fsync(fd)
        # A directory can be renamed after the pre-write rewalk. Check
        # the actual named path again after fsync while our fd is still open.
        with _walk(root) as final_repo:
            if _inode(os.fstat(final_repo)) != repo_id:
                raise OSError("repository changed")
            with _walk(path.parent, forbid=repo_id, trusted=True) as final_parent:
                if (_private_parent(final_parent) != parent_id
                        or _private_parent(parent) != parent_id):
                    raise OSError("output directory changed")
                opened = os.fstat(fd)
                current = os.stat(path.name, dir_fd=final_parent, follow_symlinks=False)
                if (_inode(opened) != _inode(current) or opened.st_nlink != 1
                        or not stat.S_ISREG(opened.st_mode) or opened.st_size != len(data)
                        or opened.st_uid != os.geteuid()
                        or stat.S_IMODE(opened.st_mode) != 0o600):
                    raise OSError("output changed")
    except (OSError, ExplorerExportError):
        # Never unlink an output name based on an earlier stat: a same-user
        # process can replace it. Truncate only the descriptor we created.
        # The operation reports failure even if cleanup succeeds.
        try:
            os.ftruncate(fd, 0)
        except OSError:
            pass
        raise ExplorerExportError(
            "output_write_failed",
            "Output was not completed; a private incomplete file may remain. No pathname was deleted.",
            incomplete=True,
        ) from None
    finally:
        try:
            os.close(fd)
        except OSError:
            raise ExplorerExportError(
                "output_write_failed",
                "Output close failed; a private incomplete file may remain. No pathname was deleted.",
                incomplete=True,
            ) from None


def export_explorer(*, repo: str, snapshot: str, project: str, closed_snapshot: bool,
                    output: str, entities: tuple[str, ...] = (), limit: int = 100) -> dict:
    """Project and render before creating one explicit private HTML file."""
    if not _supported():
        raise ExplorerExportError("unsupported_host", "Safe POSIX export is unavailable.")
    if not closed_snapshot:
        raise ExplorerExportError("snapshot_required", "Confirm a detached, quiesced standalone snapshot.")
    root, source, destination = (_absolute(raw) for raw in (repo, snapshot, output))
    if destination == Path("/") or destination.suffix.lower() != ".html":
        raise ExplorerExportError("unsafe_output", "Select a new absolute HTML output file.")
    # Fast lexical rejection and descriptor identity checks (case aliases,
    # volume aliases) are both required. No resolve() or cwd inference.
    if destination == root or root in destination.parents:
        raise ExplorerExportError("output_in_repo", "Choose an output outside the selected repository.")
    try:
        with _walk(root) as repo_fd:
            repo_id = _inode(os.fstat(repo_fd))
            with _walk(destination.parent, forbid=repo_id, trusted=True) as parent:
                parent_id = _private_parent(parent)
                _absent(parent, destination.name)
                projection = read_explorer_snapshot(
                    snapshot=source, project=project, closed_snapshot=True, repo=root,
                    entities=entities, limit=limit,
                )
                try:
                    data = render_explorer_html(projection)
                except ExplorerRenderError:
                    raise ExplorerExportError("render_error", "Could not render the bounded projection.") from None
                if not data or len(data) > MAX_HTML_BYTES:
                    raise ExplorerExportError("render_error", "HTML exceeds its output budget.")
                # Rewalk before writing. Parent/ancestry must still match the
                # originally opened directory and still be outside the repo.
                with _walk(root) as rechecked_repo:
                    if _inode(os.fstat(rechecked_repo)) != repo_id:
                        raise ExplorerExportError("source_changed", "Selected repository path changed.")
                with _walk(destination.parent, forbid=repo_id, trusted=True) as rechecked_parent:
                    if _private_parent(rechecked_parent) != parent_id or _private_parent(parent) != parent_id:
                        raise ExplorerExportError("output_changed", "Selected output directory changed.")
                    _write_private(rechecked_parent, destination, data, root=root,
                                   repo_id=repo_id, parent_id=parent_id)
    except ExplorerError:
        raise
    except OSError:
        raise ExplorerExportError("unsafe_path", "Cannot safely open the explicit repository or output directory.") from None
    return {
        "format": "selvedge.explorer-export/0",
        "state": projection["state"],
        "project": project,
        "total_matching": projection["total_matching"],
        "shown": projection["shown"],
        "omitted_by_limit": projection["omitted_by_limit"],
        "omitted_by_budget": projection["omitted_by_budget"],
        "recorded_evidence_shown": projection["recorded_evidence_shown"],
        "output": output,
        "bytes_written": len(data),
        "mode": "0600",
        "snapshot_capture_time": "unknown",
        "repository_provenance": "unverified",
        "decision_chain": "not_checked",
    }
