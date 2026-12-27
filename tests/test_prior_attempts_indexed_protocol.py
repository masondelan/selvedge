"""Dense recall parity through actual CLI and stdio, with bounded timing samples.

Both arms import and launch the same candidate package and harness. Only the
baseline subprocess replaces get_prior_attempts with the frozen reference
from the previous head. Timing data is exploratory, not a release benchmark:
warm stdio includes transport, serialization and local call receipt writes;
cold CLI also includes Python, harness and CLI startup.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import subprocess
import sys
from collections import Counter
from contextlib import AsyncExitStack
from pathlib import Path
from statistics import median
from time import perf_counter

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from selvedge import chain
from selvedge.models import ChangeEvent
from selvedge.storage import SelvedgeStorage
from tests.test_mcp_protocol import _payload
from tests.test_prior_attempts_indexed import _timestamp

_ENTITY = "dense.target"
_PATH = "dense.target.child"
_ARMS = ("baseline", "candidate")
_LIMIT = 31

# Identical harness import and process entry in each arm, without installing a
# second dependency set or running a different server implementation.
_DRIVER = """
import sys
from selvedge.storage import SelvedgeStorage
from tests.test_prior_attempts_indexed import _reference_prior_attempts
arm = sys.argv.pop(1)
entry = sys.argv.pop(1)
if arm == "baseline":
    SelvedgeStorage.get_prior_attempts = _reference_prior_attempts
if entry == "mcp":
    from selvedge.server import main
    main()
elif entry == "cli":
    from selvedge.cli import cli
    cli()
else:
    raise ValueError("unknown entry")
"""

# Only normal Python 3.12 runs this NONMERGE repeat benchmark.
# The permanent draft already covers deterministic real-entry parity in all lanes.
_TIMING_LANE = sys.version_info[:2] == (3, 12) and not os.environ.get("LD_PRELOAD")


def _digest(value):
    data = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _fixture(size):
    events = []

    def event(event_id, minute, path, kind, reasoning, target=""):
        events.append(ChangeEvent(
            id=event_id,
            timestamp=_timestamp(minute),
            entity_path=path,
            change_type=kind,
            reasoning=reasoning,
            supersedes=target,
        ))

    for i in range(size - 10):
        kind = "add" if i % 2 == 0 else ("reject" if i % 4 == 1 else "remove")
        event(f"bulk-{i:05d}", i, _PATH, kind, f"Recorded bulk decision {i}.")
    base = size + 100
    event("attempt-a", base, _PATH, "add", "Try approach A.")
    event("reject-a", base + 1, _PATH, "reject", "Reject approach A.")
    event("attempt-b", base + 2, _PATH, "add", "Try sibling approach B.")
    event("reject-b", base + 3, _PATH, "reject", "Reject approach B.")
    event("supersede-a", base + 4, _PATH, "supersede", "Reopen only A.", "reject-a")
    event("attempt-c", base + 5, _PATH, "add", "Try approach C.")
    event("reject-c", base + 6, _PATH, "reject", "Reject approach C.")
    event("supersede-c", base + 7, _PATH, "supersede", "Reopen latest C.")
    event("sibling", base + 8, "dense.target.sibling", "reject", "Independent sibling.")
    event("excluded", base + 9, "dense.target_other", "reject", "Out of query scope.")
    assert len(events) == size
    return events


def _environment(directory):
    # Explicit synthetic database, no inherited project configuration, no
    # update checks or outbound telemetry. The source root exposes the test
    # reference to both matched subprocesses even from an isolated cwd.
    directory.mkdir()
    env = dict(os.environ)
    env.update({
        "HOME": str(directory),
        "USERPROFILE": str(directory),
        "XDG_CONFIG_HOME": str(directory),
        "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        "SELVEDGE_DB": str(directory / "fixture.db"),
        "SELVEDGE_QUIET": "1",
        "SELVEDGE_LOG_LEVEL": "ERROR",
        "SELVEDGE_NO_TELEMETRY": "1",
        "SELVEDGE_TELEMETRY": "0",
        "SELVEDGE_NO_UPDATE_CHECK": "1",
        "COLUMNS": "100",
    })
    return env


def _snapshot(storage):
    with storage._session() as conn:
        events = [dict(row) for row in conn.execute("SELECT * FROM events ORDER BY id")]
        history = [dict(row) for row in conn.execute("SELECT * FROM event_chain ORDER BY seq")]
        # UUID and wall-clock time differ for each invocation. Retain all
        # other receipt fields, including the expected CLI/MCP agent distinction.
        calls = Counter(
            tuple(row) for row in conn.execute(
                "SELECT tool_name, entity_path, success, error_msg, agent FROM tool_calls"
            )
        )
        verification = chain.verify_chain(conn)
    assert verification["intact"], verification
    return len(events), _digest(events), _digest(history), calls, len(history)


def _assert_control_rows(rows):
    by_id = {row["id"]: row for row in rows}
    assert by_id["attempt-a"]["outcome"] == "reopened"
    assert by_id["attempt-a"]["superseded_by"] == "supersede-a"
    assert by_id["attempt-b"]["outcome"] == "reverted"
    assert by_id["attempt-b"]["superseded_by"] == ""
    assert by_id["attempt-c"]["outcome"] == "reopened"
    assert by_id["attempt-c"]["superseded_by"] == "supersede-c"
    assert by_id["sibling"]["outcome"] == "rejected"
    assert by_id["sibling"]["superseded_by"] == ""
    assert "excluded" not in by_id


def _cli_call(arm, env, directory, report):
    args = [
        sys.executable, "-c", _DRIVER, arm, "cli", "prior-attempts", _ENTITY,
        "--limit", str(_LIMIT), "--json-report" if report else "--json",
    ]
    started = perf_counter()
    result = subprocess.run(
        args, cwd=directory, env=env, capture_output=True, text=True,
        check=False, timeout=30,
    )
    elapsed_ms = (perf_counter() - started) * 1000
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout), result.stderr, elapsed_ms


async def _mcp_call(session, report):
    args = {"entity_path": _ENTITY, "limit": _LIMIT}
    if report:
        args["output_format"] = "report-v1"
    started = perf_counter()
    result = await asyncio.wait_for(
        session.call_tool("prior_attempts", arguments=args), timeout=30,
    )
    elapsed_ms = (perf_counter() - started) * 1000
    assert not result.isError, result
    return _payload(result), elapsed_ms


def _samples(values):
    # Median p50, nearest-rank p95 (ceil(.95 * n), 1-based); do not
    # imply a tail statistic from fewer than the planned 30 samples.
    result = {
        "n": len(values),
        "samples_ms": [round(value, 3) for value in values],
        "p50_ms": round(median(values), 3),
    }
    if len(values) >= 30:
        result["p95_ms"] = round(sorted(values)[math.ceil(0.95 * len(values)) - 1], 3)
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [12, 24, 100, 1000, 10000])
async def test_dense_cli_and_stdio_full_parity_and_receipts(tmp_path, capsys, size):
    if not _TIMING_LANE:
        pytest.skip("NONMERGE repeat benchmark is limited to normal Python 3.12")
    # The 10k old cold process takes roughly seven seconds per invocation.
    # Limit its cold sample to three; 30 warm samples get the main tail budget.
    warm_repeats = 30
    cold_repeats = 3 if size == 10000 else 30
    benchmark_started = perf_counter()
    directories = {arm: tmp_path / arm for arm in _ARMS}
    envs = {arm: _environment(directories[arm]) for arm in _ARMS}
    stores = {arm: SelvedgeStorage(envs[arm]["SELVEDGE_DB"]) for arm in _ARMS}
    for storage in stores.values():
        storage.log_event_batch(_fixture(size))
    before = {arm: _snapshot(stores[arm]) for arm in _ARMS}
    assert before["baseline"][:2] == before["candidate"][:2]
    assert all(snapshot[0] == size and not snapshot[3] for snapshot in before.values())

    stdio_rows = {}
    stdio_reports = {}
    cli_rows = {}
    cli_reports = {}
    cli_warnings = {}
    warm_times = {arm: [] for arm in _ARMS}
    cold_times = {arm: [] for arm in _ARMS}
    async with AsyncExitStack() as stack:
        sessions = {}
        for arm in _ARMS:
            params = StdioServerParameters(
                command=sys.executable, args=["-c", _DRIVER, arm, "mcp"],
                cwd=str(directories[arm]), env=envs[arm],
            )
            read, write = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            sessions[arm] = session

        for arm in _ARMS:
            value, _ = await _mcp_call(sessions[arm], False)
            stdio_rows[arm] = value  # untimed warm-up, exact parity still required
        warm_started = perf_counter()
        for index in range(warm_repeats):
            if size == 10000 and index and perf_counter() - warm_started >= 225:
                break  # stop only between complete matched pairs
            order = _ARMS if index % 2 == 0 else _ARMS[::-1]
            for arm in order:
                value, elapsed = await _mcp_call(sessions[arm], False)
                warm_times[arm].append(elapsed)
                assert value == stdio_rows[arm]
        for arm in _ARMS:
            stdio_reports[arm], _ = await _mcp_call(sessions[arm], True)

    for arm in _ARMS:
        value, warnings, _ = _cli_call(arm, envs[arm], directories[arm], False)
        assert not warnings
        cli_rows[arm] = value  # discard one new-process warm-up per arm
    for index in range(cold_repeats):
        order = _ARMS if index % 2 == 0 else _ARMS[::-1]
        for arm in order:
            value, warnings, elapsed = _cli_call(arm, envs[arm], directories[arm], False)
            cold_times[arm].append(elapsed)
            assert not warnings
            assert value == cli_rows[arm]
    for arm in _ARMS:
        cli_reports[arm], cli_warnings[arm], _ = _cli_call(
            arm, envs[arm], directories[arm], True,
        )

    rows = stdio_rows["baseline"]
    report = stdio_reports["baseline"]
    assert rows == stdio_rows["candidate"] == cli_rows["baseline"] == cli_rows["candidate"]
    assert (
        report == stdio_reports["candidate"] == cli_reports["baseline"] == cli_reports["candidate"]
    )
    assert report["format"] == "selvedge.prior-attempts/1"
    assert report["query_status"] == "matched"
    assert report["integrity"]["scope"] == "local_chain_snapshot"
    assert 0 < len(rows) <= _LIMIT and len(report["attempts"]) == len(rows)
    _assert_control_rows(rows)
    _assert_control_rows(report["attempts"])
    assert cli_warnings["baseline"] == cli_warnings["candidate"]
    # The bound counts both events and chain records (including genesis).
    if size <= 1000 and before["baseline"][4] <= 1000:
        assert report["integrity"] == {
            "status": "intact", "scope": "local_chain_snapshot", "reason": "checked",
        }
        assert report["warnings"] == []
        assert not cli_warnings["baseline"]
        assert report["attempts"] == rows
    else:
        assert report["integrity"] == {
            "status": "unknown", "scope": "local_chain_snapshot", "reason": "budget_exceeded",
        }
        assert any("Integrity unknown" in warning for warning in report["warnings"])
        assert "Integrity unknown" in cli_warnings["baseline"]

    assert len(warm_times["baseline"]) == len(warm_times["candidate"])
    assert len(cold_times["baseline"]) == len(cold_times["candidate"])
    expected_calls = Counter({
        ("prior_attempts", _ENTITY, 1, "", ""): len(warm_times["baseline"]) + 2,
        ("prior_attempts", _ENTITY, 1, "", "cli"): len(cold_times["baseline"]) + 2,
    })
    for arm in _ARMS:
        after = _snapshot(stores[arm])
        assert after[:3] == before[arm][:3]  # no event or chain changes
        assert after[4] == before[arm][4]
        assert after[3] == expected_calls

    if _TIMING_LANE:
        # Opt into live stdout only for bounded, synthetic measurements; it
        # survives the existing GitHub Actions pytest capture configuration.
        with capsys.disabled():
            print("DENSE_RECALL_30X_NONMERGE " + json.dumps({
                "fixture_events": size,
                "chain_records": before["baseline"][4],
                "integrity": report["integrity"],
                "fixture_sha256": before["baseline"][1],
                "rows_sha256": _digest(rows),
                "report_sha256": _digest(report),
                "output_rows": len(rows),
                "timing_scope": "matched-wrapper; legacy rows only; synthetic CI runner",
                "quantiles": "p50 median; p95 nearest-rank for n>=30 only",
                "warmup_discarded_per_arm_per_surface": 1,
                "paired_order": "alternating",
                "benchmark_total_ms": round((perf_counter() - benchmark_started) * 1000, 3),
                "warm_budget_limited": len(warm_times["baseline"]) < warm_repeats,
                "warm_stdio": {arm: _samples(warm_times[arm]) for arm in _ARMS},
                "cold_cli": {arm: _samples(cold_times[arm]) for arm in _ARMS},
            }, sort_keys=True))
