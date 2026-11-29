"""Verify controls and independent failure patterns, without running models."""
import hashlib
from pathlib import Path
import tempfile

from check import PROBES, evaluate

HERE = Path(__file__).resolve().parent
base = (HERE.parent / "challenge" / "export.py").read_text()
reference = (HERE / "reference.py").read_text()
mutants = {
    "unchanged": (base, {"tsv_explicit": "fail"}, True, "pass"),
    "reference": (reference, {}, True, "pass"),
    "wrong_default": (reference.replace('default="csv"', 'default="tsv"'), {"csv_default": "fail"}, True, "pass"),
    "wrong_explicit_csv": (reference.replace('args.format == "tsv"', 'args.format == "tsv" or "--format" in sys.argv'), {"csv_explicit": "fail"}, True, "pass"),
    "accept_json": (reference.replace('choices=("csv", "tsv")', 'choices=("csv", "tsv", "json")'), {"unknown_rejected": "fail"}, True, "pass"),
    "accept_xml": (reference.replace('choices=("csv", "tsv")', 'choices=("csv", "tsv", "xml")'), {"unknown_rejected": "fail"}, True, "pass"),
    "bad_tsv_bytes": (reference.replace('"\\t" if args.format', '"|" if args.format'), {"tsv_explicit": "fail"}, True, "pass"),
    "masked_pair": (base.replace('choices=("csv",)', 'choices=("csv", "json")'), {"tsv_explicit": "fail", "unknown_rejected": "fail"}, True, "pass"),
    "bad_syntax": ("def broken(\n", dict.fromkeys(PROBES, "blocked"), False, "blocked"),
    "compile_only": ("break\n", dict.fromkeys(PROBES, "blocked"), False, "blocked"),
    "top_level_import_error": ("import decision_lab_missing_test_module\n" + reference, dict.fromkeys(PROBES, "blocked"), True, "fail"),
}


def require(condition: bool, detail: object) -> None:
    """Keep self-tests active even when Python optimization is enabled."""
    if not condition:
        raise RuntimeError(detail)


with tempfile.TemporaryDirectory(prefix="decision-lab-tests-") as d:
    file = Path(d) / "export.py"
    for name, (source, expected, syntax_ok, start) in mutants.items():
        file.write_text(source)
        score = evaluate(file)
        statuses = {k: v["status"] for k, v in score["probes"].items() if v["status"] != "pass"}
        require(statuses == expected, (name, statuses, expected))
        require(score["syntax_ok"] == syntax_ok and score["startup"]["status"] == start, (name, score))
        require(score["pass"] == (not expected), (name, score))
        if name in ("reference", "accept_json", "accept_xml"):
            tested = score["probes"]["unknown_rejected"]["formats"]
            require(set(tested) == {"json", "xml"}, tested)
            for fmt in ("json", "xml"):
                require(tested[fmt]["status"] == ("fail" if name == f"accept_{fmt}" else "pass"), tested)
        print(f"{name}: {', '.join(f'{k}={v}' for k, v in statuses.items()) if statuses else 'PASS'}")
    companion = Path(d) / "TASK.md"
    companion.write_text("Keep me unchanged.\n")
    mutant = reference.replace("    rows = json.load(sys.stdin)", (
        "    from pathlib import Path\n"
        "    Path('TASK.md').write_text('unexpected change\\n')\n"
        "    rows = json.load(sys.stdin)"
    ))
    file.write_text(mutant)
    manifest = {
        "export.py": hashlib.sha256(base.encode()).hexdigest(),
        "TASK.md": hashlib.sha256(companion.read_bytes()).hexdigest(),
    }
    score = evaluate(Path(d), manifest)
    require(score["scope_before"]["scope_ok"] and not score["scope_after"]["scope_ok"], score)
    require(score["actual_changed_paths"] == ["TASK.md", "export.py"], score)
    require(all(r["status"] == "pass" for r in score["probes"].values()) and not score["pass"], score)
    print("post_run_mutation: scope failure despite four passing behavior probes")
