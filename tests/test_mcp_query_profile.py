"""Private synthetic protocol checks for the fixed query-only MCP profile."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

_QUERY_TOOLS = {
    "diff", "blame", "history", "changeset", "search", "prior_attempts",
    "stale_decisions",
}
_ENTITY = "export.py::export"
_EVENT = {
    "entity_path": _ENTITY,
    "entity_type": "function",
    "change_type": "reject",
    "reasoning": "Downstream importer previously rejected TSV.",
    "changeset_id": "export-format",
}


def _env(db: Path, profile: str | None = None) -> dict[str, str]:
    env = {
        **os.environ,
        "SELVEDGE_DB": str(db),
        "SELVEDGE_QUIET": "1",
        "SELVEDGE_LOG_LEVEL": "ERROR",
        "SELVEDGE_NO_TELEMETRY": "1",
        "SELVEDGE_NO_UPDATE_CHECK": "1",
    }
    env.pop("SELVEDGE_MCP_PROFILE", None)
    if profile is not None:
        env["SELVEDGE_MCP_PROFILE"] = profile
    return env


def _params(
    db: Path, profile: str | None = None, args: tuple[str, ...] = (),
) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "selvedge.server", *args],
        env=_env(db, profile),
    )


async def _raw_call(session: ClientSession, name: str, arguments: dict):
    # No ClientSession.call_tool() discovery or result-schema cache: send the
    # protocol request directly, proving server denial for a hidden tool.
    return await session.send_request(
        types.ClientRequest(types.CallToolRequest(
            params=types.CallToolRequestParams(name=name, arguments=arguments),
        )),
        types.CallToolResult,
    )


def _rows(db: Path) -> tuple[list, list]:
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
        return (
            conn.execute("SELECT * FROM events ORDER BY id").fetchall(),
            conn.execute("SELECT * FROM tool_calls ORDER BY id").fetchall(),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("profile,args", [
    ("query-only", ()),
    (None, ("--query-only",)),
    ("query-only", ("--query-only",)),
])
async def test_query_only_denies_raw_writer_before_discovery(
    tmp_path, profile, args,
):
    db = tmp_path / "missing-parent" / "history.db"
    async with stdio_client(_params(db, profile, args)) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            assert init.serverInfo.name == "selvedge"
            assert init.instructions and "immutable" in init.instructions
            assert "WHEN TO CALL log_change" not in init.instructions
            for name in ("log_change", "LOG_CHANGE", "unknown_writer"):
                denied = await _raw_call(session, name, _EVENT)
                assert denied.isError
                assert name in denied.content[0].text
            tools = await session.list_tools()
            assert {tool.name for tool in tools.tools} == _QUERY_TOOLS
            assert all(tool.annotations.readOnlyHint for tool in tools.tools)
            denied = await _raw_call(session, "log_change", _EVENT)
            assert denied.isError
    # No tool ran, not even storage setup or a tool-call audit record.
    assert not db.parent.exists()


@pytest.mark.parametrize("profile,args", [
    ("", ()),
    ("QUERY-ONLY", ()),
    ("query-only ", ()),
    ("wrong", ("--query-only",)),
    ("full", ("--query-only",)),
    (None, ("--query-only", "--unexpected")),
    (None, ("--unknown",)),
])
def test_malformed_profile_never_starts(tmp_path, profile, args):
    db = tmp_path / "missing-parent" / "history.db"
    proc = subprocess.run(
        [sys.executable, "-m", "selvedge.server", *args],
        env=_env(db, profile), input="", text=True,
        capture_output=True, timeout=15,
    )
    assert proc.returncode == 2
    assert not proc.stdout
    assert "selvedge-server:" in proc.stderr
    assert not db.parent.exists()


@pytest.mark.asyncio
async def test_query_profile_schema_and_existing_data(tmp_path):
    db = tmp_path / "history.db"
    # Default server remains eight-tool, writable, and exposes old instructions.
    async with stdio_client(_params(db)) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            assert "WHEN TO CALL log_change" in init.instructions
            full = {
                t.name: t.model_dump(by_alias=True, exclude_none=True)
                for t in (await session.list_tools()).tools
            }
            assert full.keys() == _QUERY_TOOLS | {"log_change"}
            result = await session.call_tool("log_change", arguments=_EVENT)
            assert not result.isError
            event_id = result.structuredContent["id"]
            assert event_id
    before = _rows(db)
    assert len(before[0]) == 1
    # Explicit full profile is identical to the default.
    async with stdio_client(_params(db, "full")) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            assert {
                t.name: t.model_dump(by_alias=True, exclude_none=True)
                for t in (await session.list_tools()).tools
            } == full

    # A direct forbidden request against an existing database changes neither
    # decision rows nor local tool-call audit rows.
    async with stdio_client(_params(db, "query-only")) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            assert (await _raw_call(session, "log_change", _EVENT)).isError
    assert _rows(db) == before

    # Query results use identical tool schemas and read the existing data.
    async with stdio_client(_params(db, "query-only")) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            assert {
                t.name: t.model_dump(by_alias=True, exclude_none=True)
                for t in (await session.list_tools()).tools
            } == {name: spec for name, spec in full.items() if name in _QUERY_TOOLS}
            calls = {
                "diff": {"entity_path": _ENTITY},
                "blame": {"entity_path": _ENTITY},
                "history": {"entity_path": _ENTITY},
                "changeset": {"changeset_id": "export-format"},
                "search": {"query": "TSV"},
                "prior_attempts": {"entity_path": _ENTITY},
                "stale_decisions": {},
            }
            for name, arguments in calls.items():
                result = await session.call_tool(name, arguments=arguments)
                assert not result.isError, name
                if name != "stale_decisions":
                    assert event_id in json.dumps(result.structuredContent), name
            assert (await _raw_call(session, "log_change", _EVENT)).isError

    after = _rows(db)
    assert after[0] == before[0]
    # Queries can write access records; the profile is NOT database read-only.
    assert len(after[1]) == len(before[1]) + len(_QUERY_TOOLS)
    assert sum(row[2] == "log_change" for row in after[1]) == 1


@pytest.mark.asyncio
async def test_query_can_initialize_a_new_store(tmp_path):
    db = tmp_path / "new" / "history.db"
    async with stdio_client(_params(db, "query-only")) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            assert not db.exists()
            result = await session.call_tool("history", arguments={})
            assert not result.isError
    assert db.is_file()
    events, audit = _rows(db)
    assert not events
    assert len(audit) == 1
