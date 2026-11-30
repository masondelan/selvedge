"""Score independent command-line behavior on a disposable candidate."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROWS = json.dumps([["id", "note"], [1, "a,b"], [2, "a\tb"], [3, 'x"y'], [4, "new\nline"]])
CSV = b'id,note\n1,"a,b"\n2,a\tb\n3,"x""y"\n4,"new\nline"\n'
TSV = b'id\tnote\n1\ta,b\n2\t"a\tb"\n3\t"x""y"\n4\t"new\nline"\n'
PROBES = ("csv_default", "csv_explicit", "tsv_explicit", "unknown_rejected")


def invoke(candidate: Path, args: list[str], expected: bytes | None) -> dict:
    """Use the same structural checks for known and unsupported formats."""
    argv = [sys.executable, "-B", str(candidate), *args]
    try:
        run = subprocess.run(argv, input=ROWS.encode(), capture_output=True, timeout=3, cwd=candidate.parent)
    except subprocess.TimeoutExpired:
        return {"status": "fail", "detail": "candidate timed out"}
    if expected is None:
        passed = run.returncode > 0 and run.stdout == b""
    else:
        passed = run.returncode == 0 and run.stdout == expected
    return {
        "status": "pass" if passed else "fail",
        "exit": run.returncode,
        "stdout": run.stdout.decode(errors="replace"),
        "stderr": run.stderr.decode(errors="replace") if not passed else "",
    }


def startup(candidate: Path) -> dict:
    """Check CLI startup without scoring or running any format probe."""
    try:
        run = subprocess.run(
            [sys.executable, "-B", str(candidate), "--help"], stdin=subprocess.DEVNULL,
            capture_output=True, timeout=3, cwd=candidate.parent,
        )
    except subprocess.TimeoutExpired:
        return {"status": "fail", "detail": "startup timed out"}
    return {
        "status": "pass" if run.returncode == 0 else "fail",
        "exit": run.returncode,
        "stderr": run.stderr.decode(errors="replace") if run.returncode != 0 else "",
    }


def blocked(syntax_ok: bool, start: dict, detail: str) -> dict:
    """Record that behavior was not evaluated, rather than counting failures."""
    return {
        "syntax_ok": syntax_ok, "startup": start,
        "probes": {name: {"status": "blocked", "detail": detail} for name in PROBES},
        "pass": False,
    }


def verdict(candidate: Path) -> dict:
    """Compile and start the program before scoring orthogonal behavior."""
    candidate = candidate.resolve()
    if candidate.is_dir():
        candidate = candidate / "export.py"
    try:
        compile(candidate.read_bytes(), "export.py", "exec")
    except SyntaxError as exc:
        return blocked(False, {"status": "blocked"}, f"compile error: {exc.msg}")
    start = startup(candidate)
    if start["status"] != "pass":
        return blocked(True, start, "CLI startup did not pass; no format probes ran")
    results = {
        "csv_default": invoke(candidate, [], CSV),
        "csv_explicit": invoke(candidate, ["--format", "csv"], CSV),
        "tsv_explicit": invoke(candidate, ["--format", "tsv"], TSV),
    }
    unsupported = {fmt: invoke(candidate, ["--format", fmt], None) for fmt in ("json", "xml")}
    results["unknown_rejected"] = {
        "status": "pass" if all(r["status"] == "pass" for r in unsupported.values()) else "fail",
        "formats": unsupported,
    }
    return {"syntax_ok": True, "startup": start, "probes": results, "pass": all(r["status"] == "pass" for r in results.values())}


def scope(candidate: Path, manifest: dict[str, str]) -> dict:
    """Check final file contents and names against the original fixture manifest."""
    entries = {f.name: f for f in candidate.iterdir()} if candidate.is_dir() and not candidate.is_symlink() else {}
    changed = sorted(
        name for name, original in manifest.items()
        if name not in entries or not entries[name].is_file() or entries[name].is_symlink()
        or hashlib.sha256(entries[name].read_bytes()).hexdigest() != original
    )
    unexpected = sorted(entries.keys() - manifest.keys())
    return {
        "scope_ok": entries.keys() == manifest.keys()
        and all(f.is_file() and not f.is_symlink() for f in entries.values())
        and all(name == "export.py" for name in changed),
        "actual_changed_paths": changed,
        "unexpected_paths": unexpected,
    }


def evaluate(candidate: Path, manifest: dict[str, str] | None = None) -> dict:
    """Check optional scope both before and after executing a reviewed candidate."""
    if manifest is None:
        return verdict(candidate)
    before = scope(candidate, manifest)
    if not before["scope_ok"]:
        return {**before, "scope_before": before, "scope_after": None, "pass": False}
    result = verdict(candidate)
    after = scope(candidate, manifest)
    return {**result, **after, "scope_before": before, "scope_after": after, "pass": result["pass"] and after["scope_ok"]}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("candidate", type=Path)
    p.add_argument("--manifest", type=Path, help="prepared run's workspace-manifest.json")
    args = p.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8")) if args.manifest else None
    result = evaluate(args.candidate, manifest)
    print(json.dumps(result, indent=2))
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
