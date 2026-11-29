"""Smoke-test the shipped stdio server's exact lookup in a prepared disposable run."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import shutil

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def smoke(run: Path, binary: str) -> None:
    db = run / "memory" / "decisions.sqlite3"
    saved = json.loads((ROOT / "context" / "DECISIONS.json").read_text())
    assert db.is_file() and run.joinpath("workspace-manifest.json").is_file()
    params = StdioServerParameters(
        command=binary,
        cwd=str(run / "workspace"),
        env={"SELVEDGE_DB": str(db), "SELVEDGE_NO_TELEMETRY": "1", "SELVEDGE_NO_UPDATE_CHECK": "1"},
    )
    async with stdio_client(params) as pipes, ClientSession(*pipes) as client:
        await client.initialize()
        tools = await client.list_tools()
        result = await client.call_tool("diff", {"entity_path": saved["entity"]})
    assert not result.isError
    records = [json.loads(c.text) for c in result.content if c.type == "text"]
    if len(records) == 1 and isinstance(records[0], list):
        records = records[0]
    assert len(records) == 3 and all(r["entity_path"] == saved["entity"] for r in records)
    keys = {e["change_type"]: e for e in records}
    for item in saved["history"]:
        assert keys[item["kind"]]["reasoning"] == item["reason"]
        if "stale_when" in item:
            assert keys[item["kind"]]["stale_when"] == item["stale_when"]
    assert keys["supersede"]["supersedes"] == keys["reject"]["id"]
    print(json.dumps({"transport": "stdio", "tool": "diff", "entity": saved["entity"], "tool_count": len(tools.tools), "events": len(records), "equal_decision_facts": True, "supersede_link_verified": True}))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("run_dir", type=Path)
    p.add_argument("--server", default="selvedge-server")
    a = p.parse_args()
    server = shutil.which(a.server)
    if not server:
        p.error("use the selvedge-server executable from the same released Selvedge install")
    anyio.run(smoke, a.run_dir.resolve(), server)


if __name__ == "__main__":
    main()
