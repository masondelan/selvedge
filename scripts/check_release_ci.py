"""Fail-closed preflight for a version-tag push; never publishes or changes Git."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

_EXPECTED_JOBS = {
    "lint",
    *(f"test ({python})" for python in ("3.10", "3.11", "3.12", "3.13", "3.14")),
    *(f"MCP wheel (Python {python}, {sdk})"
      for python in ("3.10", "3.14") for sdk in ("floor", "latest")),
    *(f"sqlite {version}" for version in ("3.37.2", "3.42.0", "3.45.3")),
}


def _command(*args: str) -> str:
    return subprocess.run(
        args, check=True, capture_output=True, text=True, timeout=60,
    ).stdout.strip()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def verify(repo: str, ref: str, event_sha: str) -> str:
    """Return the tested tag's peeled commit or raise; no mutable operations."""
    _require(bool(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)),
             "invalid repository")
    _require(bool(re.fullmatch(r"refs/tags/v(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2,3}", ref)),
             "invalid release tag ref")
    _require(bool(re.fullmatch(r"[0-9a-f]{40}", event_sha)), "invalid event SHA")
    commit = _command("git", "rev-parse", "--verify", ref + "^{commit}")
    _require(commit == _command("git", "rev-parse", "--verify", event_sha + "^{commit}"),
             "tag does not resolve to the push event commit")
    _require(commit == _command("git", "rev-parse", "--verify", "HEAD^{commit}"),
             "checkout is not the tag commit")
    _command("git", "merge-base", "--is-ancestor", commit, "refs/remotes/origin/main")

    query = json.loads(_command(
        "gh", "api", "--method", "GET", f"repos/{repo}/actions/workflows/test.yml/runs",
        "-f", f"head_sha={commit}", "-f", "branch=main", "-f", "event=push",
        "-f", "per_page=100",
    ))
    runs = query["workflow_runs"]
    _require(bool(runs) and query["total_count"] == len(runs) <= 100,
             "no exact Tests run, or incomplete run list")
    _require(all(
        run["head_sha"] == commit and run["head_branch"] == "main"
        and run["event"] == "push" and run["name"] == "Tests"
        # GitHub's REST example includes a ref suffix on workflow paths.
        # Keep the exact Tests file and allow only main's documented forms.
        and run["path"] in (
            ".github/workflows/test.yml",
            ".github/workflows/test.yml@main",
            ".github/workflows/test.yml@refs/heads/main",
        )
        and run["head_repository"]["full_name"] == repo
        for run in runs
    ), "unexpected Tests run identity")
    latest = max(runs, key=lambda run: (run["created_at"], run["id"]))
    _require(latest["status"] == "completed" and latest["conclusion"] == "success",
             "latest exact Tests run is not successful")
    run_id, attempt = latest["id"], latest["run_attempt"]
    _require(type(run_id) is int and run_id > 0 and type(attempt) is int and attempt > 0,
             "invalid Tests run or attempt identifier")
    result = json.loads(_command(
        "gh", "api", "--method", "GET",
        f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs",
        "-f", "per_page=100",
    ))
    jobs = result["jobs"]
    _require(
        result["total_count"] == len(jobs) == len(_EXPECTED_JOBS)
        and {job["name"] for job in jobs} == _EXPECTED_JOBS
        and all(job["status"] == "completed" and job["conclusion"] == "success"
                and job["head_sha"] == commit and job["run_id"] == run_id
                for job in jobs),
        "exact Tests attempt did not complete every required job successfully",
    )
    return commit


def main() -> int:
    try:
        if os.environ.get("GITHUB_EVENT_NAME") != "push":
            raise ValueError("release CI gate is for tag pushes only")
        commit = verify(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_REF"],
                        os.environ["GITHUB_SHA"])
    except (OSError, subprocess.SubprocessError, TypeError, KeyError, ValueError):
        # API errors may contain credentials; keep stderr free of raw responses.
        print("Release blocked: exact tag/main Tests verification failed.", file=sys.stderr)
        return 1
    print(commit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
