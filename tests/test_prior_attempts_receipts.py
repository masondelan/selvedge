"""Only completed recall may satisfy the pre-edit acknowledgement or active use."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from selvedge.models import ChangeEvent
from selvedge.storage import SelvedgeStorage
from tests.test_mcp_protocol import _payload

_PATH = "users.auth_token"
_FAILURE_MARKER = "synthetic private fixture exception"
_ROOT = Path(__file__).resolve().parents[1]
_DRIVER = """
import sys
from importlib import import_module
kind = sys.argv.pop(1)
module = import_module('selvedge.' + kind)
def fail(*args, **kwargs):
    raise RuntimeError('synthetic private fixture exception')
module.prior_attempts_payload = fail
module.prior_attempts_report = fail
(module.main if kind == 'server' else module.cli)()
"""


@pytest.fixture
def fixture(tmp_path):
    (tmp_path / ".selvedge").mkdir()
    storage = SelvedgeStorage(tmp_path / ".selvedge" / "selvedge.db")
    storage.log_event(ChangeEvent(
        entity_path=_PATH, change_type="reject",
        timestamp="2000-01-01T00:00:00Z", revisit_after="2000-01-02",
        reasoning="A previously rejected token strategy in this synthetic fixture.",
    ))
    env = dict(os.environ)
    env.pop("SELVEDGE_HOOK_DISABLE", None)
    env.update({
        "HOME": str(tmp_path), "USERPROFILE": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path), "PYTHONPATH": str(_ROOT),
        "SELVEDGE_DB": str(storage.db_path), "SELVEDGE_QUIET": "1",
        "SELVEDGE_LOG_LEVEL": "ERROR", "SELVEDGE_NO_TELEMETRY": "1",
        "SELVEDGE_TELEMETRY": "0", "SELVEDGE_NO_UPDATE_CHECK": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    return tmp_path, storage, env


def _receipts(storage):
    with storage._session() as conn:
        return [tuple(row) for row in conn.execute(
            "SELECT tool_name, entity_path, success, error_msg, agent "
            "FROM tool_calls ORDER BY rowid"
        )]


def _hook(fixture):
    directory, _, env = fixture
    payload = {
        "session_id": "ack-receipt-session", "cwd": str(directory),
        "hook_event_name": "PreToolUse", "tool_name": "Edit",
        "tool_input": {
            "file_path": "migrations/0002.sql", "old_string": "",
            "new_string": "ALTER TABLE users ADD COLUMN auth_token TEXT;",
        },
    }
    return subprocess.run(
        [sys.executable, "-m", "selvedge.hooks.cli", "pretooluse"],
        input=json.dumps(payload), text=True, capture_output=True, timeout=15,
        cwd=directory, env=env,
    )


def _is_blocked(fixture):
    result = _hook(fixture)
    assert result.returncode == 2, result
    assert "blocked" in result.stderr and _PATH in result.stderr


def _is_allowed(fixture):
    result = _hook(fixture)
    assert result.returncode == 0, result


def _stale(storage):
    return storage.get_stale_decisions(now="2001-01-01T00:00:00Z")


def _cli(fixture, args, *, fail=False):
    directory, _, env = fixture
    driver = ["-c", _DRIVER, "cli"] if fail else ["-c", "from selvedge.cli import cli; cli()"]
    return subprocess.run(
        [sys.executable, *driver, "prior-attempts", *args],
        capture_output=True, text=True, timeout=15, cwd=directory, env=env,
    )


def _server(fixture, *, fail=False):
    directory, _, env = fixture
    driver = ["-c", _DRIVER, "server"] if fail else ["-m", "selvedge.server"]
    return StdioServerParameters(command=sys.executable, args=driver, env=env, cwd=str(directory))


@pytest.mark.parametrize("output_format", ["rows", "report-v1"])
def test_mcp_invalid_and_failed_recall_cannot_acknowledge(fixture, output_format):
    asyncio.run(_check_mcp_receipts(fixture, output_format))


async def _check_mcp_receipts(fixture, output_format):
    _, storage, _ = fixture
    _is_blocked(fixture)
    assert _stale(storage) == []
    async with stdio_client(_server(fixture)) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            bad = await session.call_tool("prior_attempts", arguments={
                "entity_path": _PATH, "min_confidence": "wrong",
            })
            assert not bad.isError
            assert _payload(bad) == [{"error": "min_confidence must be 'proximity_high' or 'proximity_low'"}]
            bad = await session.call_tool("prior_attempts", arguments={
                "entity_path": _PATH, "output_format": "wrong",
            })
            assert not bad.isError
            assert _payload(bad) == [{"error": "output_format must be 'rows' or 'report-v1'"}]
            bad = await session.call_tool("prior_attempts", arguments={})
            assert not bad.isError
            assert _payload(bad) == [{"error": "prior_attempts requires entity_path, description, or fuzzy"}]
            bad = await session.call_tool("prior_attempts", arguments={
                "entity_path": _PATH, "limit": 0,
            })
            assert bad.isError  # SDK rejects before the Python function runs.
    _is_blocked(fixture)
    assert _stale(storage) == []
    async with stdio_client(_server(fixture, fail=True)) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            result = await session.call_tool("prior_attempts", arguments={
                "entity_path": _PATH, "output_format": output_format,
            })
            assert result.isError
    assert _receipts(storage) == [
        ("prior_attempts", _PATH, 0, "invalid_min_confidence", ""),
        ("prior_attempts", _PATH, 0, "invalid_output_format", ""),
        ("prior_attempts", "", 0, "missing_query", ""),
        ("prior_attempts", _PATH, 0, "lookup_failed", ""),
    ]
    assert _FAILURE_MARKER not in repr(_receipts(storage))
    assert storage.get_tool_query_paths("prior_attempts") == []
    _is_blocked(fixture)
    assert _stale(storage) == []
    async with stdio_client(_server(fixture)) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            miss = await session.call_tool("prior_attempts", arguments={
                "entity_path": "missing.path", "output_format": output_format,
            })
            result = await session.call_tool("prior_attempts", arguments={
                "entity_path": _PATH, "output_format": output_format,
            })
            assert not miss.isError and not result.isError
            missed = _payload(miss)
            value = _payload(result)
            if output_format == "report-v1":
                assert missed["attempts"] == [] and missed["query_status"] == "no_match"
                assert value["integrity"]["status"] == "intact"
                value = value["attempts"]
            else:
                assert missed == []
            assert len(value) == 1
            assert value[0]["outcome"] == "rejected"
    assert _receipts(storage)[-2:] == [
        ("prior_attempts", "missing.path", 1, "", ""),
        ("prior_attempts", _PATH, 1, "", ""),
    ]
    assert set(storage.get_tool_query_paths("prior_attempts")) == {_PATH, "missing.path"}
    _is_allowed(fixture)
    assert [r["entity_path"] for r in _stale(storage)] == [_PATH]


@pytest.mark.parametrize("flags", [[], ["--json"], ["--json-report"]])
def test_cli_invalid_and_failed_recall_cannot_acknowledge(fixture, flags):
    _, storage, _ = fixture
    _is_blocked(fixture)
    for args in ([_PATH, "--window", "not-a-duration"], [_PATH, "--limit", "0"],
                 [_PATH, "--limit", "-1"], [_PATH, "--json", "--json-report"], []):
        assert _cli(fixture, args).returncode == 2
    # Existing CLI validation errors occur before opening storage.
    assert _receipts(storage) == []
    failed = _cli(fixture, [_PATH, *flags], fail=True)
    assert failed.returncode != 0 and _FAILURE_MARKER in failed.stderr
    assert _receipts(storage) == [("prior_attempts", _PATH, 0, "lookup_failed", "cli")]
    _is_blocked(fixture)
    assert _stale(storage) == []
    miss = _cli(fixture, ["missing.path", *flags])
    found = _cli(fixture, [_PATH, *flags])
    assert miss.returncode == found.returncode == 0
    if "--json-report" in flags:
        assert json.loads(miss.stdout)["attempts"] == []
        assert json.loads(found.stdout)["attempts"][0]["outcome"] == "rejected"
    elif "--json" in flags:
        assert json.loads(miss.stdout) == []
        assert json.loads(found.stdout)[0]["outcome"] == "rejected"
    else:
        assert "No prior attempts found" in miss.stdout
        assert "rejected" in found.stdout
    assert _receipts(storage)[-2:] == [
        ("prior_attempts", "missing.path", 1, "", "cli"),
        ("prior_attempts", _PATH, 1, "", "cli"),
    ]
    _is_allowed(fixture)
    assert [r["entity_path"] for r in _stale(storage)] == [_PATH]


def test_failed_read_receipts_ignored_legacy_success_retained(fixture):
    _, storage, _ = fixture
    for tool in ("prior_attempts", "blame", "diff"):
        storage.record_tool_call(tool, entity_path=_PATH, success=False, error_msg="fixture")
    assert _stale(storage) == []
    assert storage.get_tool_query_paths("prior_attempts") == []
    _is_blocked(fixture)
    # A historical row written before the caller specified success explicitly.
    # Existing success=1 is not retroactively distinguishable or revoked.
    with storage._session() as conn:
        from selvedge.timeutil import utc_now_iso
        conn.execute(
            "INSERT INTO tool_calls(id,timestamp,tool_name,entity_path) VALUES(?,?,?,?)",
            ("legacy", utc_now_iso(), "prior_attempts", _PATH),
        )
    assert storage.get_tool_query_paths("prior_attempts") == [_PATH]
    _is_allowed(fixture)
    assert [r["entity_path"] for r in _stale(storage)] == [_PATH]
