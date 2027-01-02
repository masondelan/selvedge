"""History receipts describe completed reads, not tool dispatch."""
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

_ROOT = Path(__file__).resolve().parents[1]
_ENTITY = "fixture.item"
_INVALID = "synthetic-private-history-since"
_FAILURE = "synthetic-private-history-lookup"
_OVERFLOW = "9999999999999999999999999999999d"
_DRIVER = """
from importlib import import_module
server = import_module("selvedge.server")
def fail(self, *args, **kwargs):
    raise RuntimeError("synthetic-private-history-lookup")
server.SelvedgeStorage.get_history = fail
server.main()
"""


@pytest.fixture
def store(tmp_path):
    storage = SelvedgeStorage(tmp_path / "history.db")
    storage.log_event(ChangeEvent(
        entity_path=_ENTITY, change_type="add",
        timestamp="2000-01-01T00:00:00Z", project="fixture",
        changeset_id="fixture-set",
    ))
    env = dict(os.environ)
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


def _server(store, *, fail=False):
    directory, _, env = store
    args = ["-c", _DRIVER] if fail else ["-m", "selvedge.server"]
    return StdioServerParameters(
        command=sys.executable, args=args, env=env, cwd=str(directory),
    )


def test_mcp_history_records_completed_or_failed_lookup(store):
    asyncio.run(_check_mcp_history(store))


async def _check_mcp_history(store):
    _, storage, _ = store
    expected_error = (
        f"could not parse {_INVALID!r} as a relative time "
        "(e.g. '7d', '24h', '15m', '5mo', '1y') or ISO 8601 timestamp"
    )
    async with stdio_client(_server(store)) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            bad = await session.call_tool("history", arguments={
                "entity_path": _ENTITY, "since": _INVALID,
            })
            assert not bad.isError
            assert _payload(bad) == [{"error": expected_error}]
            bad = await session.call_tool("history", arguments={
                "entity_path": _ENTITY, "since": " ",
            })
            assert not bad.isError
            assert _payload(bad) == [{"error": "time string is empty"}]
            bad = await session.call_tool("history", arguments={
                "entity_path": _ENTITY, "since": _OVERFLOW,
            })
            assert bad.isError
            bad = await session.call_tool("history", arguments={
                "entity_path": _ENTITY, "limit": 0,
            })
            assert bad.isError  # SDK rejects before dispatch; no receipt.
            miss = await session.call_tool("history", arguments={
                "entity_path": "missing.item",
            })
            assert not miss.isError
            assert _payload(miss) == []
            found = await session.call_tool("history", arguments={
                "entity_path": _ENTITY, "project": "fixture",
                "changeset_id": "fixture-set", "since": "1999-01-01",
            })
            assert not found.isError
            assert [row["entity_path"] for row in _payload(found)] == [_ENTITY]

    async with stdio_client(_server(store, fail=True)) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            failed = await session.call_tool("history", arguments={
                "entity_path": _ENTITY,
            })
            assert failed.isError

    assert _receipts(storage) == [
        ("history", _ENTITY, 0, "invalid_since", ""),
        ("history", _ENTITY, 0, "invalid_since", ""),
        ("history", _ENTITY, 0, "lookup_failed", ""),
        ("history", "missing.item", 1, "", ""),
        ("history", _ENTITY, 1, "", ""),
        ("history", _ENTITY, 0, "lookup_failed", ""),
    ]
    for marker in (_INVALID, _OVERFLOW, _FAILURE):
        assert marker not in repr(_receipts(storage))


def test_cli_history_json_preserves_no_receipt_behavior(store):
    directory, storage, env = store

    def cli(*args):
        return subprocess.run(
            [sys.executable, "-c", "from selvedge.cli import cli; cli()",
             "history", "--json", *args],
            capture_output=True, text=True, timeout=15, cwd=directory, env=env,
        )

    miss = cli("--entity", "missing.item")
    assert miss.returncode == 0 and json.loads(miss.stdout) == []
    found = cli("--entity", _ENTITY)
    assert found.returncode == 0
    assert [row["entity_path"] for row in json.loads(found.stdout)] == [_ENTITY]
    bad = cli("--entity", _ENTITY, "--since", _INVALID)
    assert bad.returncode == 2
    assert "could not parse" in bad.stderr
    assert _receipts(storage) == []
