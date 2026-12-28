"""Regression coverage for the public Decision Lab preparation script."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

LAB = Path(__file__).resolve().parents[1] / "examples" / "decision-lab"
SPEC = importlib.util.spec_from_file_location("decision_lab_prepare", LAB / "tools" / "prepare.py")
assert SPEC is not None and SPEC.loader is not None
prepare = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prepare)


class PrepareLabTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "nested" / "run"
        self.config = json.loads((LAB / "context" / "DECISIONS.json").read_text())
        self.records = [
            {
                "id": str(i),
                "change_type": event["kind"],
                "reasoning": event["reason"],
                "stale_when": event.get("stale_when", ""),
                "supersedes": "0" if i == 2 else None,
            }
            for i, event in enumerate(self.config["history"])
        ]

    def invoke(self, mode="selvedge"):
        with patch.object(sys, "argv", ["prepare.py", mode, str(self.out), "--selvedge", "bin/mock"]):
            prepare.main()

    def cli(self, version):
        """Model only the CLI replies needed by prepare; no external process."""
        seeded = []

        def run(args, **kwargs):
            cmd = args[1]
            if cmd == "--version":
                return subprocess.CompletedProcess(args, 0, version + "\n", "")
            if cmd == "log":
                seeded.append(self.records[len(seeded)])
                return subprocess.CompletedProcess(args, 0, "", "")
            if cmd == "supersede":
                seeded.append(self.records[2])
                return subprocess.CompletedProcess(args, 0, json.dumps(self.records[2]), "")
            if cmd == "diff":
                return subprocess.CompletedProcess(args, 0, json.dumps(seeded), "")
            raise AssertionError(f"unexpected CLI command: {cmd}")

        return run

    def test_exact_allowed_versions(self):
        for version in ("0.3.19", "0.3.20", "0.3.21", "0.3.22"):
            with self.subTest(version=version):
                self.out = self.root / version
                with (
                    patch.object(prepare.shutil, "which", return_value="bin/mock"),
                    patch.object(prepare.subprocess, "run", side_effect=self.cli(f"selvedge, version {version}")),
                ):
                    self.invoke()
                self.assertTrue((self.out / "workspace-manifest.json").is_file())

    def test_missing_version_preflight_allows_retry(self):
        with patch.object(prepare.shutil, "which", return_value=None), self.assertRaises(SystemExit) as exc:
            self.invoke()
        self.assertEqual(exc.exception.code, 2)
        self.assertFalse(self.out.exists())
        self.assertFalse(self.out.parent.exists())
        with (
            patch.object(prepare.shutil, "which", return_value="bin/mock"),
            patch.object(prepare.subprocess, "run", side_effect=self.cli("selvedge, version 0.3.22")),
        ):
            self.invoke()
        self.assertTrue((self.out / "workspace-manifest.json").is_file())

    def test_unknown_version_preflight_allows_retry(self):
        with (
            patch.object(prepare.shutil, "which", return_value="bin/mock"),
            patch.object(prepare.subprocess, "run", side_effect=self.cli("selvedge, version 0.3.23")) as run,
            self.assertRaises(SystemExit) as exc,
        ):
            self.invoke()
        self.assertEqual(exc.exception.code, 2)
        self.assertEqual(run.call_count, 1)
        self.assertFalse(self.out.exists())
        self.assertFalse(self.out.parent.exists())
        with (
            patch.object(prepare.shutil, "which", return_value="bin/mock"),
            patch.object(prepare.subprocess, "run", side_effect=self.cli("selvedge, version 0.3.21")),
        ):
            self.invoke()
        self.assertTrue((self.out / "workspace-manifest.json").is_file())

    def test_version_command_failure_leaves_no_output(self):
        with (
            patch.object(prepare.shutil, "which", return_value="bin/mock"),
            patch.object(prepare.subprocess, "run", side_effect=subprocess.CalledProcessError(1, ["mock", "--version"])),
            self.assertRaises(SystemExit) as exc,
        ):
            self.invoke()
        self.assertEqual(exc.exception.code, 2)
        self.assertFalse(self.out.exists())
        self.assertFalse(self.out.parent.exists())

    def test_version_preflight_uses_disposable_db_and_absolute_binary(self):
        actual_run = self.cli("selvedge, version 0.3.22")

        def run(args, **kwargs):
            self.assertEqual(args[0], str(Path("bin/mock").resolve()))
            env = kwargs["env"]
            self.assertEqual(env["SELVEDGE_NO_TELEMETRY"], "1")
            self.assertEqual(env["SELVEDGE_NO_UPDATE_CHECK"], "1")
            db = Path(env["SELVEDGE_DB"])
            cwd = Path(kwargs["cwd"])
            self.assertTrue(cwd.is_dir())
            if args[1] == "--version":
                self.assertFalse(self.out.exists())
                self.assertEqual(db.parent, cwd)
                self.assertNotEqual(db, self.out / "memory" / "decisions.sqlite3")
            else:
                self.assertEqual(cwd, self.out / "workspace")
                self.assertEqual(db, self.out / "memory" / "decisions.sqlite3")
            return actual_run(args, **kwargs)

        with (
            patch.object(prepare.shutil, "which", return_value="bin/mock"),
            patch.object(prepare.subprocess, "run", side_effect=run),
        ):
            self.invoke()

    def test_plain_never_checks_executable(self):
        with patch.object(prepare.shutil, "which", side_effect=AssertionError("plain should not check")):
            self.invoke("plain")
        self.assertEqual(
            (self.out / "workspace" / "DECISIONS.json").read_bytes(),
            (LAB / "context" / "DECISIONS.json").read_bytes(),
        )
        self.assertTrue((self.out / "workspace-manifest.json").is_file())
        self.assertFalse((self.out / "memory").exists())

    def test_existing_run_is_not_touched(self):
        self.out.mkdir(parents=True)
        sentinel = self.out / "keep.txt"
        sentinel.write_text("untouched")
        with (
            patch.object(prepare.shutil, "which", side_effect=AssertionError("existing run should not check")),
            self.assertRaises(SystemExit) as exc,
        ):
            self.invoke()
        self.assertEqual(exc.exception.code, 2)
        self.assertEqual(sentinel.read_text(), "untouched")
        self.assertEqual(list(self.out.iterdir()), [sentinel])

    def test_directory_created_during_preflight_is_not_touched(self):
        def version_check(args, **kwargs):
            self.out.mkdir(parents=True)
            (self.out / "keep.txt").write_text("untouched")
            return subprocess.CompletedProcess(args, 0, "selvedge, version 0.3.22\n", "")

        with (
            patch.object(prepare.shutil, "which", return_value="bin/mock"),
            patch.object(prepare.subprocess, "run", side_effect=version_check) as run,
            self.assertRaises(SystemExit) as exc,
        ):
            self.invoke()
        self.assertEqual(exc.exception.code, 2)
        self.assertEqual(run.call_count, 1)
        self.assertEqual((self.out / "keep.txt").read_text(), "untouched")
        self.assertEqual(list(self.out.iterdir()), [self.out / "keep.txt"])

    def test_dangling_run_symlink_is_not_followed(self):
        self.out.parent.mkdir()
        target = self.root / "target"
        self.out.symlink_to(target, target_is_directory=True)
        with self.assertRaises(SystemExit) as exc:
            self.invoke("plain")
        self.assertEqual(exc.exception.code, 2)
        self.assertTrue(self.out.is_symlink())
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
