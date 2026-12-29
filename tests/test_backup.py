"""
Tests for ``selvedge backup`` — the v0.3.5 snapshot command.
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from click.testing import CliRunner

from selvedge import backup as backup_mod
from selvedge.cli import cli
from selvedge.models import ChangeEvent
from selvedge.storage import SelvedgeStorage


@pytest.fixture
def runner():
    return CliRunner()


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    p = tmp_path / ".selvedge" / "selvedge.db"
    p.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SELVEDGE_DB", str(p))
    monkeypatch.chdir(tmp_path)
    return p


def test_create_backup_writes_valid_sqlite(db_path):
    s = SelvedgeStorage(db_path)
    s.log_event(ChangeEvent(entity_path="users.email", change_type="add"))
    result = backup_mod.create_backup(db_path)

    assert result.output_path.is_file()
    assert result.bytes_written > 0
    # Snapshot must be a well-formed SQLite DB readable on its own.
    with sqlite3.connect(str(result.output_path)) as conn:
        rows = conn.execute("SELECT entity_path FROM events").fetchall()
    assert rows == [("users.email",)]


def test_rotation_keeps_only_keep_last(db_path):
    """create_backup prunes oldest snapshots beyond keep_last."""
    SelvedgeStorage(db_path)
    backups_dir = backup_mod.default_backups_dir(db_path)
    backups_dir.mkdir(parents=True, exist_ok=True)

    # Drop 5 pre-existing fake snapshots with mtimes 5,4,3,2,1 seconds ago so
    # sort order is deterministic.
    now = time.time()
    for i in range(5):
        f = backups_dir / f"selvedge-2026010{i}-000000.db"
        f.write_bytes(b"")
        # Older files first so the rotation prunes them.
        import os
        os.utime(f, (now - (10 - i), now - (10 - i)))

    # Rotation runs AFTER the new backup lands. 5 old + 1 new = 6, keep_last=2
    # prunes the 4 oldest. Two newest remain (including the new one).
    result = backup_mod.create_backup(db_path, keep_last=2)
    remaining = sorted(backups_dir.glob("selvedge-*.db"))
    assert len(remaining) == 2
    assert result.output_path in remaining
    assert len(result.pruned) == 4


def test_create_backup_collides_within_same_second(db_path):
    """Two backups within the same second don't clobber each other."""
    SelvedgeStorage(db_path)
    fixed_now = datetime(2026, 5, 11, 12, 0, 0, tzinfo=timezone.utc)
    a = backup_mod.create_backup(db_path, now=fixed_now)
    b = backup_mod.create_backup(db_path, now=fixed_now)
    assert a.output_path != b.output_path
    assert a.output_path.is_file()
    assert b.output_path.is_file()


def test_missing_db_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        backup_mod.create_backup(tmp_path / "nope.db")


def test_ensure_gitignore_creates_and_is_idempotent(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    gitignore = project / ".gitignore"

    # First call: creates a .gitignore with the line.
    assert backup_mod.ensure_gitignore_entry(project) is True
    assert backup_mod.GITIGNORE_LINE in gitignore.read_text()

    # Second call: no-op.
    assert backup_mod.ensure_gitignore_entry(project) is False
    assert gitignore.read_text().count(backup_mod.GITIGNORE_LINE) == 1


def test_ensure_gitignore_appends_to_existing(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / ".gitignore").write_text("node_modules/\n*.pyc\n")

    assert backup_mod.ensure_gitignore_entry(project) is True
    content = (project / ".gitignore").read_text()
    assert "node_modules/" in content  # original preserved
    assert backup_mod.GITIGNORE_LINE in content


def test_backup_cli_writes_and_emits_json(runner, db_path):
    SelvedgeStorage(db_path)
    result = runner.invoke(cli, ["backup", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    from pathlib import Path
    assert Path(payload["output_path"]).is_file()
    assert payload["bytes_written"] > 0


# ---------------------------------------------------------------------------
# Interrupted snapshots must not be trusted
#
# `VACUUM INTO` writes directly to the final `selvedge-*.db` name. If it is
# interrupted — OOM kill, SIGTERM from a CI timeout, laptop shutdown, disk
# full — the truncated file keeps that name, and every consumer trusts the
# name: `last_backup_time` (so `selvedge doctor` reports a green "0d ago"),
# `list_backups`, and `_rotate`, which sorts by mtime and will happily evict
# the last *valid* snapshot to make room for corrupt ones.
# ---------------------------------------------------------------------------


def _explode_on_vacuum(monkeypatch, real_connect=sqlite3.connect):
    """Make VACUUM INTO fail the way a kill mid-write does: partial file, raise."""

    class _Boom(sqlite3.Connection):
        def execute(self, sql, *a, **kw):  # type: ignore[override]
            if sql.strip().upper().startswith("VACUUM INTO"):
                # Simulate the partially-written destination the real failure
                # leaves behind, then fail.
                Path(a[0][0]).write_bytes(b"SQLite format 3\x00" + b"\x00" * 512)
                raise sqlite3.OperationalError("disk I/O error")
            return super().execute(sql, *a, **kw)

    monkeypatch.setattr(
        backup_mod.sqlite3,
        "connect",
        lambda *a, **kw: real_connect(*a, **{**kw, "factory": _Boom}),
    )


def test_interrupted_backup_leaves_no_trusted_snapshot(db_path, monkeypatch):
    s = SelvedgeStorage(db_path)
    s.log_event(ChangeEvent(entity_path="users.email", change_type="add"))
    backups_dir = backup_mod.default_backups_dir(db_path)

    _explode_on_vacuum(monkeypatch)
    with pytest.raises(sqlite3.OperationalError):
        backup_mod.create_backup(db_path)

    # Nothing carrying the trusted name, and no leftover temp file either.
    assert list(backups_dir.glob("selvedge-*.db")) == []
    assert list(backups_dir.glob("*.part")) == []
    assert backup_mod.last_backup_time(db_path) is None


def test_interrupted_backups_do_not_evict_the_last_good_one(db_path, monkeypatch):
    """Interrupted runs must not consume rotation slots.

    Rotation keeps the `keep_last` newest `selvedge-*.db` files by mtime. If
    interrupted vacuums leave truncated files under that name they are the
    newest, so the next successful backup's rotation evicts the older — and
    only valid — snapshot, leaving a directory of unrestorable files.
    """
    s = SelvedgeStorage(db_path)
    s.log_event(ChangeEvent(entity_path="users.email", change_type="add"))
    good = backup_mod.create_backup(db_path, keep_last=3).output_path
    assert good.is_file()

    _explode_on_vacuum(monkeypatch)
    for _ in range(8):
        with pytest.raises(sqlite3.OperationalError):
            backup_mod.create_backup(db_path, keep_last=3)
    monkeypatch.undo()

    # A later successful backup rotates; the valid history must survive it.
    time.sleep(0.01)
    backup_mod.create_backup(db_path, keep_last=3)

    survivors = list(backup_mod.default_backups_dir(db_path).glob("selvedge-*.db"))
    assert good in survivors, "rotation evicted the only valid snapshot"
    for snap in survivors:
        con = sqlite3.connect(snap)
        try:
            assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok", snap
        finally:
            con.close()


def test_backup_preserves_unowned_part_on_failure(db_path, monkeypatch):
    SelvedgeStorage(db_path)
    fixed_now = datetime(2026, 5, 11, 12, 0, 0, tzinfo=timezone.utc)
    dest = backup_mod.default_backup_path(db_path, now=fixed_now)
    dest.parent.mkdir()
    unowned = dest.with_name(dest.name + ".part")
    unowned.write_bytes(b"other backup")
    _explode_on_vacuum(monkeypatch)
    with pytest.raises(sqlite3.OperationalError):
        backup_mod.create_backup(db_path, now=fixed_now)
    assert unowned.read_bytes() == b"other backup"
    assert not dest.exists()
    assert list(dest.parent.glob("*.part")) == [unowned]


def test_failed_overlap_cannot_delete_successful_staging_snapshot(db_path, monkeypatch):
    """One backup finishes VACUUM before a second backup fails; first survives."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, Lock

    s = SelvedgeStorage(db_path)
    s.log_event(ChangeEvent(entity_path="users.email", change_type="add"))
    fixed_now = datetime(2026, 5, 11, 12, 0, 0, tzinfo=timezone.utc)
    first_done = Event()
    second_failed = Event()
    lock = Lock()
    seen_parts = []
    real_connect = sqlite3.connect

    class _OverlapConnect(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if not sql.strip().upper().startswith("VACUUM INTO"):
                return super().execute(sql, *args, **kwargs)
            with lock:
                seen_parts.append(Path(args[0][0]))
                first = len(seen_parts) == 1
            if first:
                result = super().execute(sql, *args, **kwargs)
                first_done.set()
                assert second_failed.wait(timeout=10)
                return result
            raise sqlite3.OperationalError("injected second backup failure")

    monkeypatch.setattr(
        backup_mod.sqlite3,
        "connect",
        lambda *args, **kwargs: real_connect(*args, **{**kwargs, "factory": _OverlapConnect}),
    )

    def failing_backup():
        try:
            with pytest.raises(sqlite3.OperationalError, match="injected second"):
                backup_mod.create_backup(db_path, now=fixed_now)
        finally:
            second_failed.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(backup_mod.create_backup, db_path, now=fixed_now)
        assert first_done.wait(timeout=10)
        second = pool.submit(failing_backup)
        second.result(timeout=15)
        result = first.result(timeout=15)
    monkeypatch.undo()
    assert len(set(seen_parts)) == 2
    assert result.output_path == backup_mod.default_backup_path(db_path, now=fixed_now)
    with sqlite3.connect(result.output_path) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT entity_path FROM events").fetchall() == [("users.email",)]
    assert not list(result.output_path.parent.glob("*.part"))


def test_backup_failed_publication_cleans_owned_stage(db_path, monkeypatch):
    SelvedgeStorage(db_path)
    target = db_path.parent / "chosen.db"

    def fail_replace(*args, **kwargs):
        raise OSError("injected publish failure")

    monkeypatch.setattr(backup_mod.os, "replace", fail_replace)
    with pytest.raises(OSError, match="injected publish failure"):
        backup_mod.create_backup(db_path, output=target)
    assert not target.exists()
    assert not list(target.parent.glob("*.part"))


def _rotate_while_reader_stats(db_path, monkeypatch, old, nth, read):
    """Pause only the reader at a real stat, then let a real backup rotate."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, get_ident

    reader_id = get_ident()
    reached = Event()
    calls = 0
    real_stat = Path.stat

    def writer():
        assert reached.wait(5), "reader never reached stat barrier"
        return backup_mod.create_backup(
            db_path, keep_last=1,
            now=datetime(2026, 5, 12, 12, 0, 0, tzinfo=timezone.utc),
        )

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(writer)

        def stat_at_barrier(path, *args, **kwargs):
            nonlocal calls
            if get_ident() == reader_id and path == old:
                calls += 1
                if calls == nth:
                    reached.set()
                    assert old in future.result(timeout=5).pruned
            return real_stat(path, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "stat", stat_at_barrier)
            result = read()
        rotation = future.result(timeout=5)
    assert calls >= nth and not old.exists()
    assert rotation.output_path.exists()
    return result, rotation.output_path


def _stale_backup(db_path):
    import os

    SelvedgeStorage(db_path).log_event(ChangeEvent(entity_path="src/a.py", change_type="add"))
    snap = backup_mod.create_backup(
        db_path, now=datetime(2026, 5, 11, 12, 0, 0, tzinfo=timezone.utc),
    ).output_path
    old = time.time() - 30 * 86400
    os.utime(snap, (old, old))
    return snap


def test_list_backups_omits_snapshot_pruned_between_glob_and_stat(db_path, monkeypatch):
    old = _stale_backup(db_path)
    result, new = _rotate_while_reader_stats(db_path, monkeypatch, old, 1,
        lambda: backup_mod.list_backups(old.parent))
    assert old not in result
    assert all(p.exists() for p in result)
    assert backup_mod.list_backups(old.parent) == [new]


@pytest.mark.parametrize("nth", [1, 2])
def test_doctor_json_survives_rotation_and_reports_replacement(db_path, monkeypatch, nth):
    old = _stale_backup(db_path)
    with sqlite3.connect(db_path) as conn:
        before = conn.execute("SELECT * FROM events ORDER BY id").fetchall()
    result, new = _rotate_while_reader_stats(db_path, monkeypatch, old, nth,
        lambda: CliRunner().invoke(cli, ["doctor", "--json"]))
    assert result.exit_code == 0, result.exception
    row = next(r for r in json.loads(result.stdout)["checks"] if r["label"] == "Last backup")
    expected = datetime.fromtimestamp(new.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds")
    assert row["status"] == "INFO" and expected in row["detail"]
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT * FROM events ORDER BY id").fetchall() == before
    with sqlite3.connect(new) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)


@pytest.mark.parametrize("nth", [1, 2])
def test_backup_listing_preserves_permission_errors(db_path, monkeypatch, nth):
    old = _stale_backup(db_path)
    real_stat = Path.stat
    calls = 0

    def fail_stat(path, *args, **kwargs):
        nonlocal calls
        if path == old:
            calls += 1
            if calls == nth:
                raise PermissionError("synthetic stat denied")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", fail_stat)
    with pytest.raises(PermissionError, match="synthetic stat denied"):
        backup_mod.last_backup_time(old.parent)


def test_last_backup_time_does_not_claim_deleted_fresh_snapshot(db_path, monkeypatch):
    old = _stale_backup(db_path)
    fresh = backup_mod.create_backup(db_path).output_path
    real_stat = Path.stat
    calls = 0

    def disappear(path, *args, **kwargs):
        nonlocal calls
        if path == fresh:
            calls += 1
            if calls == 2:
                fresh.unlink()
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", disappear)
    assert backup_mod.last_backup_time(old.parent) == datetime.fromtimestamp(
        real_stat(old).st_mtime, tz=timezone.utc)


def test_backup_listing_healthy_order_and_ignores_unrelated_paths(db_path):
    old = _stale_backup(db_path)
    fresh = backup_mod.create_backup(db_path).output_path
    unrelated = old.parent / "not-a-snapshot.db"
    unrelated.write_bytes(b"unrelated")
    assert backup_mod.list_backups(old.parent) == [old, fresh]
    assert backup_mod.last_backup_time(old.parent) == datetime.fromtimestamp(
        fresh.stat().st_mtime, tz=timezone.utc)


def test_last_backup_time_returns_none_when_no_snapshot_survives(db_path, monkeypatch):
    snap = _stale_backup(db_path)
    real_stat = Path.stat
    calls = 0

    def disappear(path, *args, **kwargs):
        nonlocal calls
        if path == snap:
            calls += 1
            if calls == 2:
                snap.unlink()
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", disappear)
    assert backup_mod.last_backup_time(snap.parent) is None
    assert calls == 2


@pytest.mark.parametrize("transition", [False, True])
def test_backup_directory_permission_denial_is_not_reported_empty(db_path, monkeypatch, transition):
    import os

    snap = _stale_backup(db_path)
    real_stat = Path.stat
    real_listdir = os.listdir
    real_scandir = os.scandir
    calls = 0
    blocked = not transition

    def stat_then_disappear(path, *args, **kwargs):
        nonlocal calls, blocked
        if path == snap:
            calls += 1
            if transition and calls == 2:
                snap.unlink()
                blocked = True
        return real_stat(path, *args, **kwargs)

    def deny_if_backups(path):
        if blocked and isinstance(path, (str, bytes, os.PathLike)):
            if os.fsdecode(path) == str(snap.parent):
                raise PermissionError("synthetic backup directory enumeration denied")

    def listdir(path='.'):
        deny_if_backups(path)
        return real_listdir(path)

    def scandir(path='.'):
        deny_if_backups(path)
        return real_scandir(path)

    monkeypatch.setattr(Path, "stat", stat_then_disappear)
    monkeypatch.setattr(os, "listdir", listdir)
    monkeypatch.setattr(os, "scandir", scandir)
    result = CliRunner().invoke(cli, ["doctor", "--json"])
    assert result.exit_code == 1 and isinstance(result.exception, PermissionError), result.output
    assert not result.stdout


def test_backup_listing_accepts_absent_or_non_directory_path(tmp_path):
    missing = tmp_path / "missing"
    ordinary_file = tmp_path / "file"
    ordinary_file.write_bytes(b"not a directory")
    for path in (missing, ordinary_file):
        assert backup_mod.list_backups(path) == []
        assert backup_mod.last_backup_time(path) is None
