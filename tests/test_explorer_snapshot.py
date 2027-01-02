"""Experimental Explorer closed-snapshot projection controls."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from copy import deepcopy
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

import pytest

from selvedge import explorer_snapshot as explorer
from selvedge.backup import create_backup
from selvedge.explorer_render import ExplorerRenderError, render_explorer_html
from selvedge.models import ChangeEvent
from selvedge.storage import SelvedgeStorage

_PATHS = explorer._path_supported()
_PROJECTION = _PATHS and callable(getattr(sqlite3.Connection, "deserialize", None))
requires_paths = pytest.mark.skipif(not _PATHS, reason="prototype requires POSIX no-follow")
requires_projection = pytest.mark.skipif(
    not _PROJECTION, reason="prototype requires POSIX no-follow and SQLite deserialize",
)


def _event(event_id, *, project="P", entity="app.token", kind="reject",
           minute=0, reason="Recorded constraint.", actor="actor-A", supersedes=""):
    return ChangeEvent(
        id=event_id, timestamp=f"2026-12-01T00:{minute:02d}:00Z", entity_path=entity,
        change_type=kind, project=project, reasoning=reason, agent=actor, supersedes=supersedes,
    )


def _snapshot(path, events=()):
    storage = SelvedgeStorage(path)
    storage.log_event_batch(events)
    # Fixtures only: produce a detached rollback-format file after the
    # synthetic writer closes. The Explorer never performs this conversion.
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    assert path.read_bytes()[18:20] == b"\x01\x01"
    return path


def _legacy_snapshot(path, events):
    """Represent links that older stores could contain but new writes refuse."""
    storage = SelvedgeStorage(path)
    with pytest.raises(ValueError, match="supersedes id"):
        storage.log_event_batch(events)
    assert storage.get_history(limit=100) == []
    # Fixture construction only: retain the historical invalid link bytes and
    # normal hash-chain writer. The real projection/renderer runs unpatched.
    with patch.object(SelvedgeStorage, "_check_supersede_links", return_value=None):
        return _snapshot(path, events)


def _tree(directory):
    return {
        str(path.relative_to(directory)): (
            hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "directory"
        )
        for path in sorted(directory.rglob("*"))
        if not path.is_symlink()
    }


def _read(path, project="P", **kwargs):
    return explorer.read_explorer_snapshot(
        snapshot=path, project=project, closed_snapshot=True, **kwargs,
    )


@requires_paths
def test_explicit_repository_states_and_ambient_traps(tmp_path, monkeypatch):
    root = tmp_path / "selected"
    assert explorer.inspect_repository(root)["state"] == "absent"
    root.mkdir()
    env = tmp_path / "ambient.db"
    env.write_bytes(b"ENV_TRAP")
    home = tmp_path / "home"
    (home / ".selvedge").mkdir(parents=True)
    (home / ".selvedge" / "selvedge.db").write_bytes(b"HOME_TRAP")
    (tmp_path / ".selvedge").mkdir()
    (tmp_path / ".selvedge" / "selvedge.db").write_bytes(b"PARENT_TRAP")
    monkeypatch.setenv("SELVEDGE_DB", str(env))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(root)
    before = _tree(tmp_path)
    assert explorer.inspect_repository(Path(".")) == {
        "state": "uninitialized", "source_opened": False,
    }
    assert explorer.inspect_repository(env)["state"] == "wrong_root"
    assert _tree(tmp_path) == before
    folder = root / ".selvedge"
    folder.mkdir()
    assert explorer.inspect_repository(root)["state"] == "missing"
    (folder / "selvedge.db").write_bytes(b"NOT_OPENED")
    before = _tree(tmp_path)
    assert explorer.inspect_repository(root) == {
        "state": "snapshot_required", "source_opened": False,
    }
    assert _tree(tmp_path) == before


def test_unsupported_host_and_confirmation_are_fail_closed(tmp_path, monkeypatch):
    path = tmp_path / "absent.sqlite"
    with pytest.raises(explorer.ExplorerError) as caught:
        explorer.read_explorer_snapshot(snapshot=path, project="", closed_snapshot=False)
    assert caught.value.code == "snapshot_required"
    monkeypatch.setattr(explorer, "_path_supported", lambda: False)
    monkeypatch.setattr(explorer, "_read_snapshot", lambda *_: pytest.fail("unexpected source read"))
    with pytest.raises(explorer.ExplorerError) as caught:
        _read(path)
    assert caught.value.code == "unsupported_host"
    assert not path.exists()


@requires_projection
def test_explicit_missing_uninitialized_and_live_source_never_create_files(tmp_path):
    absent = tmp_path / "missing.sqlite"
    before = _tree(tmp_path)
    with pytest.raises(explorer.ExplorerError) as caught:
        _read(absent)
    assert caught.value.code == "snapshot_missing"
    assert _tree(tmp_path) == before
    repo = tmp_path / "repo"
    repo.mkdir()
    snapshot = _snapshot(tmp_path / "closed.sqlite")
    before = _tree(tmp_path)
    with pytest.raises(explorer.ExplorerError) as caught:
        _read(snapshot, repo=repo)
    assert caught.value.code == "uninitialized"
    assert _tree(tmp_path) == before
    (repo / ".selvedge").mkdir()
    live = repo / ".selvedge" / "selvedge.db"
    live.write_bytes(snapshot.read_bytes())
    before = _tree(tmp_path)
    with pytest.raises(explorer.ExplorerError) as caught:
        _read(live, repo=repo)
    assert caught.value.code == "live_source"
    result = _read(snapshot, repo=repo)
    assert result["state"] == "empty"
    assert "repo" not in result["scope"]
    assert _tree(tmp_path) == before


@requires_projection
def test_symlink_parent_file_hardlink_fifo_and_sidecars_rejected(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    snapshot = _snapshot(real / "closed.sqlite")
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    file_alias = tmp_path / "file_alias.sqlite"
    file_alias.symlink_to(snapshot)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    for path in (alias / snapshot.name, file_alias, fifo, real):
        with pytest.raises(explorer.ExplorerError):
            _read(path)
    hardlink = tmp_path / "hardlink.sqlite"
    os.link(snapshot, hardlink)
    with pytest.raises(explorer.ExplorerError) as caught:
        _read(snapshot)
    assert caught.value.code == "unsafe_path"
    hardlink.unlink()
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(snapshot) + suffix)
        sidecar.symlink_to(tmp_path / "missing_target")
        with pytest.raises(explorer.ExplorerError) as caught:
            _read(snapshot)
        assert caught.value.code == "snapshot_not_closed"
        sidecar.unlink()


@requires_projection
def test_wal_header_even_without_sidecars_is_not_accepted(tmp_path):
    path = tmp_path / "wal.sqlite"
    storage = SelvedgeStorage(path)
    storage.log_event(_event("record"))
    # Core storage uses WAL. The source can retain a WAL-format header after
    # all writers close; no missing sidecar is interpreted as a valid copy.
    assert path.read_bytes()[18:20] == b"\x02\x02"
    before = _tree(tmp_path)
    with pytest.raises(explorer.ExplorerError) as caught:
        _read(path)
    assert caught.value.code in ("snapshot_not_closed", "snapshot_format")
    assert _tree(tmp_path) == before


@requires_projection
def test_sidecar_appearing_mid_read_fails_without_touching_source(tmp_path, monkeypatch):
    snapshot = _snapshot(tmp_path / "closed.sqlite", [_event("id")])
    before = snapshot.read_bytes()
    read = os.read
    sidecar = Path(str(snapshot) + "-wal")

    def read_and_change(fd, size):
        value = read(fd, size)
        if value:
            sidecar.write_bytes(b"synthetic sidecar")
        return value

    with monkeypatch.context() as patch:
        patch.setattr(explorer.os, "read", read_and_change)
        with pytest.raises(explorer.ExplorerError) as caught:
            _read(snapshot)
    assert caught.value.code == "snapshot_not_closed"
    assert snapshot.read_bytes() == before
    assert sidecar.read_bytes() == b"synthetic sidecar"


@requires_projection
def test_replaced_snapshot_fails_identity_check(tmp_path, monkeypatch):
    snapshot = _snapshot(tmp_path / "closed.sqlite", [_event("id")])
    read = os.read
    replacement = tmp_path / "replacement.sqlite"
    replacement.write_bytes(snapshot.read_bytes())
    replaced = False

    def read_and_replace(fd, size):
        nonlocal replaced
        value = read(fd, size)
        if value and not replaced:
            os.replace(replacement, snapshot)
            replaced = True
        return value

    with monkeypatch.context() as patch:
        patch.setattr(explorer.os, "read", read_and_replace)
        with pytest.raises(explorer.ExplorerError) as caught:
            _read(snapshot)
    assert caught.value.code == "source_changed"


@requires_projection
def test_source_size_and_corrupt_snapshot_fail_closed(tmp_path, monkeypatch):
    snapshot = _snapshot(tmp_path / "closed.sqlite")
    before = _tree(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(explorer, "MAX_SOURCE_BYTES", 100)
        with pytest.raises(explorer.ExplorerError) as caught:
            _read(snapshot)
    assert caught.value.code == "source_size"
    assert _tree(tmp_path) == before
    corrupt = tmp_path / "corrupt.sqlite"
    corrupt.write_bytes(snapshot.read_bytes()[:-100])
    with pytest.raises(explorer.ExplorerError):
        _read(corrupt)


@requires_projection
@pytest.mark.parametrize("alter", [
    "DELETE FROM schema_migrations WHERE version=(SELECT max(version) FROM schema_migrations)",
    "INSERT INTO schema_migrations VALUES(999,'future','now')",
    "ALTER TABLE events ADD COLUMN hidden TEXT GENERATED ALWAYS AS ('x') VIRTUAL",
    "CREATE VIEW extra AS SELECT * FROM events",
    "CREATE TABLE extra(x)",
])
def test_unsupported_schema_never_migrated(tmp_path, alter):
    snapshot = _snapshot(tmp_path / "closed.sqlite")
    with closing(sqlite3.connect(snapshot)) as conn:
        conn.execute(alter)
        conn.commit()
    before = _tree(tmp_path)
    with pytest.raises(explorer.ExplorerError) as caught:
        _read(snapshot)
    assert caught.value.code == "schema"
    assert _tree(tmp_path) == before


@requires_projection
@pytest.mark.parametrize(("column", "value"), [
    ("id", "NULL"), ("reasoning", "CAST(X'80' AS TEXT)"),
    ("timestamp", "'2026-12-01T00:00:00Z'"), ("change_type", "'unknown'"),
])
def test_bad_selected_identity_or_utf8_is_not_exposed(tmp_path, column, value):
    snapshot = _snapshot(tmp_path / "closed.sqlite", [_event("id")])
    with closing(sqlite3.connect(snapshot)) as conn:
        conn.execute(f"UPDATE events SET {column}={value}")
        conn.commit()
    before = _tree(tmp_path)
    with pytest.raises(explorer.ExplorerError):
        _read(snapshot)
    assert _tree(tmp_path) == before


@requires_projection
def test_empty_filtered_and_exact_literal_project_scope(tmp_path):
    snapshot = _snapshot(tmp_path / "closed.sqlite", [
        _event("upper", project="P"), _event("lower", project="p"),
        _event("blank", project=""), _event("wild", project="P", entity="app.token_other"),
    ])
    result = _read(snapshot, "P", entities=("app.token",))
    assert result["state"] == "matched" and [row["id"] for row in result["events"]] == ["upper"]
    assert _read(snapshot, "")["events"][0]["id"] == "blank"
    assert _read(snapshot, "p")["events"][0]["id"] == "lower"
    assert _read(snapshot, "missing")["state"] == "empty"
    assert _read(snapshot, "P", entities=("not-matching",))["state"] == "filtered_empty"
    empty = _snapshot(tmp_path / "empty.sqlite")
    assert _read(empty)["state"] == "empty"


@requires_projection
def test_scoped_links_never_expose_foreign_or_unselected_targets(tmp_path):
    foreign = "FOREIGN_SENTINEL_ID"
    snapshot = _legacy_snapshot(tmp_path / "closed.sqlite", [
        _event("a", minute=1),
        _event("b", minute=2),
        _event("other-entity", entity="other.entity", minute=3),
        _event(foreign, project="other", actor="FOREIGN_SENTINEL_ACTOR",
               reason="FOREIGN_SENTINEL_REASON", minute=4),
        _event("revision-a", kind="supersede", supersedes="a", minute=5),
        _event("foreign-ref", kind="supersede", supersedes=foreign, minute=6),
        _event("bad-entity", kind="supersede", supersedes="other-entity", minute=7),
        _event("self-ref", kind="supersede", supersedes="self-ref", minute=8),
        _event("future-ref", kind="supersede", supersedes="future", minute=9),
        _event("future", minute=10),
        _event("idless", kind="supersede", minute=11),
    ])
    before = _tree(tmp_path)
    result = _read(snapshot, entities=("app.token",))
    assert result["links"] == [{"from": "revision-a", "to": "a", "kind": "recorded_supersession"}]
    by_id = {row["id"]: row for row in result["events"]}
    assert by_id["revision-a"]["revision_reference"] == "selected_explicit"
    for bad in ("foreign-ref", "bad-entity", "self-ref", "future-ref", "idless"):
        assert by_id[bad]["revision_reference"] == "unresolved"
    encoded = json.dumps(result)
    assert "FOREIGN_SENTINEL" not in encoded and "other-entity" not in encoded
    assert "supersedes" not in by_id["foreign-ref"]
    limited = _read(snapshot, entities=("app.token",), limit=6)
    assert not limited["links"] and limited["omitted"] > 0
    assert _tree(tmp_path) == before


@requires_projection
def test_text_field_and_projection_budgets_are_explicit(tmp_path, monkeypatch):
    hostile = "</script><img src=x onerror=alert(1)>"
    snapshot = _snapshot(tmp_path / "closed.sqlite", [
        _event(f"e{i:04d}", reason=hostile + "é" * 5000) for i in range(4)
    ])
    result = _read(snapshot)
    row = result["events"][0]
    assert row["reasoning"].startswith(hostile)
    assert len(row["reasoning"].encode("utf-8")) <= explorer.MAX_TEXT_BYTES
    assert "reasoning" in row["truncated_fields"]
    assert "HTML-safe" in result["warnings"][-1]
    with monkeypatch.context() as patch:
        patch.setattr(explorer, "MAX_OUTPUT_BYTES", 40_000)
        bounded = _read(snapshot)
    assert bounded["omitted_by_budget"] > 0
    assert len(json.dumps(bounded, ensure_ascii=True, sort_keys=True, separators=(",", ":"))) <= 40_000


@requires_projection
def test_default_limit_and_1001_row_omission_counts(tmp_path):
    snapshot = _snapshot(tmp_path / "closed.sqlite", [
        _event(f"r{i:04d}", kind="reject") for i in range(1001)
    ])
    before = _tree(tmp_path)
    small = _read(snapshot)
    assert small["total_matching"] == 1001 and small["shown"] == 100
    result = _read(snapshot, limit=1000)
    assert result["total_matching"] == 1001 and result["omitted_by_limit"] == 1
    assert result["shown"] + result["omitted"] == 1001
    assert result["recorded_evidence_shown"] + result["recorded_evidence_omitted"] == 1001
    assert result["integrity"] == {
        "status": "checked", "scope": "sqlite_quick_check_only", "decision_chain": "not_checked",
    }
    assert _tree(tmp_path) == before
    for invalid in (0, 1001, True):
        with pytest.raises(explorer.ExplorerError):
            _read(snapshot, limit=invalid)


@requires_projection
def test_dense_ascending_history_selects_before_clipping(tmp_path):
    # The valid source is much larger than the display limit. The ordinary
    # 4M VM-step guard must remain enabled: computing every clipped field
    # before selecting the newest rows used to exhaust it on long histories.
    from datetime import datetime, timedelta, timezone

    epoch = datetime(2026, 1, 1, tzinfo=timezone.utc)
    events = [
        ChangeEvent(
            id=f"dense-{i:05d}",
            timestamp=(epoch + timedelta(seconds=i // 3)).isoformat(),
            project="other" if i % 31 == 0 else "P",
            entity_path="main.item" if i % 4 == 0 else "main.other",
            change_type="reject", reasoning=f"reason-{i}",
        )
        for i in range(35_000)
    ]
    snapshot = _snapshot(tmp_path / "dense.sqlite", events)
    before = _tree(tmp_path)
    for paths, limit in (((), 1000), (("main.item",), 100)):
        selected = sorted(
            (row for row in events if row.project == "P" and
             (not paths or any(row.entity_path == p or
                              row.entity_path.startswith(p + ".") for p in paths))),
            key=lambda row: (row.timestamp, row.id), reverse=True,
        )
        result = _read(snapshot, entities=paths, limit=limit)
        assert result["total_matching"] == len(selected)
        assert result["shown"] == limit
        assert result["omitted_by_limit"] == len(selected) - limit
        assert result["omitted_by_budget"] == 0
        assert [(row["id"], row["reasoning"]) for row in result["events"]] == [
            (row.id, row.reasoning) for row in selected[:limit]
        ]
    assert _tree(tmp_path) == before


@requires_projection
@pytest.mark.parametrize(("field", "value"), [
    ("timestamp", "CAST('2027-01-01T00:00:00Z' AS BLOB)"),
    ("timestamp", "printf('%0130d', 0)"),
    ("id", "CAST('zz-malformed' AS BLOB)"),
    ("id", "printf('zz%0258d', 0)"),
])
def test_projection_limit_preserves_bounded_identity_sort(tmp_path, field, value):
    snapshot = _snapshot(tmp_path / "malformed.sqlite", [
        _event("valid", minute=10),
        _event("malformed", minute=10),
    ])
    with closing(sqlite3.connect(snapshot)) as conn:
        conn.execute(f"UPDATE events SET {field}={value} WHERE id='malformed'")
        conn.commit()
    before = _tree(tmp_path)
    # Original sort keys are CASE-clipped TEXT-to-BLOB aliases. Bad type or
    # oversize becomes NULL, so the valid exact record wins at this limit.
    result = _read(snapshot, limit=1)
    assert [row["id"] for row in result["events"]] == ["valid"]
    assert result["total_matching"] == 2 and result["omitted_by_limit"] == 1
    # A selected malformed identity must still fail closed, never be skipped.
    with pytest.raises(explorer.ExplorerError) as invalid:
        _read(snapshot, limit=2)
    assert invalid.value.code == "row"
    assert _tree(tmp_path) == before


def test_binary_dotted_scope_matches_original_literal_predicate():
    # This raw comparison includes malformed TEXT and BLOB values that
    # storage does not normally produce. Read IDs only, not malformed text.
    rows = [
        ("exact", "a", "P"), ("dot", "a.", "P"),
        ("nested", "a.b.c", "P"), ("case", "A.b", "P"),
        ("slash", "a/b", "P"), ("near", "ab", "P"),
        ("nul_after_dot", "a.\x00suffix", "P"),
        ("nul_before_dot", "a\x00.b", "P"),
        ("blob", b"a.b", "P"), ("foreign", "a.b", "other"),
        ("wild_literal", "%_.child", "P"), ("wild_near", "xx.child", "P"),
        ("file", "file.py", "P"), ("file_bak", "file.py.bak", "P"),
        ("file_symbol", "file.py::func", "P"),
        ("accent", "é.child", "P"), ("combining", "e\u0301.child", "P"),
        ("rtl", "مرحبا.日本語", "P"), ("emoji", "🙂.child", "P"),
        ("canonical_slash", "src/a.child", "P"),
        ("dotdot", "a..b.child", "P"),
    ]
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE events(id TEXT, entity_path TEXT, project TEXT)")
        conn.executemany("INSERT INTO events VALUES(?,?,?)", rows)
        conn.executemany(
            "INSERT INTO events VALUES(?, CAST(? AS TEXT), 'P')",
            [("bad_utf8_after_dot", b"a.\xff"), ("bad_utf8_before_dot", b"a\xff.b")],
        )

        def selected(paths):
            where, params = explorer._scope_sql("P", paths, True)
            current = conn.execute(
                f"SELECT id FROM events NOT INDEXED WHERE {where}", params,
            ).fetchall()
            legacy = (
                "project = ? COLLATE BINARY AND ("
                + " OR ".join(
                    "(entity_path = ? COLLATE BINARY OR "
                    "substr(entity_path,1,length(?)+1)=?||'.' COLLATE BINARY)"
                    for _ in paths
                )
                + ")"
            )
            original = conn.execute(
                f"SELECT id FROM events NOT INDEXED WHERE {legacy}",
                ["P", *(p for path in paths for p in (path, path, path))],
            ).fetchall()
            assert current == original
            return {row[0] for row in current}

        assert selected(["a", "a.b"]) == {
            "exact", "dot", "nested", "dotdot", "nul_after_dot", "bad_utf8_after_dot",
        }
        assert selected(["A", "%_", "file.py"]) == {
            "case", "wild_literal", "file", "file_bak",
        }
        assert selected(["é", "مرحبا", "🙂", "src/a"]) == {
            "accent", "rtl", "emoji", "canonical_slash",
        }
        assert selected(["e\u0301", "a..b"]) == {"combining", "dotdot"}
        assert selected(["not-present"]) == set()


@requires_projection
@pytest.mark.parametrize("encoding", ["UTF-16le", "UTF-16be"])
def test_non_utf8_snapshot_keeps_legacy_scope(tmp_path, encoding):
    # Force the actual database encoding before the ordinary storage schema
    # is created. UTF-16LE byte comparison can put U+012E and U+032E in
    # the ASCII dot-to-slash range even though neither is a dot.
    snapshot = tmp_path / "encoded.sqlite"
    with closing(sqlite3.connect(snapshot)) as conn:
        conn.execute(f"PRAGMA encoding='{encoding}'")
        conn.execute("CREATE TABLE encoding_seed(x)")
        conn.execute("DROP TABLE encoding_seed")
        conn.commit()
    storage = SelvedgeStorage(snapshot)
    storage.log_event_batch([
        _event("one", entity="a\u012echild"),
        _event("two", entity="a\u032echild", minute=1),
    ])
    with closing(sqlite3.connect(snapshot)) as conn:
        assert conn.execute("PRAGMA encoding").fetchone()[0] == encoding
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
        where, params = explorer._scope_sql("P", ["a"], False)
        assert "substr(entity_path" in where
        assert conn.execute(f"SELECT id FROM events WHERE {where}", params).fetchall() == []
    before = _tree(tmp_path)
    result = _read(snapshot, entities=("a",))
    assert result["state"] == "filtered_empty" and result["total_matching"] == 0
    # The existing UTF-8 projection decoder fails closed when UTF-16 bytes
    # of a matching record are selected; do not broaden that behavior.
    with pytest.raises(explorer.ExplorerError) as error:
        _read(snapshot, entities=("a\u012echild",))
    assert error.value.code == "row"
    assert _read(snapshot, "not-recorded", entities=("a",))["state"] == "empty"
    assert _tree(tmp_path) == before


@requires_projection
@pytest.mark.parametrize(("sql", "matches"), [
    ("CAST(X'612EFF' AS TEXT)", True),
    ("CAST(X'61FF2E62' AS TEXT)", False),
    ("CAST(X'612E62' AS BLOB)", False),
    ("'a.'||char(0)||'child'", True),
    ("'a'||char(0)||'.child'", False),
])
def test_scope_malformed_entity_stays_fail_closed_or_unselected(tmp_path, sql, matches):
    snapshot = _snapshot(tmp_path / "malformed.sqlite", [_event("id", entity="a.b")])
    with closing(sqlite3.connect(snapshot)) as conn:
        conn.execute(f"UPDATE events SET entity_path={sql}")
        conn.commit()
    before = _tree(tmp_path)
    if matches:
        with pytest.raises(explorer.ExplorerError) as invalid:
            _read(snapshot, entities=("a",))
        assert invalid.value.code == "row"
    else:
        result = _read(snapshot, entities=("a",))
        assert result["state"] == "filtered_empty" and result["total_matching"] == 0
    assert _tree(tmp_path) == before


@requires_projection
def test_many_literal_filters_remain_within_work_guard(tmp_path):
    # Mixed and absent 32-filter scans over 10k ordinary rows. Both must
    # finish the real bounded read, without increasing the 4M-step cap.
    from datetime import datetime, timedelta, timezone

    epoch = datetime(2026, 1, 1, tzinfo=timezone.utc)
    events = [
        ChangeEvent(
            id=f"many-{i:05d}",
            timestamp=(epoch + timedelta(seconds=i // 3)).isoformat(),
            project="other" if i % 97 == 0 else "P",
            entity_path=f"main.lane{i % 37:02d}",
            change_type="reject", reasoning=f"reason-{i}",
        )
        for i in range(10_000)
    ]
    snapshot = _snapshot(tmp_path / "many.sqlite", events)
    before = _tree(tmp_path)
    absent = tuple(f"nonexistent-{i:02d}" for i in range(32))
    mixed = absent[:-1] + ("main.lane00",)
    selected = sorted(
        (row for row in events if row.project == "P" and row.entity_path == "main.lane00"),
        key=lambda row: (row.timestamp, row.id), reverse=True,
    )
    result = _read(snapshot, entities=mixed, limit=100)
    assert result["state"] == "matched"
    assert result["scope"]["entities"] == sorted(mixed)
    assert result["total_matching"] == len(selected)
    assert result["shown"] == 100
    assert result["omitted_by_limit"] == len(selected) - 100
    assert result["omitted_by_budget"] == 0
    assert [row["id"] for row in result["events"]] == [row.id for row in selected[:100]]

    result = _read(snapshot, entities=absent, limit=100)
    assert result["scope"]["entities"] == sorted(absent)
    assert result["state"] == "filtered_empty"
    assert result["total_matching"] == result["shown"] == result["omitted"] == 0
    assert _tree(tmp_path) == before


@requires_projection
def test_in_memory_authorizer_denies_writes_attach_and_functions(tmp_path, monkeypatch):
    snapshot = _snapshot(tmp_path / "closed.sqlite", [_event("id")])
    before = _tree(tmp_path)
    original = explorer._project

    def probe(conn, *args):
        for sql in ("CREATE TABLE forbidden(x)", "ATTACH DATABASE ':memory:' AS extra",
                    "SELECT load_extension('nope')", "SELECT * FROM tool_calls",
                    "SELECT * FROM event_chain"):
            with pytest.raises(sqlite3.DatabaseError):
                conn.execute(sql)
        return original(conn, *args)

    monkeypatch.setattr(explorer, "_project", probe)
    assert _read(snapshot)["shown"] == 1
    assert _tree(tmp_path) == before


@requires_projection
def test_misdeclared_index_cannot_select_foreign_project(tmp_path):
    snapshot = _snapshot(tmp_path / "closed.sqlite", [
        _event("local", actor="unmatched"),
        _event("FOREIGN_SENTINEL", project="other", actor="P"),
    ])
    with closing(sqlite3.connect(snapshot)) as conn:
        conn.execute("DROP INDEX IF EXISTS idx_project")
        conn.execute("CREATE INDEX idx_project ON events(agent)")
        conn.execute("PRAGMA writable_schema=ON")
        conn.execute("UPDATE sqlite_master SET sql='CREATE INDEX idx_project ON events(project)' "
                     "WHERE name='idx_project'")
        version = conn.execute("PRAGMA schema_version").fetchone()[0]
        conn.execute(f"PRAGMA schema_version={version + 1}")
        conn.commit()
    with closing(sqlite3.connect(snapshot)) as conn:
        unsafe = conn.execute(
            "SELECT id FROM events INDEXED BY idx_project WHERE project='P'"
        ).fetchall()
        assert unsafe == [("FOREIGN_SENTINEL",)]
    before = _tree(tmp_path)
    result = _read(snapshot)
    assert [row["id"] for row in result["events"]] == ["local"]
    assert result["total_matching"] == 1
    assert "FOREIGN_SENTINEL" not in json.dumps(result)
    assert _read(snapshot, "P", entities=("not-matching",))["state"] == "filtered_empty"
    assert _read(snapshot, "unmatched")["state"] == "empty"
    assert _tree(tmp_path) == before


@requires_projection
def test_independent_scope_check_rejects_bad_selection(tmp_path, monkeypatch):
    snapshot = _snapshot(tmp_path / "closed.sqlite", [
        _event("FOREIGN_SENTINEL", project="other"),
    ])
    before = _tree(tmp_path)
    monkeypatch.setattr(explorer, "_scope_sql", lambda *_: ("1=1", []))
    with pytest.raises(explorer.ExplorerError) as caught:
        _read(snapshot)
    assert caught.value.code == "scope"
    assert "FOREIGN_SENTINEL" not in str(caught.value)
    assert _tree(tmp_path) == before


@requires_projection
def test_existing_backup_produces_closed_snapshot_from_committed_wal(tmp_path):
    """Producer is explicit and separate; the Explorer never opens the live DB."""
    source = tmp_path / "repo" / ".selvedge" / "selvedge.db"
    source.parent.mkdir(parents=True)
    storage = SelvedgeStorage(source)
    snapshot = tmp_path / "explicit-export.db"
    with closing(sqlite3.connect(source)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        base_before = source.read_bytes()
        storage.log_event_batch([
            _event("commit-reject", minute=1),
            _event("commit-revision", kind="supersede", supersedes="commit-reject", minute=2),
            _event("FOREIGN_SENTINEL", project="other", actor="FOREIGN_SENTINEL_ACTOR", minute=3),
        ])
        wal = source.with_name(source.name + "-wal")
        # An open independent connection prevents closing the last WAL handle.
        # The rows really are committed but absent from the base file.
        assert wal.stat().st_size > 32 and source.read_bytes() == base_before
        assert writer.execute("SELECT count(*) FROM events").fetchone()[0] == 3
        result = create_backup(source, output=snapshot)
        assert result.output_path == snapshot and result.pruned == []
        assert result.bytes_written == snapshot.stat().st_size
        assert snapshot.read_bytes()[18:20] == bytes((1, 1))
        for suffix in ("-wal", "-shm", "-journal", ".part"):
            assert not snapshot.with_name(snapshot.name + suffix).exists()
        assert not (source.parent / "backups").exists()
        assert not (source.parent.parent / ".gitignore").exists()
        # A trusted caller explicitly selected this output and project.
        # Producer effects (SQLite WAL sidecars) are not claimed read-only;
        # only the separate consumer is checked for zero source content writes.
        before = _tree(tmp_path)
        projection = _read(snapshot, repo=source.parent.parent)
        assert [row["id"] for row in projection["events"]] == [
            "commit-revision", "commit-reject",
        ]
        assert projection["links"] == [{
            "from": "commit-revision", "to": "commit-reject", "kind": "recorded_supersession",
        }]
        assert projection["total_matching"] == 2
        assert "FOREIGN_SENTINEL" not in json.dumps(projection)
        assert projection["scope"]["repository_provenance"] == "unverified"
        with pytest.raises(explorer.ExplorerError) as caught:
            _read(source)
        assert caught.value.code == "live_source"
        assert _tree(tmp_path) == before
        assert writer.execute("SELECT count(*) FROM events").fetchone()[0] == 3


class _RenderedHTML(HTMLParser):
    def __init__(self, document):
        super().__init__(convert_charrefs=True)
        self.tags = []
        self.inline = {}
        self.current = None
        self.feed(document.decode("utf-8"))

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs))
        if tag in ("script", "style"):
            assert tag not in self.inline
            self.current = tag
            self.inline[tag] = ""

    def handle_data(self, data):
        if self.current:
            self.inline[self.current] += data

    def handle_endtag(self, tag):
        if tag == self.current:
            self.current = None


@requires_projection
def test_render_offline_document_escapes_payload_and_hashes_exact_inline_assets(tmp_path):
    hostile = '</script><img src="https://evil.invalid/x" onerror="alert(1)"> & \u202e \u2028 \u2029'
    snapshot = _legacy_snapshot(tmp_path / "closed.sqlite", [
        _event("local", reason=hostile, actor="مرحبا"),
        _event("revision", kind="supersede", supersedes="local", minute=1),
        _event("foreign", project="other", reason="FOREIGN_SENTINEL"),
        _event("foreign-link", kind="supersede", supersedes="foreign", minute=2),
    ])
    projection = _read(snapshot)
    before = _tree(tmp_path)
    document = render_explorer_html(projection)
    assert render_explorer_html(projection) == document
    assert _tree(tmp_path) == before
    assert b"FOREIGN_SENTINEL" not in document
    assert str(snapshot).encode() not in document
    text = document.decode("utf-8")
    assert "&lt;/script&gt;&lt;img" in text
    assert "مرحبا" in text and "\\u202e" in text and "\\u2028" in text and "\\u2029" in text
    assert "\u202e" not in text and "\u2028" not in text and "\u2029" not in text
    parser = _RenderedHTML(document)
    assert set(parser.inline) == {"script", "style"}
    csp = [attrs["content"] for tag, attrs in parser.tags
           if tag == "meta" and attrs.get("http-equiv") == "Content-Security-Policy"][0]
    for tag in ("script", "style"):
        digest = base64.b64encode(hashlib.sha256(parser.inline[tag].encode()).digest()).decode()
        assert f"{tag}-src 'sha256-{digest}'" in csp
    assert "default-src 'none'" in csp and "connect-src 'none'" in csp
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
    for tag, attrs in parser.tags:
        assert tag not in {"img", "iframe", "object", "embed", "link", "form"}
        assert not any(k.startswith("on") or k == "style" for k in attrs)
        assert not any(k in attrs for k in ("src", "srcset", "action"))
        if "href" in attrs:
            assert attrs["href"].startswith("#")
    assert "innerHTML" not in parser.inline["script"]
    assert "textContent" in parser.inline["script"]
    assert "eval(" not in parser.inline["script"]


@requires_projection
def test_render_graph_table_and_explicit_edge_use_identical_records(tmp_path):
    snapshot = _legacy_snapshot(tmp_path / "closed.sqlite", [
        _event("a", minute=1),
        _event("revision-a", kind="supersede", supersedes="a", minute=2),
        _event("unresolved", kind="supersede", supersedes="outside-scope", minute=3),
        _event("unrelated", kind="modify", entity="elsewhere", minute=4),
    ])
    projection = _read(snapshot, entities=("app.token",))
    document = render_explorer_html(projection)
    parser = _RenderedHTML(document)
    rows = [attrs for tag, attrs in parser.tags if tag == "tr" and "data-record" in attrs]
    nodes = [attrs for tag, attrs in parser.tags if tag == "g" and "data-record" in attrs]
    seams = [attrs for tag, attrs in parser.tags if tag == "path" and "data-source" in attrs]
    assert [a["data-record"] for a in rows] == [a["data-record"] for a in nodes] == ["0", "1", "2"]
    assert len(seams) == 1 and seams[0]["data-source"] == "1" and seams[0]["data-target"] == "2"
    assert all(a["data-category"] in {"negative", "revision", "other"} for a in rows)
    assert {a["id"] for a in rows} == {
        attrs["data-row"] for tag, attrs in parser.tags if tag == "a" and "data-row" in attrs
    }
    assert b"outside-scope" not in document and b"elsewhere" not in document
    assert b"Unresolved reference" in document
    assert b"Recorded supersession" in document
    revision_links = [attrs for tag, attrs in parser.tags
                      if tag == "a" and "data-revision-target" in attrs]
    assert revision_links == [{"href": "#record-2", "data-revision-target": "record-2"}]
    assert "Temporary exact-record exception" in document.decode()
    assert "exceptionKey = target; applyFilter();" in parser.inline["script"]
    assert "Filters cleared to reveal linked record." not in parser.inline["script"]
    assert b"<noscript>" in document and b"<table>" in document


@requires_projection
def test_render_states_omissions_and_truncated_field_labels(tmp_path):
    snapshot = _snapshot(tmp_path / "closed.sqlite", [
        _event("a", reason="x" * 6000),
        _event("b", minute=1, reason="y" * 6000),
    ])
    assert b"Selected project has no recorded events" in render_explorer_html(_read(snapshot, "missing"))
    assert b"no events matching the entity filter" in render_explorer_html(
        _read(snapshot, entities=("not-matching",))
    )
    document = render_explorer_html(_read(snapshot, limit=1))
    assert b"1 shown / 2 matching" in document
    assert b"1 omitted by row limit" in document
    assert b"Truncated fields: reasoning" in document
    assert b"Recorded evidence markers: 1 shown, 1 omitted" in document


@requires_projection
def test_renderer_refuses_inconsistent_or_extra_row_data_and_enforces_cap(tmp_path, monkeypatch):
    from selvedge import explorer_render

    snapshot = _snapshot(tmp_path / "closed.sqlite", [
        _event("a", minute=1),
        _event("b", kind="supersede", supersedes="a", minute=2),
    ])
    good = _read(snapshot)
    for mutate in (
        lambda p: p.update({"format": "unknown"}),
        lambda p: p.update({"shown": 100}),
        lambda p: p["events"][0].update({"raw_foreign_target": "FOREIGN"}),
        lambda p: p["links"][0].update({"to": "foreign"}),
        lambda p: p["events"][0].update({"reasoning": "x" * 5000}),
        lambda p: p["events"][0].update({"entity_path": "elsewhere", "change_type": "unknown"}),
    ):
        copy = deepcopy(good)
        mutate(copy)
        with pytest.raises(ExplorerRenderError) as caught:
            render_explorer_html(copy)
        assert "FOREIGN" not in str(caught.value)
    monkeypatch.setattr(explorer_render, "MAX_HTML_BYTES", 100)
    with pytest.raises(ExplorerRenderError):
        render_explorer_html(good)
