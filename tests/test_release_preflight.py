"""Exercise the exact release command without running the upload workflow."""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VERSION = json.loads((ROOT / "server.json").read_text())["version"]
TAG = "v" + VERSION
WHEEL = f"selvedge-{VERSION}-py3-none-any.whl"
SDIST = f"selvedge-{VERSION}.tar.gz"
WHEEL_ENTRY = f"selvedge-{VERSION}.dist-info/METADATA"
SDIST_ENTRY = f"selvedge-{VERSION}/PKG-INFO"
SOURCE = [
    "pyproject.toml",
    "selvedge/__init__.py",
    "bin/selvedge-resolve",
    ".claude-plugin/plugin.json",
    "manifest.json",
    "server.json",
    "npm/package.json",
    "README.md",
]


def metadata(version=VERSION, pin=VERSION):
    return (
        f"Metadata-Version: 2.4\nName: selvedge\nVersion: {version}\n\n"
        f"uses: masondelan/selvedge@v{pin}\n"
    ).encode()


def write_wheel(root, data):
    with zipfile.ZipFile(root / "dist" / WHEEL, "w") as archive:
        archive.writestr(WHEEL_ENTRY, data)


def write_sdist(root, data):
    with tarfile.open(root / "dist" / SDIST, "w:gz") as archive:
        entry = tarfile.TarInfo(SDIST_ENTRY)
        entry.size = len(data)
        archive.addfile(entry, io.BytesIO(data))


@pytest.fixture
def release(tmp_path):
    for path in [*SOURCE, "scripts/check_release.py"]:
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, target)
    # All controls isolate one inconsistency against otherwise valid artifacts.
    (tmp_path / "dist").mkdir()
    write_wheel(tmp_path, metadata())
    write_sdist(tmp_path, metadata())
    return tmp_path


def run(root, tag=TAG):
    return subprocess.run(
        [sys.executable, "scripts/check_release.py", tag],
        cwd=root, capture_output=True, text=True, timeout=30,
    )


def test_valid_release(release):
    result = run(release)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("tag", ["0.1.2", "v0.1.2+beta", "v0.0.0", "v00.1.2"])
def test_bad_tag(release, tag):
    assert run(release, tag).returncode == 1


@pytest.mark.parametrize("path,pattern", [
    ("pyproject.toml", r'^version = "([^"]+)"'),
    ("selvedge/__init__.py", r'^__version__ = "([^"]+)"'),
    ("bin/selvedge-resolve", r'^SELVEDGE_PLUGIN_PIN="([^"]+)"'),
    (".claude-plugin/plugin.json", r'"version": "([^"]+)"'),
    ("manifest.json", r'"version": "([^"]+)"'),
    ("server.json", r'^  "version": "([^"]+)"'),
    ("server.json", r'^      "version": "([^"]+)"'),
    ("npm/package.json", r'"pypiVersion": "([^"]+)"'),
    ("README.md", r'uses:\s*masondelan/selvedge@v(\S+)'),
])
def test_each_stale_source_surface(release, path, pattern):
    file = release / path
    content = file.read_text()
    match = re.search(pattern, content, re.M)
    assert match and match[1] == VERSION
    file.write_text(content[:match.start(1)] + "0.0.0" + content[match.end(1):])
    assert run(release).returncode == 1


@pytest.mark.parametrize("writer", [write_wheel, write_sdist])
@pytest.mark.parametrize("data", [metadata(version="0.0.0"), metadata(pin="0.0.0")])
def test_stale_artifact(release, writer, data):
    writer(release, data)
    assert run(release).returncode == 1


@pytest.mark.parametrize("name", [WHEEL, SDIST])
def test_missing_artifact(release, name):
    (release / "dist" / name).unlink()
    assert run(release).returncode == 1


def test_extra_wheel(release):
    shutil.copyfile(release / "dist" / WHEEL, release / "dist" / "extra.whl")
    assert run(release).returncode == 1


def test_duplicate_metadata(release):
    with zipfile.ZipFile(release / "dist" / WHEEL, "a") as archive:
        archive.writestr("extra.dist-info/METADATA", metadata())
    assert run(release).returncode == 1


def test_workflow_checks_before_upload():
    workflow = (ROOT / ".github/workflows/publish.yml").read_text()
    assert workflow.index("python -m build") < workflow.index("python scripts/check_release.py") < workflow.index("uses: pypa/gh-action-pypi-publish")


@pytest.mark.skipif(
    sys.version_info[:2] != (3, 12) or bool(os.environ.get("LD_PRELOAD")),
    reason="Build real release artifacts once in the ordinary Python 3.12 lane",
)
def test_real_release_artifacts(tmp_path):
    # Use the installed dev build backend; building never uploads artifacts.
    # The default build produces a wheel from the sdist, not a synthetic archive.
    dist = tmp_path / "dist"
    build_result = subprocess.run(
        [sys.executable, "-m", "build", "--no-isolation", "--outdir", str(dist)],
        cwd=ROOT, capture_output=True, text=True, timeout=180,
    )
    assert build_result.returncode == 0, build_result.stdout + build_result.stderr
    result = subprocess.run(
        [sys.executable, "scripts/check_release.py", TAG, "--dist", str(dist)],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Release preflight passed: {TAG}" in result.stdout
