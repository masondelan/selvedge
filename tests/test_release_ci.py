"""Release-gate rehearsal: local Git and synthetic read-only API receipts only."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Hosted release workflow uses Bash and POSIX tools")

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts/check_release_ci.py"
WORKFLOW = ROOT / ".github/workflows/publish.yml"
JOBS = [
    "lint", "test (3.10)", "test (3.11)", "test (3.12)", "test (3.13)", "test (3.14)",
    "MCP wheel (Python 3.10, floor)", "MCP wheel (Python 3.10, latest)",
    "MCP wheel (Python 3.14, floor)", "MCP wheel (Python 3.14, latest)",
    "sqlite 3.37.2", "sqlite 3.42.0", "sqlite 3.45.3",
]


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def rehearsal(tmp_path):
    source = tmp_path / "repo"
    source.mkdir()
    git(source, "init", "-b", "main")
    git(source, "config", "user.email", "fixture@example.invalid")
    git(source, "config", "user.name", "Fixture")
    git(source, "commit", "--allow-empty", "-m", "main")
    main = git(source, "rev-parse", "HEAD")
    git(source, "update-ref", "refs/remotes/origin/main", main)
    git(source, "tag", "v0.0.1")
    git(source, "tag", "-a", "v0.0.2", "-m", "annotated")
    git(source, "checkout", "-b", "other")
    git(source, "commit", "--allow-empty", "-m", "unmerged")
    other = git(source, "rev-parse", "HEAD")
    git(source, "tag", "v0.0.3")
    git(source, "checkout", "main")
    # Real local Git repository; no credentials and no remote API traffic.
    run = {
        "id": 123, "head_sha": main, "head_branch": "main", "event": "push",
        "name": "Tests", "path": ".github/workflows/test.yml", "created_at": "2026-01-01T00:00:00Z",
        "head_repository": {"full_name": "fixture/repo"}, "status": "completed",
        "conclusion": "success", "run_attempt": 1,
    }
    jobs = [
        {"name": name, "status": "completed", "conclusion": "success", "head_sha": main, "run_id": 123}
        for name in JOBS
    ]
    stub = tmp_path / "bin"
    stub.mkdir()
    gh = stub / "gh"
    gh.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "args = sys.argv[1:]\n"
        "assert args[:3] == ['api', '--method', 'GET']\n"
        "assert not os.environ.get('GH_TOKEN') and not os.environ.get('GITHUB_TOKEN')\n"
        "assert not os.environ.get('GH_ENTERPRISE_TOKEN')\n"
        "if args[3] == 'repos/fixture/repo/actions/workflows/test.yml/runs':\n"
        "    assert args[4:] == ['-f', 'head_sha='+os.environ['FIXTURE_MAIN'], '-f', 'branch=main', '-f', 'event=push', '-f', 'per_page=100']\n"
        "    print(os.environ['FIXTURE_RUNS'])\n"
        "elif args[3] == 'repos/fixture/repo/actions/runs/123/attempts/1/jobs':\n"
        "    assert args[4:] == ['-f', 'per_page=100']\n"
        "    print(os.environ['FIXTURE_JOBS'])\n"
        "else: sys.exit(9)\n"
    )
    gh.chmod(0o700)
    env = {
        **os.environ, "PATH": str(stub) + os.pathsep + os.environ["PATH"],
        "GITHUB_REPOSITORY": "fixture/repo", "GITHUB_REF": "refs/tags/v0.0.1",
        "GITHUB_SHA": main, "GITHUB_EVENT_NAME": "push", "FIXTURE_MAIN": main,
    }
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"):
        env.pop(key, None)
    return source, main, other, run, jobs, env


@pytest.mark.parametrize("path", [
    ".github/workflows/test.yml", ".github/workflows/test.yml@main",
    ".github/workflows/test.yml@refs/heads/main",
])
@pytest.mark.parametrize("mode", ["lightweight", "annotated_object", "annotated_commit"])
def test_exact_main_receipt_accepts(rehearsal, mode, path):
    source, main, _, run, jobs, env = rehearsal
    run["path"] = path
    if mode != "lightweight":
        env["GITHUB_REF"] = "refs/tags/v0.0.2"
        if mode == "annotated_object":
            env["GITHUB_SHA"] = git(source, "rev-parse", "refs/tags/v0.0.2")
    env["FIXTURE_RUNS"] = json.dumps({"total_count": 1, "workflow_runs": [run]})
    env["FIXTURE_JOBS"] = json.dumps({"total_count": len(jobs), "jobs": jobs})
    result = subprocess.run([sys.executable, str(HELPER)], cwd=source, env=env,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == main


@pytest.mark.parametrize("mode", [
    "no_run", "wrong_head", "wrong_branch", "wrong_event", "wrong_workflow", "wrong_repo",
    "wrong_workflow_suffix", "wrong_workflow_tag_suffix", "wrong_workflow_main_suffix",
    "newer_red", "newer_pending", "incomplete_runs", "missing_job", "failed_job",
    "skipped_job", "wrong_job_head", "wrong_job_run", "duplicate_job", "wrong_checkout",
    "moved_tag", "unmerged", "missing_tag", "invalid_ref", "wrong_trigger", "api_error",
])
def test_release_gate_fails_closed(rehearsal, mode):
    source, main, other, run, jobs, env = rehearsal
    runs = [run]
    if mode == "no_run":
        runs = []
    elif mode == "wrong_head":
        run["head_sha"] = other
    elif mode == "wrong_branch":
        run["head_branch"] = "other"
    elif mode == "wrong_event":
        run["event"] = "pull_request"
    elif mode == "wrong_workflow":
        run["path"] = ".github/workflows/publish.yml"
    elif mode == "wrong_workflow_suffix":
        run["path"] = ".github/workflows/test.yml@other"
    elif mode == "wrong_workflow_tag_suffix":
        run["path"] = ".github/workflows/test.yml@refs/tags/v0.0.1"
    elif mode == "wrong_workflow_main_suffix":
        run["path"] = ".github/workflows/publish.yml@main"
    elif mode == "wrong_repo":
        run["head_repository"] = {"full_name": "other/repo"}
    elif mode.startswith("newer_"):
        runs.append({**run, "id": 124, "created_at": "2026-01-02T00:00:00Z",
                     "status": "completed" if mode == "newer_red" else "in_progress",
                     "conclusion": "failure" if mode == "newer_red" else None})
    elif mode == "missing_job":
        jobs.pop()
    elif mode == "failed_job":
        jobs[0]["conclusion"] = "failure"
    elif mode == "skipped_job":
        jobs[0]["conclusion"] = "skipped"
    elif mode == "wrong_job_head":
        jobs[0]["head_sha"] = other
    elif mode == "wrong_job_run":
        jobs[0]["run_id"] = 98
    elif mode == "duplicate_job":
        jobs[-1]["name"] = jobs[0]["name"]
    elif mode == "wrong_checkout":
        git(source, "checkout", "other")
    elif mode == "moved_tag":
        git(source, "tag", "-f", "v0.0.1", other)
    elif mode == "unmerged":
        git(source, "checkout", "other")
        env.update({"GITHUB_REF": "refs/tags/v0.0.3", "GITHUB_SHA": other})
    elif mode == "missing_tag":
        env["GITHUB_REF"] = "refs/tags/v0.0.9"
    elif mode == "invalid_ref":
        env["GITHUB_REF"] = "refs/heads/main"
    elif mode == "wrong_trigger":
        env["GITHUB_EVENT_NAME"] = "workflow_dispatch"
    elif mode == "api_error":
        env["GITHUB_REPOSITORY"] = "unexpected/repo"  # mock exits nonzero
    before = git(source, "show-ref")
    env["FIXTURE_RUNS"] = json.dumps({"total_count": len(runs) + (mode == "incomplete_runs"),
                                     "workflow_runs": runs})
    env["FIXTURE_JOBS"] = json.dumps({"total_count": len(jobs), "jobs": jobs})
    result = subprocess.run([sys.executable, str(HELPER)], cwd=source, env=env,
                            capture_output=True, text=True)
    assert result.returncode == 1 and result.stdout == ""
    assert "Release blocked" in result.stderr
    assert git(source, "show-ref") == before


def _step_script(name):
    """Extract this exact run block, without a YAML runtime dependency."""
    text = WORKFLOW.read_text()
    step = text.split(f"      - name: {name}\n", 1)[1]
    block = step.split("        run: |\n", 1)[1].split("\n      - name:", 1)[0]
    return "\n".join(line[10:] for line in block.splitlines() if line.startswith("          "))


@pytest.mark.parametrize("mode", ["same", "annotated", "changed_package", "changed_manifest", "extra_file", "moved_tag"])
def test_publish_input_check_is_local_and_fail_closed(tmp_path, rehearsal, mode):
    import hashlib

    source, main, other, _, _, env = rehearsal
    remote_parent = tmp_path / "remote"
    (remote_parent / "fixture").mkdir(parents=True)
    remote = remote_parent / "fixture/repo.git"
    subprocess.run(["git", "clone", "--bare", str(source), str(remote)],
                   check=True, capture_output=True)
    publish = tmp_path / "publish"
    dist = publish / "release-input" / "dist"
    dist.mkdir(parents=True)
    wheel, sdist = dist / "fixture.whl", dist / "fixture.tar.gz"
    wheel.write_bytes(b"wheel")
    sdist.write_bytes(b"sdist")
    manifest = dist.parent / "SHA256SUMS"
    manifest.write_text("".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  dist/{p.name}\n"
                                for p in (wheel, sdist)))
    original_manifest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    env.update({"GITHUB_SERVER_URL": str(remote_parent), "EXPECTED_COMMIT": main,
                "EXPECTED_MANIFEST_SHA256": original_manifest})
    if mode == "annotated":
        env["GITHUB_REF"] = "refs/tags/v0.0.2"
    elif mode == "changed_package":
        wheel.write_bytes(b"bad")
    elif mode == "changed_manifest":
        wheel.write_bytes(b"bad")
        manifest.write_text("".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  dist/{p.name}\n"
                                    for p in (wheel, sdist)))
    elif mode == "extra_file":
        (dist / "unexpected.txt").write_bytes(b"extra")
    elif mode == "moved_tag":
        git(remote, "tag", "-f", "v0.0.1", other)
    result = subprocess.run(["bash", "-eo", "pipefail", "-c",
                             _step_script("Verify artifacts and confirm tag has not moved")],
                            cwd=publish, env=env, capture_output=True, text=True)
    assert (result.returncode == 0) == (mode in {"same", "annotated"}), result.stderr


@pytest.mark.parametrize("artifact_id,manifest_hash,expected", [
    ("1234", "a" * 64, True),
    ("", "a" * 64, False),
    ("not-an-id", "a" * 64, False),
    ("1234", "", False),
])
def test_prepared_artifact_identity_required_before_download(artifact_id, manifest_hash, expected):
    result = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", _step_script("Require prepared artifact identity")],
        env={**os.environ, "ARTIFACT_ID": artifact_id, "EXPECTED_MANIFEST_SHA256": manifest_hash},
        capture_output=True, text=True,
    )
    assert (result.returncode == 0) == expected


@pytest.mark.parametrize("mode", ["unchanged", "moved", "deleted"])
def test_recheck_after_upload_stops_release_and_registry(tmp_path, rehearsal, mode):
    source, main, other, _, _, env = rehearsal
    remote_parent = tmp_path / "remote"
    (remote_parent / "fixture").mkdir(parents=True)
    remote = remote_parent / "fixture/repo.git"
    subprocess.run(["git", "clone", "--bare", str(source), str(remote)],
                   check=True, capture_output=True)
    import hashlib

    dist = tmp_path / "release-input" / "dist"
    dist.mkdir(parents=True)
    wheel, sdist = dist / "fixture.whl", dist / "fixture.tar.gz"
    wheel.write_bytes(b"wheel")
    sdist.write_bytes(b"sdist")
    manifest = dist.parent / "SHA256SUMS"
    manifest.write_text("".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  dist/{p.name}\n"
                                for p in (wheel, sdist)))
    env.update({"GITHUB_SERVER_URL": str(remote_parent), "EXPECTED_COMMIT": main,
                "GITHUB_REF": "refs/tags/v0.0.2",
                "EXPECTED_MANIFEST_SHA256": hashlib.sha256(manifest.read_bytes()).hexdigest()})
    # This only simulates time passing during an upload. No upload or
    # release action is executed. A real local annotated tag is changed
    # or removed between the two observed checks.
    first = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", _step_script("Verify artifacts and confirm tag has not moved")],
        cwd=tmp_path, env=env, capture_output=True, text=True,
    )
    assert first.returncode == 0, first.stderr
    if mode == "moved":
        git(remote, "tag", "-f", "v0.0.2", other)
    elif mode == "deleted":
        git(remote, "tag", "-d", "v0.0.2")
    for name in ("Recheck tag before GitHub Release", "Recheck tag before MCP Registry authentication"):
        result = subprocess.run(["bash", "-eo", "pipefail", "-c", _step_script(name)],
                                cwd=tmp_path, env=env, capture_output=True, text=True)
        assert (result.returncode == 0) == (mode == "unchanged"), result.stderr

    workflow = WORKFLOW.read_text()
    assert workflow.index("name: Publish to PyPI") < workflow.index("name: Recheck tag before GitHub Release") < workflow.index("name: Create GitHub Release")
    assert workflow.index("name: Recheck tag before MCP Registry authentication") < workflow.index("name: Authenticate to MCP Registry")
    assert "name: Recheck tag before MCP Registry authentication\n        if: github.event_name == 'push'" in workflow
    assert "tag_name: ${{ github.ref_name }}" in workflow
    assert "target_commitish: ${{ needs.prepare.outputs.commit }}" in workflow
