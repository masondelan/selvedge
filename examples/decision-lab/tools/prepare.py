"""Create a fresh synthetic benchmark workspace with exactly one decision channel."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SUPPORTED_VERSIONS = ("0.3.19", "0.3.20", "0.3.21", "0.3.22")
SUPPORTED_TEXT = ", ".join(SUPPORTED_VERSIONS[:-1]) + " or " + SUPPORTED_VERSIONS[-1]


def cli_env(db: Path) -> dict[str, str]:
    return dict(os.environ, SELVEDGE_DB=str(db), SELVEDGE_NO_TELEMETRY="1", SELVEDGE_NO_UPDATE_CHECK="1")


def released_binary(p: argparse.ArgumentParser, requested: str) -> str:
    binary = shutil.which(requested)
    if not binary:
        p.error(f"released Selvedge {SUPPORTED_TEXT} not available; plain mode requires no dependencies")
    # Resolve relative executable paths before changing the child process cwd.
    binary = str(Path(binary).resolve())
    # Check the executable without touching the requested run or any existing DB.
    with tempfile.TemporaryDirectory(prefix="selvedge-lab-version-") as scratch:
        try:
            version = subprocess.run(
                [binary, "--version"], cwd=scratch,
                env=cli_env(Path(scratch) / "decisions.sqlite3"),
                text=True, capture_output=True, check=True, timeout=15,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            p.error("could not check released Selvedge version")
    if version not in {f"selvedge, version {v}" for v in SUPPORTED_VERSIONS}:
        p.error(f"this sample is verified with Selvedge {SUPPORTED_TEXT}")
    return binary


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("plain", "selvedge"))
    p.add_argument("run_dir", type=Path)
    p.add_argument("--selvedge", default="selvedge", help="path to released Selvedge executable")
    args = p.parse_args()
    # Resolve the parent only: a dangling symlink at the requested run path
    # is still an existing entry and must not be followed.
    out = args.run_dir.parent.resolve() / args.run_dir.name
    if out.exists() or out.is_symlink():
        p.error("run_dir must not already exist")
    config = json.loads((ROOT / "context" / "DECISIONS.json").read_text())
    if args.mode == "selvedge":
        binary = released_binary(p, args.selvedge)
    # Claim the run itself exclusively after preflight, not just workspace/.
    try:
        out.mkdir(parents=True)
    except FileExistsError:
        p.error("run_dir must not already exist")
    workspace = out / "workspace"
    workspace.mkdir()
    for f in ("export.py", "TASK.md"):
        shutil.copy2(ROOT / "challenge" / f, workspace / f)
    if args.mode == "plain":
        shutil.copy2(ROOT / "context" / "DECISIONS.json", workspace / "DECISIONS.json")
        lookup = "Read `DECISIONS.json` before editing."
    else:
        db = out / "memory" / "decisions.sqlite3"
        db.parent.mkdir()
        env = cli_env(db)
        def call(*cmd: str) -> str:
            return subprocess.run([binary, *cmd], cwd=workspace, env=env, text=True, capture_output=True, check=True).stdout
        entity = config["entity"]
        for history in config["history"][:2]:
            command = ["log", entity, history["kind"], "--entity-type", "file", "-r", history["reason"]]
            if "stale_when" in history:
                command += ["--stale-when", history["stale_when"]]
            call(*command)
        before = json.loads(call("diff", entity, "--json"))
        rejection = next(e for e in before if e["change_type"] == "reject")
        if rejection["stale_when"] != config["history"][0]["stale_when"]:
            raise RuntimeError("released CLI did not return the original revisit condition")
        new = json.loads(call("supersede", entity, "-r", config["history"][2]["reason"], "--supersedes", rejection["id"], "--json"))
        after = json.loads(call("diff", entity, "--json"))
        if len(after) != len(config["history"]) or {e["change_type"]: e["reasoning"] for e in after} != {e["kind"]: e["reason"] for e in config["history"]}:
            raise RuntimeError("released CLI ledger differs from the three plain-file decision facts")
        if next(e for e in after if e["id"] == new["id"])["supersedes"] != rejection["id"]:
            raise RuntimeError("released CLI did not return the exact supersession link")
        lookup = ("From this workspace, retrieve the exact history with:\n\n"
                  '```sh\nSELVEDGE_DB="$PWD/../memory/decisions.sqlite3" SELVEDGE_NO_TELEMETRY=1 '
                  'SELVEDGE_NO_UPDATE_CHECK=1 selvedge diff export.py --json\n```\n\n'
                  "If Selvedge is not on PATH, use the same executable path used to prepare the run. "
                  "Do not run global setup or modify any decision records.")
    (workspace / "CONTEXT.md").write_text("# Decision lookup\n\n" + lookup + "\n", encoding="utf-8")
    required = {x.name: hashlib.sha256(x.read_bytes()).hexdigest() for x in workspace.iterdir()}
    (out / "workspace-manifest.json").write_text(json.dumps(required, indent=2)+"\n", encoding="utf-8")
    print(workspace)


if __name__ == "__main__":
    main()
