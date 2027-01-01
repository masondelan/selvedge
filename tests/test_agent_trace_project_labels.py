"""Explicit native Agent Trace links must not join distinct project labels."""

import copy
import json
import sqlite3
from contextlib import closing

import pytest
from click.testing import CliRunner

from selvedge import ChangeEvent, SelvedgeStorage, chain
from selvedge.cli import cli
from selvedge.exporters.agent_trace import (
    SELVEDGE_NS,
    events_to_trace_records,
    trace_records_to_events,
)

TARGET = "00000000-0000-4000-8000-000000000001"
MARKER = "00000000-0000-4000-8000-000000000002"
UNRELATED = "00000000-0000-4000-8000-000000000003"


class _EarlierRelease(SelvedgeStorage):
    """Writes links the way 0.3.22 did. Current writers refuse these."""

    _check_supersede_links = staticmethod(lambda conn, events: None)


def _trace(tmp_path, target_project, marker_project, *, collapsed=False, parent=False):
    path = "users.email" if parent else "src/x.py::f"
    entity_type = "column" if parent else "function"
    source = _EarlierRelease(tmp_path / "sender.db")
    source.log_event_batch([
        ChangeEvent(id=TARGET, entity_path=path, entity_type=entity_type,
                    timestamp="2026-11-01T00:00:00Z", change_type="reject",
                    project=target_project, session_id="one", reasoning="rejected"),
        ChangeEvent(id=MARKER, entity_path="users" if parent else path, entity_type=entity_type,
                    timestamp="2026-11-02T00:00:00Z", change_type="supersede",
                    project=marker_project, session_id="one", reasoning="revisit",
                    supersedes=TARGET),
        ChangeEvent(id=UNRELATED, entity_path="unrelated.py", entity_type="file",
                    timestamp="2026-11-03T00:00:00Z", change_type="modify",
                    project=target_project, session_id="one", reasoning="unrelated"),
    ])
    rows = source.get_history(limit=10)
    records = events_to_trace_records(rows, collapse_by_session=collapsed)
    trace = tmp_path / "trace.json"
    trace.write_text(json.dumps(records))
    return records, trace, source


def _snapshot(db):
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as conn:
        return (
            conn.execute("SELECT * FROM events ORDER BY id").fetchall(),
            conn.execute("SELECT * FROM event_chain ORDER BY seq").fetchall(),
            chain.verify_chain(conn),
        )


def _run(monkeypatch, trace, dest, *, override="", preview=False):
    monkeypatch.setenv("SELVEDGE_DB", str(dest))
    monkeypatch.setenv("SELVEDGE_TELEMETRY", "0")
    args = ["import", str(trace), "--format", "agent-trace"]
    if override:
        args += ["--project", override]
    if preview:
        args += ["--json"]
    return CliRunner().invoke(cli, args)


@pytest.mark.parametrize("target_project,marker_project", [
    ("A", "B"), ("", "A"), ("A", ""), ("A", "a"), ("A", "A "),
])
@pytest.mark.parametrize("collapsed", [False, True])
def test_cross_project_explicit_link_rejected_before_override(
    tmp_path, monkeypatch, target_project, marker_project, collapsed
):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    records, trace, source = _trace(tmp_path, target_project, marker_project,
                                    collapsed=collapsed)
    source_before = _snapshot(source.db_path)
    # Freeze both existing and absent receiver effects even when a project
    # override would otherwise relabel the bad link into one project.
    dest = tmp_path / "receiver.db"
    receiver = SelvedgeStorage(dest)
    receiver.log_event(ChangeEvent(entity_path="sentinel.py", change_type="reject",
                                   project="A", reasoning="sentinel"))
    before = _snapshot(dest)
    bytes_before = dest.read_bytes()
    absent = tmp_path / "not-created" / "receiver.db"
    for override in ("", "override"):
        for target in (dest, absent):
            for preview in (False, True):
                result = _run(monkeypatch, trace, target, override=override,
                              preview=preview)
                assert result.exit_code == 2, result.output
                assert "crosses project labels" in result.output
                assert "Traceback" not in result.output
                assert _snapshot(dest) == before
                assert dest.read_bytes() == bytes_before
                assert not absent.parent.exists()
                assert not (tmp_path / "home").exists()
    assert _snapshot(source.db_path) == source_before
    assert before[2]["intact"]
    with pytest.raises(ValueError, match="crosses project labels"):
        trace_records_to_events(records)


@pytest.mark.parametrize("project,override,parent", [
    ("A", "", False), ("", "", False), ("A", "B", False),
    ("", "B", False), ("A", "", True),
])
@pytest.mark.parametrize("collapsed", [False, True])
def test_valid_same_project_links_and_override(
    tmp_path, monkeypatch, project, override, parent, collapsed
):
    records, trace, source = _trace(tmp_path, project, project,
                                    collapsed=collapsed, parent=parent)
    source_before = _snapshot(source.db_path)
    events = trace_records_to_events(records)
    decoded = {e["change_type"]: e for e in events}
    assert decoded["supersede"]["supersedes"] == decoded["reject"]["id"]
    dest = tmp_path / "receiver.db"
    result = _run(monkeypatch, trace, dest, override=override)
    assert result.exit_code == 0, result.output
    receiver = SelvedgeStorage(dest, read_only=True)
    rows = {r["change_type"]: r for r in receiver.get_history(limit=10)}
    assert len(rows) == 3
    assert rows["supersede"]["supersedes"] == rows["reject"]["id"]
    assert {r["project"] for r in rows.values()} == {override or project}
    assert {r["reasoning"] for r in rows.values()} == {"rejected", "revisit", "unrelated"}
    if not collapsed:
        assert rows["reject"]["id"] == TARGET
        assert rows["supersede"]["id"] == MARKER
        assert rows["modify"]["id"] == UNRELATED
    assert _snapshot(dest)[2]["intact"]
    assert _snapshot(source.db_path) == source_before


@pytest.mark.parametrize("collapsed", [False, True])
def test_cross_project_unlinked_and_markerless_legacy_unchanged(
    tmp_path, monkeypatch, collapsed
):
    records, trace, _ = _trace(tmp_path, "A", "B", collapsed=collapsed)
    # Native idless supersede remains explicitly null (no target identity).
    native = copy.deepcopy(records)
    for record in native:
        meta = record["metadata"][SELVEDGE_NS]
        for entry in meta.get("events", [meta]):
            if "supersedes" in entry:
                entry["supersedes"] = None
    # Legacy input has no governing explicit target to validate.
    legacy = copy.deepcopy(records)
    for record in legacy:
        meta = record["metadata"][SELVEDGE_NS]
        for entry in meta.get("events", [meta]):
            for key in ("event_id", "supersedes", "event_timestamp"):
                entry.pop(key, None)
    for name, bundle in (("native-null", native), ("legacy", legacy)):
        trace.write_text(json.dumps(bundle))
        dest = tmp_path / f"{name}.db"
        result = _run(monkeypatch, trace, dest)
        assert result.exit_code == 0, result.output
        rows = SelvedgeStorage(dest, read_only=True).get_history(limit=10)
        assert {r["project"] for r in rows} == {"A", "B"}
        assert all(not r["supersedes"] for r in rows)
        assert _snapshot(dest)[2]["intact"]


def test_foreign_unlinked_trace_import_unchanged(tmp_path, monkeypatch):
    trace = tmp_path / "foreign.json"
    trace.write_text(json.dumps({
        "version": "0.1.0",
        "id": TARGET,
        "timestamp": "2026-11-01T00:00:00Z",
        "files": [{"path": "src/x.py", "conversations": []}],
    }))
    dest = tmp_path / "receiver.db"
    result = _run(monkeypatch, trace, dest, override="B")
    assert result.exit_code == 0, result.output
    rows = SelvedgeStorage(dest, read_only=True).get_history(limit=10)
    assert len(rows) == 1
    assert rows[0]["project"] == "B" and rows[0]["change_type"] == "modify"
    assert not rows[0]["supersedes"]
    assert _snapshot(dest)[2]["intact"]
