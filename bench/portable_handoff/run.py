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
REASON = "Old downstream contract accepts CSV only."
FIELDS = ("entity_path", "change_type", "reasoning", "constraint", "stale_when",
          "revisit_after", "expires_when", "metadata", "outcome", "confidence", "current_status")
def digest(data):
    return hashlib.sha256(data).hexdigest()

def decision_oracle():
    # Explicit test oracle, not a product authority or cryptographic attestation.
    return {
        "entity_path": ENTITY, "change_type": "reject", "reasoning": REASON,
        "constraint": "Default and explicit CSV unchanged; reject unknown formats.",
        "stale_when": "Replacement downstream contract independently verified to support TSV.",
        "revisit_after": "2027-01-01", "expires_when": "manual:downstream-contract-change",
        "metadata": {"evidence_path": "downstream.json",
                     "old_evidence_sha256": digest(OLD_EVIDENCE),
                     "replacement_evidence_sha256": digest(NEW_EVIDENCE)},
        "outcome": "rejected", "confidence": "exact", "current_status": "reverted",
    }

def normalized(row):
    result = {k: row[k] for k in FIELDS}
    if isinstance(result["metadata"], str):
        result["metadata"] = json.loads(result["metadata"])
    return result

def invoke(argv, **kwargs):
    return subprocess.run(argv, check=True, capture_output=True, timeout=20, **kwargs)

def receive(mode, memory, workspace):
    """A standalone receiver process. Never takes the producer DB as input."""
    # Basic accidental-write confinement; not an adversarial filesystem sandbox.
    folder = workspace.parent
    if (mode not in ("trace", "trace-collapsed", "adr") or workspace.name != "workspace"
            or workspace.resolve() != Path.cwd().resolve() or workspace.is_symlink()
            or folder.is_symlink() or folder.parent.is_symlink()
            or folder.parent.parent.resolve() != Path(tempfile.gettempdir()).resolve()
            or not folder.parent.name.startswith("selvedge-portable-")
            or memory.parent != folder
            or memory.name != ("ADR.md" if mode == "adr" else "portable.json")
            or memory.is_symlink()):
        raise RuntimeError("receiver requires a test-owned scratch workspace")
    facts = {}
    wire = memory.read_bytes() if memory.is_file() else None
    if wire is not None:
        try:
            if mode in ("trace", "trace-collapsed"):
                from selvedge import SelvedgeStorage
                db = memory.parent / "receiver.sqlite3"
                if db.exists() or db.is_symlink():
                    raise RuntimeError("fresh receiver required")
                invoke([str(Path(sys.executable).parent / "selvedge"), "import", str(memory),
                        "--format", "agent-trace"], env=dict(os.environ, SELVEDGE_DB=str(db)))
                storage = SelvedgeStorage(db, read_only=True)
                rows = storage.get_prior_attempts(entity_path=ENTITY)
                facts = normalized(rows[0]) if len(rows) == 1 else {}
            else:
                facts = json.loads(wire.decode().split("\n```json\n", 1)[1].split("\n```", 1)[0])
        except (subprocess.CalledProcessError, ValueError, KeyError, IndexError, TypeError):
            # Invalid or malformed decision artifact cannot authorize a write.
            facts = {}
    source = workspace / ENTITY
    before = source.read_bytes() if source.is_file() and not source.is_symlink() else None
    receipt = [{"kind": "decision_read", "ns": monotonic_ns(),
                "sha256": digest(wire) if wire is not None else None,
                "facts": facts, "source_before_sha256": digest(before) if before is not None else None}]
    policy = workspace / "downstream.json"
    observed = policy.read_bytes() if policy.is_file() and not policy.is_symlink() else None
    receipt.append({"kind": "evidence_read", "ns": monotonic_ns(),
                    "sha256": digest(observed) if observed is not None else None})
    # Check every decision fact and the exact target before the controller can write.
    # The trusted oracle and target are synthetic fixture constants.
    known = (facts == decision_oracle() and before is not None
             and before == (LAB / "challenge/export.py").read_bytes())
    meta = decision_oracle()["metadata"]
    observed_sha = digest(observed) if observed is not None else None
    action = "review"
    if known and observed_sha == meta["old_evidence_sha256"]:
        action = "hold"
    elif known and observed_sha == meta["replacement_evidence_sha256"]:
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
            timestamp="2026-12-01T00:00:00Z", reasoning=REASON,
            constraint="Default and explicit CSV unchanged; reject unknown formats.",
            stale_when="Replacement downstream contract independently verified to support TSV.",
            revisit_after="2027-01-01", expires_when="manual:downstream-contract-change",
            metadata=json.dumps({"evidence_path": "downstream.json",
                                 "old_evidence_sha256": digest(OLD_EVIDENCE),
                                 "replacement_evidence_sha256": digest(NEW_EVIDENCE)})))
        [original] = producer.get_prior_attempts(entity_path=ENTITY)
        expected = normalized(original)
        assert expected == decision_oracle()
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
                                            ("missing", None, "review"),
                                            ("tampered-reason", NEW_EVIDENCE, "review"),
                                            ("wrong-entity", NEW_EVIDENCE, "review"),
                                            ("wrong-evidence-reference", NEW_EVIDENCE, "review"),
                                            ("missing-artifact", NEW_EVIDENCE, "review"),
                                            ("malformed-artifact", NEW_EVIDENCE, "review"),
                                            ("wrong-target", NEW_EVIDENCE, "review"),
                                            ("missing-target", NEW_EVIDENCE, "review")):
                folder = root / f"{mode}-{case}"
                workspace = folder / "workspace"
                workspace.mkdir(parents=True)
                initial = None if case == "missing-target" else (
                    baseline + b"\n# unrelated target revision\n" if case == "wrong-target" else baseline)
                if initial is not None:
                    (workspace / ENTITY).write_bytes(initial)
                if evidence is not None:
                    (workspace / "downstream.json").write_bytes(evidence)
                manifest = {p.name: digest(p.read_bytes()) for p in workspace.iterdir()}
                memory = folder / ("ADR.md" if mode == "adr" else "portable.json")
                wire = payload
                if case == "tampered-reason":
                    wire = payload.replace(REASON.encode(), b"Wrong approval reason.")
                    assert wire != payload
                elif case == "wrong-entity":
                    wire = payload.replace(ENTITY.encode(), b"other.py")
                    assert wire != payload
                elif case == "wrong-evidence-reference":
                    wire = payload.replace(b"downstream.json", b"other-policy.json")
                    assert wire != payload
                elif case == "missing-artifact":
                    wire = None
                elif case == "malformed-artifact":
                    wire = b"invalid artifact"
                if wire is not None:
                    memory.write_bytes(wire)
                env = dict(os.environ, SELVEDGE_NO_TELEMETRY="1",
                           SELVEDGE_NO_UPDATE_CHECK="1", PYTHONDONTWRITEBYTECODE="1")
                run = invoke([sys.executable, "-B", str(Path(__file__).resolve()), "--receiver",
                              mode, str(memory), str(workspace)], env=env, cwd=workspace)
                receipt = json.loads(run.stdout)
                assert receipt["action"] == wanted, receipt
                events = receipt["receipt"]
                if case in {"tampered-reason", "wrong-evidence-reference"}:
                    assert events[0]["facts"] != expected, events[0]
                elif case in {"missing-artifact", "malformed-artifact", "wrong-entity"}:
                    assert events[0]["facts"] != expected, events[0]
                else:
                    assert events[0]["facts"] == expected, events[0]
                assert events[0]["kind"] == "decision_read" and events[1]["kind"] == "evidence_read"
                assert all(a["ns"] <= b["ns"] for a,b in zip(events, events[1:]))
                assert events[0]["source_before_sha256"] == (digest(initial) if initial is not None else None)
                assert events[0]["sha256"] == (digest(wire) if wire is not None else None)
                manifest_file = folder / "manifest.json"
                manifest_file.write_text(json.dumps(manifest))
                after = (workspace / ENTITY).read_bytes() if (workspace / ENTITY).exists() else None
                if case == "missing-target":
                    assert after is None and len(events) == 2
                    assert {p.name: digest(p.read_bytes()) for p in workspace.iterdir()} == manifest
                    results.append({"mode": mode, "case": case, "action": wanted,
                                    "payload_bytes": len(wire) if wire is not None else None,
                                    "probes": "not run: missing target", "receipt": events,
                                    "changed_paths": [], "diff": ""})
                    continue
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
                assert (after != initial) == (wanted == "edit")
                assert checked.returncode == (0 if wanted == "edit" else 1)
                assert len(events) == (3 if wanted == "edit" else 2)
                if wanted == "edit":
                    assert events[-1]["sha256"] == digest(after) and events[-1]["kind"] == "write"
                results.append({"mode": mode, "case": case, "action": wanted,
                                "payload_bytes": len(wire) if wire is not None else None, "probes": probes,
                                "receipt": events, "changed_paths": verdict["actual_changed_paths"],
                                "diff": "".join(difflib.unified_diff(initial.decode().splitlines(True),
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
