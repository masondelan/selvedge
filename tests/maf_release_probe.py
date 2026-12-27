"""Synthetic direct FunctionTool test, never an agent or provider client."""

import asyncio
import json
import os
import socket
import sys
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path

TOOLS = {
    "log_change", "prior_attempts", "blame", "diff", "history",
    "changeset", "search", "stale_decisions",
}
GUARD = """
import os, socket, sys
from pathlib import Path
def deny_network(event, args):
    blocked = event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}
    if event == "socket.__new__":
        family = args[1]
        blocked = family in {socket.AF_INET, socket.AF_INET6}
    if blocked:
        Path(os.environ["MAF_PROBE_BLOCKED"]).touch()
        raise PermissionError("External network disabled for synthetic probe")
sys.addaudithook(deny_network)
"""
SERVER = GUARD + """
from importlib.metadata import version
assert version("selvedge") == "0.3.22"
assert version("mcp") == "1.30.0"
Path(os.environ["MAF_PROBE_PID"]).write_text(str(os.getpid()))
from selvedge.server import main
main()
"""


def local_guard(event, args):
    blocked = event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}
    if event == "socket.__new__":
        blocked = args[1] in {socket.AF_INET, socket.AF_INET6}
    if blocked:
        Path(os.environ["MAF_PROBE_BLOCKED"]).touch()
        raise PermissionError("External network disabled for synthetic probe")


def parse(result):
    assert not result.is_error
    value = result.structured_content
    if value is None:
        # Supported older MCP servers can return a single JSON text item.
        assert len(result.content) == 1 and result.content[0].type == "text"
        value = json.loads(result.content[0].text)
    if isinstance(value, dict) and set(value) == {"result"}:
        value = value["result"]
    return json.dumps(value)


async def call(tool, name, **arguments):
    functions = {f.name: f for f in tool.functions}
    result = await functions[name].invoke(arguments=arguments, skip_parsing=True)
    if isinstance(result, list):
        # Some framework result adapters may normalize a raw string to Content.
        assert len(result) == 1 and result[0].type == "text"
        result = result[0].text
    assert isinstance(result, str)
    return json.loads(result)


async def log(tool, entity, change_type, reasoning, **extra):
    row = await call(
        tool, "log_change", entity_path=entity, entity_type="column",
        change_type=change_type, reasoning=reasoning, **extra,
    )
    assert row["status"] == "logged" and row["id"] and not row["error"], row
    return row


async def recall(tool, entity):
    rows = await call(tool, "prior_attempts", entity_path=entity)
    assert isinstance(rows, list)
    assert all("id" in row and "outcome" in row for row in rows), rows
    return {row["id"]: row for row in rows}


@asynccontextmanager
async def session(server, root, project, n, protocols, pids):
    from agent_framework import FunctionTool, MCPStdioTool
    from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS

    project_dir = root / project
    project_dir.mkdir(exist_ok=True)
    home = project_dir / "home"
    home.mkdir(exist_ok=True)
    pid_file = project_dir / f"pid-{n}"
    blocked = project_dir / f"blocked-{n}"
    env = {
        "HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
        "TMPDIR": str(project_dir), "SELVEDGE_DB": str(project_dir / "history.db"),
        "SELVEDGE_NO_TELEMETRY": "1", "SELVEDGE_TELEMETRY": "0",
        "SELVEDGE_NO_UPDATE_CHECK": "1", "OTEL_SDK_DISABLED": "true",
        "MAF_PROBE_PID": str(pid_file), "MAF_PROBE_BLOCKED": str(blocked),
    }
    tool = MCPStdioTool(
        name="selvedge", command=str(server), args=["-I", "-c", SERVER],
        env=env, load_prompts=False, parse_tool_results=parse, request_timeout=20,
    )
    async with tool:
        assert len(tool.functions) == 8
        assert {f.name for f in tool.functions} == TOOLS
        assert all(isinstance(f, FunctionTool) for f in tool.functions)
        # Test-only introspection of pinned framework-owned connection. Reports
        # negotiation state, not a wire-method receipt.
        conn = tool._connection
        assert conn is not None and conn.is_framework_owned and conn.client is not None
        client = conn.client
        assert client.mode == "auto"
        assert client.protocol_version in HANDSHAKE_PROTOCOL_VERSIONS
        assert client.session.initialize_result is not None
        assert client.session.discover_result is None
        assert client.server_info is not None and client.server_info.name == "selvedge"
        protocols.append(client.protocol_version)
        pid = int(pid_file.read_text())
        pids.append(pid)
        yield tool
    assert not tool.is_connected
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        pass
    else:
        raise AssertionError("Framework-owned server process is still alive")
    assert not blocked.exists(), "Server tried a blocked network operation"


async def main(server, root):
    assert version("agent-framework-core") == "1.29.0"
    assert version("mcp") == "2.4.1"
    os.environ["MAF_PROBE_BLOCKED"] = str(root / "client-network-attempt")
    sys.addaudithook(local_guard)
    protocols, pids = [], []
    entity = "orders.format"
    near = "ordersx.format"
    async with session(server, root, "project-a", 1, protocols, pids) as a:
        first = await log(a, entity, "reject", "Reject TSV because current export consumers require CSV.")
        other = await log(a, near, "reject", "Separate namespace rejects a different format.")
    async with session(server, root, "project-b", 1, protocols, pids) as b:
        conflict = await log(b, entity, "reject", "Reject CSV because this project's consumers require TSV.")
        assert set(await recall(b, "orders")) == {conflict["id"]}
    async with session(server, root, "project-a", 2, protocols, pids) as a:
        rows = await recall(a, "orders")
        assert set(rows) == {first["id"]}  # dotted descendant, not near-match or project B
        assert rows[first["id"]]["outcome"] == "rejected"
        assert "require CSV" in rows[first["id"]]["reasoning"]
        assert set(await recall(a, "ordersx")) == {other["id"]}
        reopen = await log(
            a, entity, "supersede", "Reopen TSV because consumers now accept either format.",
            supersedes=first["id"],
        )
        assert reopen["supersedes"] == first["id"]
    async with session(server, root, "project-b", 2, protocols, pids) as b:
        rows = await recall(b, "orders")
        assert set(rows) == {conflict["id"]}
        assert rows[conflict["id"]]["outcome"] == "rejected"
        assert "require TSV" in rows[conflict["id"]]["reasoning"]
    async with session(server, root, "project-a", 3, protocols, pids) as a:
        rows = await recall(a, "orders")
        assert first["id"] in rows
        assert rows[first["id"]]["outcome"] == "reopened", rows
        assert rows[first["id"]]["superseded_by"] == reopen["id"]
        assert conflict["id"] not in rows
        assert set(await recall(a, "ordersx")) == {other["id"]}
    assert len(pids) == len(set(pids)) == 5
    assert len(set(protocols)) == 1
    assert not (root / "client-network-attempt").exists()
    assert (root / "project-a" / "history.db").is_file()
    assert (root / "project-b" / "history.db").is_file()
    print("MAF_PROBE_PASS " + json.dumps({
        "framework": "1.29.0", "client_sdk": "2.4.1", "server_sdk": "1.30.0",
        "selvedge": "0.3.22", "tools": sorted(TOOLS), "sessions": len(pids),
        "closed_processes": len(pids), "negotiated_protocols": protocols,
        "mode": "auto", "initialize_result": True, "discover_result": False,
        "discrete_db_isolation": True, "dotted_prefix": True,
        "stable_restart_ids": True, "targeted_supersede": True,
        "python_network_guard_attempts": 0, "provider_clients": 0,
    }))


if __name__ == "__main__":
    assert len(sys.argv) == 3
    asyncio.run(main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()))
