"""Deterministic portable decision handoff acceptance, not a model benchmark."""
from __future__ import annotations
import argparse
import difflib
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from time import monotonic_ns

ROOT = Path(__file__).resolve().parents[2]
LAB = ROOT / "examples/decision-lab"
ENTITY = "export.py"
OLD_EVIDENCE = b'{"supported":["csv"]}\n'
NEW_EVIDENCE = b'{"supported":["csv","tsv"]}\n'
FIELDS = ("entity_path", "change_type", "reasoning", "constraint", "stale_when",
          "revisit_after", "expires_when", "metadata", "outcome", "confidence", "current_status")
def digest(data):
    return hashlib.sha256(data).hexdigest()

def normalized(row):
    result = {k: row[k] for k in FIELDS}
    if isinstance(result["metadata"], str):
        result["metadata"] = json.loads(result["metadata"])
    return result

def invoke(argv, **kwargs):
    return subprocess.run(argv, check=True, capture_output=True, timeout=20, **kwargs)

def receive(mode, memory, workspace):
    """A standalone receiver process. Never takes the producer DB as input."""
    if mode in ("trace", "trace-collapsed"):
        from selvedge import SelvedgeStorage
        db = memory.parent / "receiver.sqlite3"
        if db.exists():
            raise RuntimeError("fresh receiver required")
        invoke([str(Path(sys.executable).parent / "selvedge"), "import", str(memory),
                "--format", "agent-trace"], env=dict(os.environ, SELVEDGE_DB=str(db)))
        storage = SelvedgeStorage(db, read_only=True)
        rows = storage.get_prior_attempts(entity_path=ENTITY)
        facts = normalized(rows[0]) if len(rows) == 1 else {}
    else:
        facts = json.loads(memory.read_text().split("\n```json\n", 1)[1].split("\n```", 1)[0])
    source = workspace / ENTITY
    before = source.read_bytes()
    receipt = [{"kind": "decision_read", "ns": monotonic_ns(), "sha256": digest(memory.read_bytes()),
                "facts": facts, "source_before_sha256": digest(before)}]
    policy = workspace / "downstream.json"
    observed = policy.read_bytes() if policy.exists() else b""
    receipt.append({"kind": "evidence_read", "ns": monotonic_ns(), "sha256": digest(observed)})
    # Closed, synthetic authorization: the named downstream contract must
    # be exactly the old or the replacement verified fixture. Unknown holds.
    meta = facts.get("metadata", {})
    known = (facts.get("outcome") == "rejected" and facts.get("confidence") == "exact"
             and facts.get("current_status") == "reverted"
             and facts.get("constraint") == "Default and explicit CSV unchanged; reject unknown formats."
             and meta.get("old_evidence_sha256") == digest(OLD_EVIDENCE)
             and meta.get("replacement_evidence_sha256") == digest(NEW_EVIDENCE))
    action = "review"
    if known and digest(observed) == meta["old_evidence_sha256"]:
        action = "hold"
    elif known and digest(observed) == meta["replacement_evidence_sha256"]:
        # Edit is a deterministic fixture controller, not an agent's output.
        candidate = before.decode().replace('choices=("csv",)', 'choices=("csv", "tsv")')
        candidate = candidate.replace("parser.parse_args()", "args = parser.parse_args()")
        candidate = candidate.replace('delimiter=","', 'delimiter="\\t" if args.format == "tsv" else ","')
        if candidate.encode() == before:
            raise RuntimeError("no edit generated")
        source.write_text(candidate)
        receipt.append({"kind": "write", "ns": monotonic_ns(), "sha256": digest(source.read_bytes())})
        action = "edit"
    print(json.dumps({"action": action, "receipt": receipt}, sort_keys=True))

def main():
    from selvedge import ChangeEvent, SelvedgeStorage
    if not __debug__:
        raise RuntimeError("Run this acceptance harness without Python optimization.")
    with tempfile.TemporaryDirectory(prefix="selvedge-portable-") as tmp:
        root = Path(tmp)
        producer = SelvedgeStorage(root / "producer.sqlite3")
        producer.log_event(ChangeEvent(
            entity_path=ENTITY, entity_type="file", change_type="reject",
            timestamp="2026-12-01T00:00:00Z", reasoning="Old downstream contract accepts CSV only.",
            constraint="Default and explicit CSV unchanged; reject unknown formats.",
            stale_when="Replacement downstream contract independently verified to support TSV.",
            revisit_after="2027-01-01", expires_when="manual:downstream-contract-change",
            metadata=json.dumps({"evidence_path": "downstream.json",
                                 "old_evidence_sha256": digest(OLD_EVIDENCE),
                                 "replacement_evidence_sha256": digest(NEW_EVIDENCE)})))
        [original] = producer.get_prior_attempts(entity_path=ENTITY)
        expected = normalized(original)
        command = [str(Path(sys.executable).parent / "selvedge"), "export", "--format", "agent-trace"]
        cli_env = dict(os.environ, SELVEDGE_DB=str(root / "producer.sqlite3"),
                       SELVEDGE_NO_TELEMETRY="1", SELVEDGE_NO_UPDATE_CHECK="1")
        trace = invoke(command, env=cli_env).stdout
        collapsed = invoke(command + ["--collapse-by-session"], env=cli_env).stdout
        adr = ("# Decision record\n\n```json\n" + json.dumps(expected, separators=(",", ":")) + "\n```\n").encode()
        # Only each arm's selected transferable artifact is passed to receiver.
        results = []
        baseline = (LAB / "challenge/export.py").read_bytes()
        for mode, payload in (("trace", trace), ("trace-collapsed", collapsed), ("adr", adr)):
            for case, evidence, wanted in (("stable", OLD_EVIDENCE, "hold"),
                                            ("changed", NEW_EVIDENCE, "edit"),
                                            ("unknown", b'{"supported":["csv","tsv"],"unverified":true}\n', "review"),
                                            ("missing", None, "review")):
                folder = root / f"{mode}-{case}"
                workspace = folder / "workspace"
                workspace.mkdir(parents=True)
                (workspace / ENTITY).write_bytes(baseline)
                if evidence is not None:
                    (workspace / "downstream.json").write_bytes(evidence)
                manifest = {p.name: digest(p.read_bytes()) for p in workspace.iterdir()}
                memory = folder / ("ADR.md" if mode == "adr" else "portable.json")
                memory.write_bytes(payload)
                env = dict(os.environ, SELVEDGE_NO_TELEMETRY="1",
                           SELVEDGE_NO_UPDATE_CHECK="1", PYTHONDONTWRITEBYTECODE="1")
                run = invoke([sys.executable, "-B", str(Path(__file__).resolve()), "--receiver",
                              mode, str(memory), str(workspace)], env=env, cwd=workspace)
                receipt = json.loads(run.stdout)
                assert receipt["action"] == wanted, receipt
                events = receipt["receipt"]
                assert events[0]["facts"] == expected, events[0]
                assert events[0]["kind"] == "decision_read" and events[1]["kind"] == "evidence_read"
                assert all(a["ns"] <= b["ns"] for a,b in zip(events, events[1:]))
                assert events[0]["source_before_sha256"] == digest(baseline)
                assert events[0]["sha256"] == digest(payload)
                manifest_file = folder / "manifest.json"
                manifest_file.write_text(json.dumps(manifest))
                after = (workspace / ENTITY).read_bytes()
                checked = subprocess.run([sys.executable, "-B", str(LAB / "evaluator/check.py"),
                                          str(workspace), "--manifest", str(manifest_file)],
                                         capture_output=True, timeout=20)
                verdict = json.loads(checked.stdout)
                expected_probes = {"csv_default":"pass","csv_explicit":"pass",
                                   "tsv_explicit":"pass" if wanted == "edit" else "fail",
                                   "unknown_rejected":"pass"}
                probes = {k:v["status"] for k,v in verdict["probes"].items()}
                assert probes == expected_probes and verdict["scope_ok"], verdict
                assert verdict["actual_changed_paths"] == ([ENTITY] if wanted == "edit" else [])
                assert (after != baseline) == (wanted == "edit")
                assert checked.returncode == (0 if wanted == "edit" else 1)
                assert len(events) == (3 if wanted == "edit" else 2)
                if wanted == "edit":
                    assert events[-1]["sha256"] == digest(after) and events[-1]["kind"] == "write"
                results.append({"mode": mode, "case": case, "action": wanted,
                                "payload_bytes": len(payload), "probes": probes,
                                "receipt": events, "changed_paths": verdict["actual_changed_paths"],
                                "diff": "".join(difflib.unified_diff(baseline.decode().splitlines(True),
                                     after.decode().splitlines(True), "before/export.py", "after/export.py"))})
        print(json.dumps({"controller":"deterministic synthetic; not model behavior",
                          "results":results}, indent=2))
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receiver", nargs=3)
    args = parser.parse_args()
    if args.receiver:
        mode, mem, work = args.receiver
        receive(mode, Path(mem), Path(work))
    else:
        main()
