"""Fail closed before PyPI upload; no network or package imports."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tarfile
import zipfile
from email.parser import Parser
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 test matrix
    import tomli as tomllib


def require_equal(label: str, actual: object, expected: object) -> None:
    if actual != expected:
        raise ValueError(f"{label}: expected {expected!r}, got {actual!r}")


def check_pins(label: str, content: str, version: str) -> None:
    pins = re.findall(r"uses:\s*masondelan/selvedge@v(\S+)", content)
    if not pins:
        raise ValueError(f"{label}: missing README Action pin")
    for pin in pins:
        require_equal(label, pin, version)


def check_release(root: Path, tag: str, dist: Path) -> None:
    if not re.fullmatch(r"v(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2,3}", tag):
        raise ValueError("Invalid release tag")
    version = tag[1:]

    def read(path: str) -> str:
        return (root / path).read_text(encoding="utf-8")

    def field(path: str, key: str, expected: str) -> None:
        require_equal(f"{path}:{key}", json.loads(read(path))[key], expected)

    require_equal("pyproject.toml:project.version", tomllib.loads(read("pyproject.toml"))["project"]["version"], version)
    require_equal("selvedge runtime", re.findall(r'^__version__ = "([^"]+)"$', read("selvedge/__init__.py"), re.M), [version])
    require_equal("plugin launcher", re.findall(r'^SELVEDGE_PLUGIN_PIN="([^"]+)"$', read("bin/selvedge-resolve"), re.M), [version])
    field(".claude-plugin/plugin.json", "version", version)
    field("manifest.json", "version", version)
    field("server.json", "version", version)
    packages = json.loads(read("server.json"))["packages"]
    require_equal("registry PyPI package versions", [p["version"] for p in packages if p["registryType"] == "pypi" and p["identifier"] == "selvedge"], [version])
    # npm has its own version axis; only its Python package pin is coupled.
    field("npm/package.json", "pypiVersion", version)
    check_pins("README.md", read("README.md"), version)

    wheel = f"selvedge-{version}-py3-none-any.whl"
    sdist = f"selvedge-{version}.tar.gz"
    require_equal("distribution file set", sorted(p.name for p in dist.iterdir()), sorted([wheel, sdist]))
    for name in (wheel, sdist):
        if not (dist / name).is_file() or (dist / name).is_symlink():
            raise ValueError(f"{name}: expected regular file")

    wheel_entry = f"selvedge-{version}.dist-info/METADATA"
    sdist_entry = f"selvedge-{version}/PKG-INFO"
    with zipfile.ZipFile(dist / wheel) as archive:
        require_equal("wheel metadata entries", [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")], [wheel_entry])
        wheel_metadata = archive.read(wheel_entry)
    with tarfile.open(dist / sdist, "r:gz") as archive:
        entries = [m for m in archive.getmembers() if m.name.endswith("/PKG-INFO")]
        require_equal("sdist metadata entries", [m.name for m in entries], [sdist_entry])
        if not entries[0].isfile():
            raise ValueError("sdist PKG-INFO is not a regular file")
        stream = archive.extractfile(entries[0])
        if stream is None:
            raise ValueError("sdist PKG-INFO is unreadable")
        sdist_metadata = stream.read()

    for label, raw in ((wheel, wheel_metadata), (sdist, sdist_metadata)):
        metadata = Parser().parsestr(raw.decode("utf-8"))
        require_equal(f"{label}:Name", metadata.get_all("Name"), ["selvedge"])
        require_equal(f"{label}:Version", metadata.get_all("Version"), [version])
        check_pins(f"{label}:description", metadata.get_payload(), version)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("--dist", type=Path, default=Path("dist"))
    args = parser.parse_args()
    try:
        check_release(Path(__file__).resolve().parent.parent, args.tag, args.dist)
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, tarfile.TarError) as exc:
        print(f"Release preflight failed: {exc}", file=sys.stderr)
        return 1
    print(f"Release preflight passed: {args.tag}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
