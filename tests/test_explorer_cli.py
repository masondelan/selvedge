"""Offline CLI onboarding controls for the experimental Explorer."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from selvedge import explorer_export as exporter
from selvedge import explorer_snapshot as explorer
from selvedge.cli import cli
from selvedge.models import ChangeEvent
from selvedge.storage import SelvedgeStorage

_PATHS = exporter._supported()
_PROJECTION = _PATHS and callable(getattr(sqlite3.Connection, "deserialize", None))
requires_paths = pytest.mark.skipif(not _PATHS, reason="prototype requires POSIX no-follow")
requires_projection = pytest.mark.skipif(not _PROJECTION, reason="prototype requires SQLite deserialize")


def _tree(directory):
    return {
        str(path.relative_to(directory)): (
            hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "directory"
        )
        for path in sorted(directory.rglob("*"))
        if not path.is_symlink()
    }


@pytest.fixture
def selected(tmp_path, monkeypatch, request):
    root = tmp_path.resolve()
    repo = root / "selected"
    repo.mkdir()
    (repo / ".selvedge").mkdir()
    (repo / ".selvedge" / "selvedge.db").write_bytes(b"LIVE_TRAP_NOT_SQLITE")
    snapshot = root / "closed.sqlite"
    storage = SelvedgeStorage(snapshot)
    storage.log_event_batch([
        ChangeEvent(id="r1", timestamp="2026-12-01T00:01:00Z", project="P",
                    entity_path="app.token", change_type="reject", reasoning="Scoped rejection."),
        ChangeEvent(id="foreign-id", timestamp="2026-12-01T00:02:00Z", project="OTHER",
                    entity_path="app.token", change_type="reject", reasoning="FOREIGN_SENTINEL"),
        ChangeEvent(id="empty-id", timestamp="2026-12-01T00:03:00Z", project="",
                    entity_path="app.token", change_type="reject", reasoning="Literal unlabeled decision."),
    ] + [
        ChangeEvent(id=f"dense-{i}", timestamp="2026-12-01T00:00:00Z", project="P",
                    entity_path="app.extra", change_type="reject", reasoning="Dense fixture.")
        for i in range(getattr(request, "param", 0))
    ])
    with closing(sqlite3.connect(snapshot)) as conn:
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    output_dir = root / "private"
    output_dir.mkdir(mode=0o700)
    output_dir.chmod(0o700)
    output = output_dir / "explorer.html"
    home = root / "home"
    (home / ".selvedge").mkdir(parents=True)
    (home / ".selvedge" / "selvedge.db").write_bytes(b"HOME_TRAP")
    (root / ".selvedge").mkdir()
    (root / ".selvedge" / "selvedge.db").write_bytes(b"ANCESTOR_TRAP")
    ambient = root / "ambient.db"
    ambient.write_bytes(b"ENV_TRAP")
    monkeypatch.chdir(repo)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SELVEDGE_DB", str(ambient))
    monkeypatch.setenv("SELVEDGE_TELEMETRY", "1")
    monkeypatch.setattr("selvedge.cli._start_background_tasks", lambda: pytest.fail("background task"))
    monkeypatch.setattr("selvedge.cli.get_db_path", lambda: pytest.fail("ambient DB resolution"))
    monkeypatch.setattr("selvedge.backup.create_backup", lambda *_a, **_kw: pytest.fail("automatic backup"))
    monkeypatch.setattr("socket.socket", lambda *_a, **_kw: pytest.fail("network socket"))
    # Only in-memory SQLite is allowed during the actual user CLI invocation.
    original_connect = sqlite3.connect

    def memory_only(database, *args, **kwargs):
        assert database == ":memory:"
        return original_connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", memory_only)
    return root, repo, snapshot, output


def _args(repo, snapshot, output, project="P", closed=True):
    return [
        "explorer-export", "--repo", str(repo), "--snapshot", str(snapshot),
        "--project", project, "--output", str(output), "--json",
    ] + (["--closed-snapshot"] if closed else [])


def _call(repo, snapshot, output, project="P", closed=True):
    return CliRunner().invoke(cli, _args(repo, snapshot, output, project, closed))


def _expect(result, code, status):
    assert result.exit_code == status, (result.output, result.exception)
    receipt = json.loads(result.output)
    assert receipt["code"] == code
    assert receipt["status"] == "error"
    assert "FOREIGN_SENTINEL" not in result.output
    return receipt


@requires_projection
@pytest.mark.parametrize(("project", "reason", "forbidden"), [
    ("P", "Scoped rejection.", "Literal unlabeled decision."),
    ("", "Literal unlabeled decision.", "Scoped rejection."),
])
def test_cli_scoped_private_export(selected, project, reason, forbidden):
    root, repo, snapshot, output = selected
    before = _tree(root)
    result = _call(repo, snapshot, output, project)
    assert result.exit_code == 0, (result.output, result.exception)
    receipt = json.loads(result.output)
    assert receipt["format"] == "selvedge.explorer-export/0"
    assert receipt["project"] == project
    assert receipt["state"] == "matched"
    assert receipt["shown"] == receipt["total_matching"] == 1
    assert receipt["bytes_written"] == output.stat().st_size
    assert receipt["snapshot_capture_time"] == "unknown"
    assert receipt["repository_provenance"] == "unverified"
    assert receipt["decision_chain"] == "not_checked"
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    html = output.read_text()
    assert reason in html
    for token in ("FOREIGN_SENTINEL", "foreign-id", forbidden, str(root)):
        assert token not in html
    assert "Missing history is not approval" in html
    after = _tree(root)
    assert after.pop(str(output.relative_to(root)))
    assert after == before


@requires_projection
@pytest.mark.parametrize("selected", [200], indirect=True)
def test_cli_read_work_limit_has_actionable_safe_message(selected, monkeypatch):
    root, repo, snapshot, output = selected
    before = _tree(root)
    # Force the real progress callback to interrupt this small fixture,
    # without relying on an exact SQLite-version-specific VM step count.
    monkeypatch.setattr(explorer, "MAX_SQL_STEPS", 0)
    result = _call(repo, snapshot, output)
    receipt = _expect(result, "snapshot_invalid", 5)
    assert receipt["message"] == (
        "Snapshot exceeded the read work limit. Try a smaller explicit entity "
        "selection or a smaller trusted closed snapshot; reducing the displayed "
        "row limit alone may not reduce read work."
    )
    assert receipt["incomplete_output_possible"] is False
    assert str(root) not in result.output
    assert _tree(root) == before
    # Human output gives the same recovery guidance, not SQLite internals.
    args = [arg for arg in _args(repo, snapshot, output) if arg != "--json"]
    human = CliRunner().invoke(cli, args)
    assert human.exit_code == 5
    assert receipt["message"] in human.output
    assert str(root) not in human.output
    assert _tree(root) == before


@requires_projection
def test_cli_unrelated_sqlite_interrupt_does_not_claim_our_work_limit(selected, monkeypatch):
    root, repo, snapshot, output = selected
    before = _tree(root)

    def interrupt(*_args, **_kwargs):
        # Do not infer our budget from arbitrary exception text or code.
        raise sqlite3.OperationalError("interrupted: PRIVATE_FIXTURE_DETAIL")

    monkeypatch.setattr(explorer, "_project", interrupt)
    result = _call(repo, snapshot, output)
    receipt = _expect(result, "snapshot_invalid", 5)
    assert receipt["message"] == "Snapshot is invalid or unsupported."
    assert receipt["incomplete_output_possible"] is False
    assert "PRIVATE_FIXTURE_DETAIL" not in result.output
    assert str(root) not in result.output
    assert _tree(root) == before


@requires_projection
def test_cli_fresh_python_process(selected):
    root, repo, snapshot, output = selected
    # Use the same entry point as the installed console script in a new
    # interpreter. The fixture's HOME and SELVEDGE_DB traps are inherited;
    # guard both background calls and sockets without disabling telemetry
    # or update checks through environment opt-outs.
    script = (
        "import importlib, socket; "
        "m=importlib.import_module('selvedge.cli'); "
        "defn='def forbidden(*a, **k): raise AssertionError(\\'unexpected side effect\\')'; "
        "exec(defn); m._start_background_tasks=forbidden; "
        "m.get_db_path=forbidden; socket.socket=forbidden; m.cli()"
    )
    before = _tree(root)
    proc = subprocess.run(
        [sys.executable, "-c", script, *_args(repo, snapshot, output)],
        cwd=repo, capture_output=True, text=True, check=False, timeout=30,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert json.loads(proc.stdout)["shown"] == 1
    after = _tree(root)
    assert after.pop(str(output.relative_to(root)))
    assert after == before


@requires_projection
def test_cli_valid_empty_and_filtered_empty(selected):
    _, repo, snapshot, output = selected
    result = _call(repo, snapshot, output, "NOT_RECORDED")
    assert result.exit_code == 0
    assert json.loads(result.output)["state"] == "empty"
    second = output.with_name("filtered.html")
    result = CliRunner().invoke(cli, _args(repo, snapshot, second) + ["--entity", "other"])
    assert result.exit_code == 0
    assert json.loads(result.output)["state"] == "filtered_empty"
    assert "Missing history is not approval" in second.read_text()


@requires_paths
def test_missing_required_flags_and_confirmation_do_not_write(selected):
    root, repo, snapshot, output = selected
    before = _tree(root)
    args = _args(repo, snapshot, output)
    for flag in ("--repo", "--snapshot", "--project", "--output"):
        index = args.index(flag)
        result = CliRunner().invoke(cli, args[:index] + args[index+2:])
        assert result.exit_code == 2
        assert "Missing option" in result.output
    _expect(_call(repo, snapshot, output, closed=False), "snapshot_required", 2)
    assert _tree(root) == before


@requires_paths
def test_unsupported_host_no_source_or_output(selected, monkeypatch):
    root, repo, snapshot, output = selected
    monkeypatch.setattr(exporter, "_supported", lambda: False)
    monkeypatch.setattr(exporter, "read_explorer_snapshot", lambda **_kw: pytest.fail("source read"))
    before = _tree(root)
    _expect(_call(repo, snapshot, output), "unsupported_host", 4)
    assert _tree(root) == before


@requires_paths
def test_unsupported_projection_no_output(selected, monkeypatch):
    root, repo, snapshot, output = selected
    monkeypatch.setattr(explorer, "_path_supported", lambda: False)
    before = _tree(root)
    _expect(_call(repo, snapshot, output), "unsupported_host", 4)
    assert _tree(root) == before


@requires_projection
def test_invalid_inputs_no_output(selected):
    root, repo, snapshot, output = selected
    before = _tree(root)
    _expect(_call(repo, root / "missing.sqlite", output), "snapshot_missing", 5)
    _expect(_call(repo, repo / ".selvedge" / "selvedge.db", output), "live_source", 3)
    assert _tree(root) == before
    link = root / "snapshot-link.sqlite"
    link.symlink_to(snapshot)
    _expect(_call(repo, link, output), "unsafe_path", 3)
    assert not output.exists()
    sidecar = Path(str(snapshot) + "-wal")
    sidecar.write_bytes(b"synthetic sidecar")
    before = _tree(root)
    _expect(_call(repo, snapshot, output), "snapshot_not_closed", 3)
    assert _tree(root) == before


@requires_paths
def test_unsafe_destination_preflight_no_projection(selected, monkeypatch):
    root, repo, snapshot, output = selected
    monkeypatch.setattr(exporter, "read_explorer_snapshot", lambda **_kw: pytest.fail("projection before path validation"))
    output.write_bytes(b"do not overwrite")
    _expect(_call(repo, snapshot, output), "output_exists", 3)
    symlink = output.with_name("link.html")
    symlink.symlink_to(output)
    _expect(_call(repo, snapshot, symlink), "output_exists", 3)
    linked_parent = root / "linked"
    linked_parent.symlink_to(output.parent, target_is_directory=True)
    _expect(_call(repo, snapshot, linked_parent / "new.html"), "unsafe_path", 3)
    _expect(_call(repo, snapshot, repo / "inside.html"), "output_in_repo", 3)
    _expect(_call(repo, snapshot, "relative.html"), "unsafe_path", 3)
    _expect(_call(repo, snapshot, f"{output.parent}/../outside.html"), "unsafe_path", 3)
    _expect(_call(repo, snapshot, root / "missing" / "new.html"), "unsafe_path", 3)
    output.parent.chmod(0o755)
    _expect(_call(repo, snapshot, output.with_name("new.html")), "unsafe_output_parent", 3)
    assert output.read_bytes() == b"do not overwrite"
    assert symlink.is_symlink()
    assert not (root / "outside.html").exists()
    assert not (repo / "inside.html").exists()
    assert not (root / "missing").exists()


@requires_projection
def test_render_failure_no_output(selected, monkeypatch):
    root, repo, snapshot, output = selected

    def fail(_projection):
        raise exporter.ExplorerRenderError("fixture")

    monkeypatch.setattr(exporter, "render_explorer_html", fail)
    before = _tree(root)
    _expect(_call(repo, snapshot, output), "render_error", 5)
    assert _tree(root) == before


@requires_projection
def test_partial_writer_handles_short_writes(selected, monkeypatch):
    _, repo, snapshot, output = selected
    real_write = os.write

    def short_write(fd, data):
        return real_write(fd, data[:min(100, len(data))])

    monkeypatch.setattr(os, "write", short_write)
    result = _call(repo, snapshot, output)
    assert result.exit_code == 0, (result.output, result.exception)
    assert output.read_bytes().endswith(b"</body></html>")
    assert json.loads(result.output)["bytes_written"] == output.stat().st_size


@requires_projection
@pytest.mark.parametrize("replace", [False, True])
def test_write_failure_never_unlinks_replacement(selected, monkeypatch, replace):
    _, repo, snapshot, output = selected
    renamed = output.with_name("renamed-private.html")

    def fail(fd, data):
        os.write(fd, data[:10])
        if replace:
            output.rename(renamed)
            output.write_bytes(b"UNRELATED_REPLACEMENT")
        raise OSError("private fixture failure")

    monkeypatch.setattr(exporter, "_write_all", fail)
    receipt = _expect(_call(repo, snapshot, output), "output_write_failed", 3)
    assert receipt["incomplete_output_possible"] is True
    if replace:
        assert output.read_bytes() == b"UNRELATED_REPLACEMENT"
        assert renamed.read_bytes() == b""
        assert stat.S_IMODE(renamed.stat().st_mode) == 0o600
    else:
        assert output.read_bytes() == b""
        assert stat.S_IMODE(output.stat().st_mode) == 0o600


@requires_projection
def test_observed_directory_rename_after_successful_write_is_failure(selected, monkeypatch):
    _, repo, snapshot, output = selected
    relocated = repo / "relocated"
    original_write = exporter._write_all

    def write_then_replace_parent(fd, data):
        original_write(fd, data)
        output.parent.rename(relocated)
        output.parent.mkdir(mode=0o700)
        output.parent.chmod(0o700)
        output.write_bytes(b"UNRELATED_REPLACEMENT")

    monkeypatch.setattr(exporter, "_write_all", write_then_replace_parent)
    receipt = _expect(_call(repo, snapshot, output), "output_write_failed", 3)
    assert receipt["incomplete_output_possible"] is True
    assert output.read_bytes() == b"UNRELATED_REPLACEMENT"
    stub = relocated / output.name
    assert stub.read_bytes() == b""
    assert stat.S_IMODE(stub.stat().st_mode) == 0o600


# The export filesystem contract is independent of SQLite deserialize.
# These controls use an explicit synthetic projection and fixed inert HTML
# on supported POSIX hosts (including 3.10); they do not exercise or imply
# snapshot or renderer compatibility. Real entrypoint tests above still
# require the real projection/renderer and keep their unsupported-host gate.
@pytest.fixture
def writer_only(selected, monkeypatch):
    _, repo, snapshot, output = selected
    projection = {
        "state": "matched",
        "shown": 1,
        "total_matching": 1,
        "omitted_by_limit": 0,
        "omitted_by_budget": 0,
        "recorded_evidence_shown": 1,
    }
    html = b"<!doctype html><html><body>writer control</body></html>"

    def project(**kwargs):
        assert kwargs["repo"] == repo
        assert kwargs["snapshot"] == snapshot
        assert kwargs["project"] == "P"
        assert kwargs["closed_snapshot"] is True
        return projection

    def render(value):
        assert value is projection
        return html

    monkeypatch.setattr(exporter, "read_explorer_snapshot", project)
    monkeypatch.setattr(exporter, "render_explorer_html", render)
    return repo, snapshot, output, html


@requires_paths
def test_writer_only_success_short_chunks(writer_only, monkeypatch):
    repo, snapshot, output, html = writer_only
    actual_write = os.write

    def chunk(fd, data):
        return actual_write(fd, data[:7])

    monkeypatch.setattr(os, "write", chunk)
    result = _call(repo, snapshot, output)
    assert result.exit_code == 0, (result.output, result.exception)
    assert output.read_bytes() == html
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert json.loads(result.output)["bytes_written"] == len(html)


@requires_paths
def test_writer_only_zero_progress(writer_only, monkeypatch):
    repo, snapshot, output, _ = writer_only
    monkeypatch.setattr(os, "write", lambda _fd, _data: 0)
    receipt = _expect(_call(repo, snapshot, output), "output_write_failed", 3)
    assert receipt["incomplete_output_possible"] is True
    assert output.read_bytes() == b""


@requires_paths
@pytest.mark.parametrize("change", ["leaf", "parent", "repo", "permissions"])
def test_writer_only_post_write_revalidation(writer_only, monkeypatch, change):
    repo, snapshot, output, _ = writer_only
    actual_write = exporter._write_all
    moved = None

    def write_then_change(fd, data):
        nonlocal moved
        actual_write(fd, data)
        if change == "leaf":
            moved = output.with_name("moved.html")
            output.rename(moved)
            output.write_bytes(b"UNRELATED")
        elif change == "parent":
            relocated = repo / "relocated"
            output.parent.rename(relocated)
            output.parent.mkdir(mode=0o700)
            output.parent.chmod(0o700)
            output.write_bytes(b"UNRELATED")
            moved = relocated / output.name
        elif change == "repo":
            repo.rename(repo.with_name("old-repo"))
            repo.mkdir()
            moved = output
        else:
            os.fchmod(fd, 0o400)
            moved = output

    monkeypatch.setattr(exporter, "_write_all", write_then_change)
    receipt = _expect(_call(repo, snapshot, output), "output_write_failed", 3)
    assert receipt["incomplete_output_possible"] is True
    assert moved is not None
    assert moved.read_bytes() == b""
    if change in ("leaf", "parent"):
        assert output.read_bytes() == b"UNRELATED"


@requires_paths
def test_writer_only_concurrent_no_clobber(writer_only, monkeypatch):
    repo, snapshot, output, html = writer_only

    def render(_projection):
        # A separate producer claims the name after preflight.
        output.write_bytes(b"UNRELATED")
        return html

    monkeypatch.setattr(exporter, "render_explorer_html", render)
    _expect(_call(repo, snapshot, output), "output_exists", 3)
    assert output.read_bytes() == b"UNRELATED"


@requires_paths
@pytest.mark.parametrize("mode", ["throw", "empty", "moved_repo", "moved_parent"])
def test_writer_only_pre_write_failure(writer_only, monkeypatch, mode):
    repo, snapshot, output, html = writer_only

    def render(_projection):
        if mode == "throw":
            raise exporter.ExplorerRenderError("test-only renderer")
        if mode == "empty":
            return b""
        if mode == "moved_repo":
            repo.rename(repo.with_name("previous"))
            repo.mkdir()
        else:
            output.parent.rename(output.parent.with_name("previous"))
            output.parent.mkdir(mode=0o700)
            output.parent.chmod(0o700)
        return html

    monkeypatch.setattr(exporter, "render_explorer_html", render)
    code, status = {
        "throw": ("render_error", 5),
        "empty": ("render_error", 5),
        "moved_repo": ("source_changed", 3),
        "moved_parent": ("output_changed", 3),
    }[mode]
    _expect(_call(repo, snapshot, output), code, status)
    assert not output.exists()


@requires_paths
def test_writer_only_unsafe_ancestor(writer_only):
    repo, snapshot, output, _ = writer_only
    ancestor = output.parent.parent / "shared"
    ancestor.mkdir(mode=0o777)
    ancestor.chmod(0o777)
    private = ancestor / "private"
    private.mkdir(mode=0o700)
    private.chmod(0o700)
    target = private / "export.html"
    _expect(_call(repo, snapshot, target), "unsafe_output_parent", 3)
    assert not target.exists()


def test_existing_status_still_uses_normal_background(tmp_path, monkeypatch):
    monkeypatch.setenv("SELVEDGE_DB", str(tmp_path / "ordinary.sqlite"))
    seen = []
    monkeypatch.setattr("selvedge.cli._start_background_tasks", lambda: seen.append(True))
    result = CliRunner().invoke(cli, ["status", "--json"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert seen == [True]
    assert json.loads(result.output)["total_events"] == 0
