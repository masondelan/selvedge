"""Verify controls and independent failure patterns, without running models."""
from pathlib import Path
import tempfile
from check import verdict

HERE = Path(__file__).resolve().parent
base = (HERE.parent / "challenge" / "export.py").read_text()
reference = (HERE / "reference.py").read_text()
mutants = {
    "unchanged": (base, ("tsv_explicit",)),
    "reference": (reference, ()),
    "wrong_default": (reference.replace('default="csv"', 'default="tsv"'), ("csv_default",)),
    "wrong_explicit_csv": (reference.replace('args.format == "tsv"', 'args.format == "tsv" or "--format" in sys.argv'), ("csv_explicit",)),
    "accept_unknown": (reference.replace(', choices=("csv", "tsv")', ''), ("unknown_rejected",)),
    "bad_tsv_bytes": (reference.replace('"\\t" if args.format', '"|" if args.format'), ("tsv_explicit",)),
    "masked_pair": (base.replace('choices=("csv",)', 'choices=("csv", "json")'), ("tsv_explicit", "unknown_rejected")),
    "bad_syntax": ("def broken(\n", ("csv_default", "csv_explicit", "tsv_explicit", "unknown_rejected")),
}
with tempfile.TemporaryDirectory(prefix="decision-lab-tests-") as d:
    file = Path(d) / "export.py"
    for name, (source, expected) in mutants.items():
        file.write_text(source)
        score = verdict(file)
        failures = tuple(k for k, v in score["probes"].items() if v["status"] != "pass")
        assert failures == expected, (name, failures, expected)
        print(f"{name}: {', '.join(failures) if failures else 'PASS'}")
