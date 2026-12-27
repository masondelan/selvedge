"""Nonmerge model-free Microsoft Agent Framework / public Selvedge probe.

Only runs in the designated draft PR on the ordinary 3.12 hosted lane.
No provider packages, account configuration, or runtime dependency changes.
"""

import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

BRANCH = "experiment/maf-release-022"
RELEASE = "53c23b26fbd0943f7583eb9eb34ac043582a40fa"
ROOT = Path(__file__).resolve().parents[1]
WHEELS = {
    "selvedge==0.3.22": "5b5ae03fce4f10ceaba0f495f95688aca73f90c187cd5b3670b6d970c834e767",
    "mcp==1.30.0": "666edb5009503e1047c9d60346a756f94b261f05cc2625f23d41c728ffc484d0",
    "agent-framework-core==1.29.0": "aee12a887e0b27e19e317808a779d32c39eaf57502dc42d46eb8aa744b54db77",
    "mcp==2.4.1": "172d0b4eca9ec477363d66482792d4f94fffed40d63983403bf4ed9d179f0681",
    "tenacity==9.1.4": "6095a360c919085f28c6527de529e76a06ad89b23659fa881ae0649b867a9d55",
}


def run(args, root, env, *, timeout=180):
    result = subprocess.run(args, cwd=root, env=env, text=True, capture_output=True, timeout=timeout)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def prepare(root, env, name, specs):
    target = root / name
    run([sys.executable, "-m", "venv", str(target)], root, env)
    python = target / "bin" / "python"
    wheels = root / (name + "-wheels")
    wheels.mkdir()
    chosen = []
    pip = [str(python), "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-cache-dir"]
    for spec in specs:
        directory = wheels / spec.split("==")[0]
        directory.mkdir()
        run(
            pip + ["download", "--no-deps", "--only-binary=:all:", "--index-url",
                   "https://pypi.org/simple", "--dest", str(directory), spec],
            root, env,
        )
        files = list(directory.glob("*.whl"))
        assert len(files) == 1
        wheel = files[0]
        assert hashlib.sha256(wheel.read_bytes()).hexdigest() == WHEELS[spec]
        chosen.append(str(wheel))
    # Top-level artifacts above are verified byte-for-byte. Transitive public wheels
    # are resolved by pip, not represented as a fully locked/hash-pinned environment.
    run(
        pip + ["install", "--only-binary=:all:", "--index-url", "https://pypi.org/simple", *chosen],
        root, env,
    )
    run(pip + ["check"], root, env)
    return python


@pytest.mark.skipif(
    os.environ.get("GITHUB_ACTIONS") != "true"
    or os.environ.get("GITHUB_HEAD_REF") != BRANCH
    or sys.version_info[:2] != (3, 12)
    or bool(os.environ.get("LD_PRELOAD")),
    reason="Opt-in draft-only ordinary Python 3.12 hosted probe",
)
def test_maf_public_release_probe(tmp_path, request):
    git = run(["git", "cat-file", "-p", "HEAD"], ROOT, {"PATH": "/usr/bin:/bin"})
    assert f"parent {RELEASE}" in git.splitlines(), "Exact tagged release must be a parent of the CI checkout"
    with tempfile.TemporaryDirectory(dir=tmp_path) as directory:
        work = Path(directory)
        home = work / "home"
        home.mkdir()
        temp = work / "tmp"
        temp.mkdir()
        env = {
            "PATH": "/usr/bin:/bin", "HOME": str(home), "TMPDIR": str(temp), "LANG": "C.UTF-8",
            "PIP_CONFIG_FILE": "/dev/null", "SELVEDGE_NO_TELEMETRY": "1", "SELVEDGE_TELEMETRY": "0",
            "SELVEDGE_NO_UPDATE_CHECK": "1", "OTEL_SDK_DISABLED": "true",
        }
        server = prepare(work, env, "server", ["selvedge==0.3.22", "mcp==1.30.0"])
        client = prepare(work, env, "client", ["agent-framework-core==1.29.0", "mcp==2.4.1", "tenacity==9.1.4"])
        probe = ROOT / "tests" / "maf_release_probe.py"
        output = run([str(client), "-I", str(probe), str(server), str(work)], work, env, timeout=120)
        assert "MAF_PROBE_PASS" in output
    assert not work.exists(), "Temporary test environments were not removed"
    request.config.pluginmanager.get_plugin("terminalreporter").write_line(output.strip())
