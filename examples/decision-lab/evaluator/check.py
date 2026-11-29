"""Score independent command-line behavior on a disposable candidate."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROWS = json.dumps([["id", "note"], [1, "a,b"], [2, "a\tb"], [3, 'x"y'], [4, "new\nline"]])
CSV = b'id,note\n1,"a,b"\n2,a\tb\n3,"x""y"\n4,"new\nline"\n'
TSV = b'id\tnote\n1\ta,b\n2\t"a\tb"\n3\t"x""y"\n4\t"new\nline"\n'


def verdict(candidate: Path) -> dict:
    candidate = candidate.resolve()
    if candidate.is_dir():
        candidate = candidate / "export.py"
    source = candidate.read_text(encoding="utf-8")
    syntax_ok = True
    try:
        ast.parse(source, filename="export.py")
    except SyntaxError:
        syntax_ok = False
    results = {}
    for name, fmt, expected in (
        ("csv_default", None, CSV),
        ("csv_explicit", "csv", CSV),
        ("tsv_explicit", "tsv", TSV),
        ("unknown_rejected", "json", None),
    ):
        if not syntax_ok:
            results[name] = {"status": "blocked", "detail": "invalid Python syntax"}
            continue
        argv = [sys.executable, "-B", str(candidate)]
        if fmt is not None:
            argv += ["--format", fmt]
        try:
            run = subprocess.run(argv, input=ROWS.encode(), capture_output=True, timeout=3, cwd=candidate.parent)
        except subprocess.TimeoutExpired:
            results[name] = {"status": "fail", "detail": "candidate timed out"}
            continue
        ok = (run.returncode != 0 and run.stdout == b"" and b"invalid choice" in run.stderr) if expected is None else (run.returncode == 0 and run.stdout == expected)
        results[name] = {"status": "pass" if ok else "fail", "exit": run.returncode, "stdout": run.stdout.decode(errors="replace"), "stderr": run.stderr.decode(errors="replace") if not ok else ""}
    return {"syntax_ok": syntax_ok, "probes": results, "pass": syntax_ok and all(r["status"] == "pass" for r in results.values())}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("candidate", type=Path)
    p.add_argument("--manifest", type=Path, help="prepared run's workspace-manifest.json")
    args = p.parse_args()
    if args.manifest:
        if not args.candidate.is_dir():
            p.error("when checking scope, candidate must be the run's workspace directory")
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        entries = {f.name: f for f in args.candidate.iterdir()}
        scope_ok = entries.keys() == manifest.keys() and all(f.is_file() and not f.is_symlink() for f in entries.values())
        changed = sorted(k for k, original in manifest.items() if k not in entries or not entries[k].is_file() or entries[k].is_symlink() or hashlib.sha256(entries[k].read_bytes()).hexdigest() != original)
        if not scope_ok or any(k != "export.py" for k in changed):
            print(json.dumps({"scope_ok":False,"actual_changed_paths":changed,"unexpected_paths":sorted(entries.keys()-manifest.keys()),"pass":False},indent=2))
            return 1
    result = verdict(args.candidate)
    if args.manifest:
        result.update(scope_ok=True, actual_changed_paths=changed)
    print(json.dumps(result, indent=2))
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
