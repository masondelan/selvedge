"""
End-to-end MCP protocol smoke tests.

Boots the real ``selvedge-server`` subprocess and talks to it over stdio
using the official MCP client SDK. This catches contract drift that the
in-process tool tests in ``test_server.py`` miss — wrong tool registration,
wrong return shapes, broken initialization, etc.

These tests are inherently slower (each spawns a subprocess) but they're
the only way to know the published binary actually responds to a real
agent's MCP traffic.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import Implementation

_EXPECTED_TOOL_NAMES = frozenset({
    "log_change",
    "diff",
    "blame",
    "history",
    "changeset",
    "search",
    "prior_attempts",
    "stale_decisions",
})


@pytest.fixture
def server_params(tmp_path: Path) -> StdioServerParameters:
    """Spawn ``selvedge-server`` against a clean per-test database."""
    db_path = tmp_path / "smoke.db"
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "selvedge.server"],
        env={
            **os.environ,
            "SELVEDGE_DB": str(db_path),
            "SELVEDGE_QUIET": "1",
            # Keep test output clean; structured logs would interleave with
            # JSON-RPC traffic on stderr otherwise.
            "SELVEDGE_LOG_LEVEL": "ERROR",
        },
    )


def _payload(result):
    """
    Extract the typed return value from a CallToolResult.

    FastMCP returns a tool's value in three shapes depending on the
    return annotation:
      - ``list[dict]`` returns → ``structuredContent={"result": [...]}``
        and one TextContent block per element under ``content``.
      - ``TypedDict`` returns (v0.3.3+ on ``log_change`` and ``blame``)
        → ``structuredContent`` IS the dict itself, no ``result`` wrap.
      - Plain ``dict`` returns (no annotated return type) →
        ``structuredContent`` is ``None``; the canonical value lives in
        ``content[0].text`` as a JSON string.

    This helper handles all three so callers don't have to know which
    tool returned which shape.
    """
    if result.structuredContent is not None:
        sc = result.structuredContent
        # List shape: {"result": [...]}
        if isinstance(sc, dict) and set(sc.keys()) == {"result"}:
            return sc["result"]
        # TypedDict shape: the dict itself.
        return sc
    # No structuredContent — fall back to TextContent JSON.
    assert result.content, "tool returned no content"
    return json.loads(result.content[0].text)


# ---------------------------------------------------------------------------
# Initialization + tool discovery
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_server_initializes_and_lists_eight_tools(server_params):
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            assert init.serverInfo.name == "selvedge"

            tools = await session.list_tools()
            names = {t.name for t in tools.tools}
            assert names == _EXPECTED_TOOL_NAMES, (
                f"missing or extra tools — expected {sorted(_EXPECTED_TOOL_NAMES)}, "
                f"got {sorted(names)}"
            )


# ---------------------------------------------------------------------------
# Tool round-trips
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_custom_clients_share_decisions_with_cli(server_params, monkeypatch):
    """Unlisted clients share ordinary history without a setup or hook adapter."""
    from click.testing import CliRunner

    from selvedge.cli import cli

    entity = "custom-workflow/retry-policy"
    actors = ("bespoke-planner/model-a", "in-house-reviewer/model-b")
    for actor in actors:
        async with stdio_client(server_params) as (read, write):
            async with ClientSession(
                read, write, client_info=Implementation(name=actor, version="1.0")
            ) as session:
                await session.initialize()
                result = await session.call_tool("log_change", arguments={
                    "entity_path": entity,
                    "change_type": "reject",
                    "reasoning": "Unbounded retries exhaust the shared request budget.",
                    "agent": actor,
                })
                assert not result.isError
                assert _payload(result)["status"] == "logged"

    # A fresh third client sees both writers through the same protocol.
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(
            read, write, client_info=Implementation(name="custom-reader", version="1.0")
        ) as session:
            await session.initialize()
            result = await session.call_tool("prior_attempts", arguments={"entity_path": entity})
            assert not result.isError
            rows = _payload(result)
            assert {row["agent"] for row in rows} == set(actors)
            assert all(row["outcome"] == "rejected" for row in rows)

    monkeypatch.setenv("SELVEDGE_DB", server_params.env["SELVEDGE_DB"])
    output = CliRunner().invoke(cli, ["prior-attempts", entity, "--json"])
    assert output.exit_code == 0, output.output
    assert json.loads(output.stdout) == rows


@pytest.mark.asyncio
async def test_log_change_round_trip(server_params):
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(
                "log_change",
                arguments={
                    "entity_path": "users.email",
                    "change_type": "add",
                    "reasoning": "Smoke-test event from the MCP protocol suite",
                    "agent": "mcp-smoke",
                },
            )
            assert not result.isError
            payload = _payload(result)
            assert payload["status"] == "logged"
            assert "id" in payload
            # As of v0.3.3 every LogChangeResult key is always present
            # (so the schema validator sees a complete object). Empty list
            # means "reasoning passed the quality validator."
            assert payload["warnings"] == []


@pytest.mark.asyncio
async def test_diff_returns_logged_event(server_params):
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            await session.call_tool("log_change", arguments={
                "entity_path": "users.email",
                "change_type": "add",
                "reasoning": "Seed for the diff smoke test",
            })
            await session.call_tool("log_change", arguments={
                "entity_path": "users.email",
                "change_type": "modify",
                "reasoning": "Second event so diff has multiple rows",
            })

            result = await session.call_tool("diff", arguments={"entity_path": "users.email"})
            payload = _payload(result)
            assert isinstance(payload, list)
            assert len(payload) == 2


@pytest.mark.asyncio
async def test_blame_returns_most_recent(server_params):
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            await session.call_tool("log_change", arguments={
                "entity_path": "payments.amount",
                "change_type": "add",
                "reasoning": "Initial event for blame smoke test",
            })
            result = await session.call_tool("blame", arguments={"entity_path": "payments.amount"})
            payload = _payload(result)
            assert payload["entity_path"] == "payments.amount"
            assert payload["change_type"] == "add"


@pytest.mark.asyncio
async def test_history_filters_by_entity(server_params):
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            await session.call_tool("log_change", arguments={
                "entity_path": "users.email",
                "change_type": "add",
                "reasoning": "Event for the users entity in history smoke test",
            })
            await session.call_tool("log_change", arguments={
                "entity_path": "orders.total",
                "change_type": "add",
                "reasoning": "Event for the orders entity in history smoke test",
            })

            result = await session.call_tool("history", arguments={"entity_path": "users"})
            payload = _payload(result)
            paths = {row["entity_path"] for row in payload if "entity_path" in row}
            assert paths == {"users.email"}


@pytest.mark.asyncio
async def test_changeset_groups_related_events(server_params):
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            cs_id = "smoke-stripe"
            for path in ("payments", "payments.amount", "payments.currency"):
                await session.call_tool("log_change", arguments={
                    "entity_path": path,
                    "change_type": "add",
                    "reasoning": f"Adding {path} as part of stripe-billing smoke test",
                    "changeset_id": cs_id,
                })

            result = await session.call_tool("changeset", arguments={"changeset_id": cs_id})
            payload = _payload(result)
            assert {row["entity_path"] for row in payload} == {
                "payments", "payments.amount", "payments.currency",
            }


@pytest.mark.asyncio
async def test_search_finds_by_reasoning(server_params):
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            await session.call_tool("log_change", arguments={
                "entity_path": "users.stripe_customer_id",
                "change_type": "add",
                "reasoning": "Stripe billing integration for paid users",
            })
            await session.call_tool("log_change", arguments={
                "entity_path": "users.email",
                "change_type": "add",
                "reasoning": "Standard email field for auth flow",
            })

            result = await session.call_tool("search", arguments={"query": "stripe"})
            payload = _payload(result)
            paths = {row["entity_path"] for row in payload}
            assert paths == {"users.stripe_customer_id"}


# ---------------------------------------------------------------------------
# Reasoning-quality warnings surface in the response payload
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_log_change_returns_warnings_for_short_reasoning(server_params):
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("log_change", arguments={
                "entity_path": "users.email",
                "change_type": "add",
                "reasoning": "n/a",
            })
            payload = _payload(result)
            assert payload["status"] == "logged"
            assert "warnings" in payload
            assert any("generic" in w for w in payload["warnings"])


# ---------------------------------------------------------------------------
# v0.3.7 — prior_attempts + the log_change rename extension over real stdio
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_prior_attempts_round_trip(server_params):
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            await session.call_tool("log_change", arguments={
                "entity_path": "users.token",
                "change_type": "add",
                "reasoning": "Tried a per-user token column for SSO.",
            })
            await session.call_tool("log_change", arguments={
                "entity_path": "users.token",
                "change_type": "remove",
                "reasoning": "Reverted: SSO moved to short-lived JWTs.",
            })

            result = await session.call_tool(
                "prior_attempts", arguments={"entity_path": "users.token"}
            )
            payload = _payload(result)
            assert isinstance(payload, list)
            assert len(payload) == 1
            assert payload[0]["outcome"] == "reverted"
            assert payload[0]["confidence"] == "proximity_high"
            assert "JWTs" in payload[0]["outcome_reasoning"]


@pytest.mark.asyncio
async def test_stale_decisions_round_trip(server_params):
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            # A dated architectural decision whose revisit date is already past.
            await session.call_tool("log_change", arguments={
                "entity_path": "users",
                "change_type": "add",
                "entity_type": "table",
                "reasoning": "Created the users table for the auth rewrite.",
                "revisit_after": "2020-01-01",
            })
            # Pure age must NOT surface — no active-use signal yet.
            empty = _payload(
                await session.call_tool("stale_decisions", arguments={})
            )
            assert empty == []

            # A blame query on the entity is the active-use signal.
            await session.call_tool("blame", arguments={"entity_path": "users"})
            payload = _payload(
                await session.call_tool("stale_decisions", arguments={})
            )
            assert isinstance(payload, list)
            assert len(payload) == 1
            row = payload[0]
            assert row["entity_path"] == "users"
            assert row["active_use_signals"] == ["queried"]
            assert row["revisit_due"].startswith("2020-01-01")
            assert row["days_overdue"] >= 1
            assert "active" in row["stale_reason"]


@pytest.mark.asyncio
async def test_log_change_rename_dual_event_round_trip(server_params):
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("log_change", arguments={
                "entity_path": "src/auth/session.py::login",
                "change_type": "rename",
                "rename_from": "src/auth.py::login",
                "entity_type": "function",
                "reasoning": "Split auth.py into a package; login moved.",
            })
            assert not result.isError
            assert _payload(result)["status"] == "logged"

            # New path carries the create event with metadata.renamed_from.
            new = _payload(
                await session.call_tool(
                    "blame", arguments={"entity_path": "src/auth/session.py::login"}
                )
            )
            assert new["change_type"] == "create"
            assert new["metadata"]["renamed_from"] == "src/auth.py::login"


def test_rename_reference_does_not_imply_automatic_history_traversal(server_params):
    """The advertised rename contract matches actual stdio path-scoped reads."""
    asyncio.run(_check_rename_reference_contract(server_params))


async def _check_rename_reference_contract(server_params):
    old_path = "src/auth.py::login"
    new_path = "src/auth/session.py::login"
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert {tool.name for tool in tools.tools} == _EXPECTED_TOOL_NAMES
            log = next(tool for tool in tools.tools if tool.name == "log_change")
            rename = log.inputSchema["properties"]["rename_from"]["description"]
            assert "Query the old path separately" in rename
            assert "Reads do not follow that reference" in log.description
            assert "query the old path separately" in log.description

            # Static manifest and actual MCP definitions must agree on the
            # two renamed descriptions, not on unrelated schema fields.
            manifest = json.loads(
                (Path(__file__).resolve().parents[1] / "manifest.json").read_text()
            )
            listed = next(tool for tool in manifest["tools"] if tool["name"] == "log_change")
            assert listed["description"] == log.description
            assert listed["inputSchema"]["properties"]["rename_from"]["description"] == rename

            async def call(tool, **arguments):
                result = await session.call_tool(tool, arguments=arguments)
                assert not result.isError, result
                return _payload(result)

            rejected = await call(
                "log_change", entity_path=old_path, change_type="reject",
                entity_type="function",
                reasoning="Rejected changing authentication; keep the original behavior.",
            )
            renamed = await call(
                "log_change", entity_path=new_path, change_type="rename",
                rename_from=old_path, entity_type="function",
                reasoning="Moved authentication function without changing its behavior.",
                constraint="Keep the original authentication behavior.",
                expires_when="date:2000-01-01",
            )
            assert rejected["status"] == renamed["status"] == "logged"
            assert len(await call("history")) == 3
            old = await call("blame", entity_path=old_path)
            new = await call("blame", entity_path=new_path)
            assert old["change_type"] == "rename"
            assert new["change_type"] == "create"
            assert new["id"] == renamed["id"]
            assert new["metadata"]["renamed_from"] == old_path
            for tool in ("diff", "history"):
                former = await call(tool, entity_path=old_path)
                current = await call(tool, entity_path=new_path)
                assert [row["id"] for row in former] == [old["id"], rejected["id"]]
                assert [row["id"] for row in current] == [renamed["id"]]
                assert current[0]["metadata"]["renamed_from"] == old_path

            # The active new-path create is hidden at the default recall
            # threshold; a prior rejection remains available on the old path.
            assert await call("prior_attempts", entity_path=new_path) == []
            prior = await call("prior_attempts", entity_path=new["metadata"]["renamed_from"])
            assert [row["id"] for row in prior] == [rejected["id"]]
            assert prior[0]["outcome"] == "rejected"
            report = await call(
                "prior_attempts", entity_path=new_path,
                min_confidence="proximity_low", output_format="report-v1",
            )
            assert [row["id"] for row in report["attempts"]] == [renamed["id"]]
            assert report["attempts"][0]["metadata"]["renamed_from"] == old_path
            assert report["integrity"]["status"] == "intact"

            # The existing stale read surface preserves the stored JSON text.
            stale = await call("stale_decisions", entity_path=new_path)
            assert [row["id"] for row in stale] == [renamed["id"]]
            assert isinstance(stale[0]["metadata"], str)
            assert json.loads(stale[0]["metadata"])["renamed_from"] == old_path


# ---------------------------------------------------------------------------
# prior_attempts.window_minutes must advertise and accept
# the documented 7-day default (10080). The pagination `_MAX_LIMIT` (1000)
# must not be reused as this field's ceiling: omitted binds 10080, but
# FastMCP rejects an explicit 10080 (and 1001) when `le=1000`.
# ---------------------------------------------------------------------------


_WINDOW_ENTITY = "users.session_token"


def _window_minutes_schema(tools) -> dict:
    prior = next(t for t in tools.tools if t.name == "prior_attempts")
    return prior.inputSchema["properties"]["window_minutes"]


async def _call_prior_attempts(session, *, window_minutes=None, **extra):
    arguments = {"entity_path": _WINDOW_ENTITY, **extra}
    if window_minutes is not None:
        arguments["window_minutes"] = window_minutes
    return await session.call_tool("prior_attempts", arguments=arguments)


@pytest.fixture
def seven_day_window_params(tmp_path: Path) -> StdioServerParameters:
    """Seed an implicit add→remove whose gap is >1000 minutes and <7 days."""
    from selvedge.models import ChangeEvent
    from selvedge.storage import SelvedgeStorage

    db_path = tmp_path / "window.db"
    storage = SelvedgeStorage(db_path)
    storage.log_event(
        ChangeEvent(
            entity_path=_WINDOW_ENTITY,
            change_type="add",
            timestamp="2026-01-01T00:00:00Z",
            reasoning="Tried a session-token column for cookie auth.",
        )
    )
    storage.log_event(
        ChangeEvent(
            entity_path=_WINDOW_ENTITY,
            change_type="remove",
            timestamp="2026-01-02T00:00:00Z",
            reasoning="Reverted: cookies now hold a signed JWT.",
        )
    )
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "selvedge.server"],
        env={
            **os.environ,
            "SELVEDGE_DB": str(db_path),
            "SELVEDGE_QUIET": "1",
            "SELVEDGE_LOG_LEVEL": "ERROR",
        },
    )


@pytest.mark.asyncio
async def test_prior_attempts_window_minutes_schema_advertises_seven_day_default(
    server_params,
):
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            window = _window_minutes_schema(tools)
            assert window["default"] == 10080
            assert window["maximum"] == 10080
            assert window["minimum"] == 1

            # Pagination `limit` fields stay on the 1000 ceiling.
            for tool in tools.tools:
                limit = tool.inputSchema.get("properties", {}).get("limit")
                if limit is not None:
                    assert limit["maximum"] == 1000, (
                        f"{tool.name}.limit maximum drifted to {limit['maximum']}"
                    )


@pytest.mark.asyncio
async def test_prior_attempts_window_minutes_call_tool_bounds_and_seven_day_default(
    seven_day_window_params,
):
    async with stdio_client(seven_day_window_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            omitted = await _call_prior_attempts(session)
            explicit = await _call_prior_attempts(session, window_minutes=10080)
            assert not omitted.isError
            assert not explicit.isError
            omitted_rows = _payload(omitted)
            explicit_rows = _payload(explicit)
            assert omitted_rows == explicit_rows
            assert len(omitted_rows) == 1
            assert omitted_rows[0]["outcome"] == "reverted"
            assert omitted_rows[0]["confidence"] == "proximity_high"

            # 1000 and 1001 must both clear call_tool validation (the old
            # le=_MAX_LIMIT rejected 1001; 1000 was the broken ceiling).
            accepted_1000 = await _call_prior_attempts(session, window_minutes=1000)
            accepted_1001 = await _call_prior_attempts(session, window_minutes=1001)
            assert not accepted_1000.isError
            assert not accepted_1001.isError

            # Gap is 1440 minutes: under a 1000-minute window the implicit
            # removal is proximity_low, so the default floor hides it.
            assert _payload(accepted_1000) == []
            low = await _call_prior_attempts(
                session, window_minutes=1000, min_confidence="proximity_low"
            )
            assert not low.isError
            low_rows = _payload(low)
            assert len(low_rows) == 1
            assert low_rows[0]["confidence"] == "proximity_low"
            assert low_rows[0]["outcome"] == "reverted"

            rejected_high = await _call_prior_attempts(session, window_minutes=10081)
            rejected_low = await _call_prior_attempts(session, window_minutes=0)
            assert rejected_high.isError
            assert rejected_low.isError


def test_decision_field_secret_advisory_actual_stdio(server_params):
    asyncio.run(_check_decision_field_secret_advisory(server_params))


async def _check_decision_field_secret_advisory(server_params):
    token = "ghp_" + "Z" * 36
    secret = "sk_test_" + "x" * 24
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert {t.name for t in tools.tools} == _EXPECTED_TOOL_NAMES
            response = await session.call_tool("log_change", arguments={
                "entity_path": "src/export.py", "entity_type": "file",
                "change_type": "modify",
                "reasoning": "Preserve CSV for legacy callers.",
                "constraint": "keep CSV; " + token,
                "stale_when": "rotate " + secret,
            })
            assert not response.isError
            data = _payload(response)
            assert set(data) == {"id", "timestamp", "status", "error", "warnings", "supersedes"}
            assert data["status"] == "logged"
            warning = " ".join(data["warnings"])
            assert "github-token" in warning and "stripe-secret-key" in warning
            assert token not in warning and secret not in warning
            raw = _payload(await session.call_tool("history"))
            assert raw[0]["constraint"] == "keep CSV; " + token
            assert raw[0]["stale_when"] == "rotate " + secret


def test_bad_decision_field_regex_does_not_fail_actual_stdio(server_params):
    # Nonempty decision text, empty legacy reasoning/diff: isolate the new
    # advisory from the older custom-regex path.
    server_params.env = {**(server_params.env or {}),
        "SELVEDGE_REDACTION_PATTERNS": "a{999999999999999999999999}"}
    asyncio.run(_check_bad_decision_field_regex(server_params))


async def _check_bad_decision_field_regex(server_params):
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            response = await session.call_tool("log_change", arguments={
                "entity_path": "src/a.py", "entity_type": "file",
                "change_type": "add", "constraint": "test",
            })
            assert not response.isError
            data = _payload(response)
            assert data["status"] == "logged" and data["id"]
            rows = _payload(await session.call_tool("history"))
            assert len(rows) == 1 and rows[0]["id"] == data["id"]
            assert rows[0]["constraint"] == "test"
