"""Actual Git fixture with independent truth labels and file-only comparator."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from selvedge.models import ChangeEvent
from selvedge.storage import SelvedgeStorage


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], text=True,
        env=dict(os.environ, GIT_AUTHOR_DATE="2020-01-01T00:00:00Z",
                 GIT_COMMITTER_DATE="2020-01-01T00:00:00Z"),
    ).strip()


def create_repo(repo: Path, files: dict[str, str]) -> str:
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "fixture@example.invalid")
    git(repo, "config", "user.name", "Fixture")
    for rel, content in files.items():
        (repo / rel).write_text(content)
    return commit(repo, "base")


def commit(repo: Path, msg: str) -> str:
    git(repo, "add", ".")
    git(repo, "commit", "-qm", msg, "--allow-empty")
    return git(repo, "rev-parse", "HEAD")


def run_cli(repo: Path, db: Path, *args: str) -> tuple[int, dict]:
    env = dict(os.environ, SELVEDGE_DB=str(db), SELVEDGE_QUIET="1", CI="1")
    p = subprocess.run([str(Path(sys.executable).parent / "selvedge"), "verify", *args, "--json"],
                       cwd=repo, env=env, capture_output=True, text=True, timeout=90)
    assert p.stdout, p.stderr
    return p.returncode, json.loads(p.stdout)


def record(storage: SelvedgeStorage, entity: str, rev: str, event_id: str) -> None:
    storage.log_event(ChangeEvent(
        id=event_id, entity_path=entity, entity_type="function" if "::" in entity else "file",
        change_type="modify", git_commit=rev,
    ))


def test_actual_40_commit_fixture(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    initial = "def f():\n    return 0\n\ndef g():\n    return 0\n"
    base = create_repo(repo, {"one.py": initial, "other.py": "def z():\n    return 0\n"})
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    expected = {}
    baseline_flags = []
    unlogged = []
    for i in range(1, 41):
        category = ("truthful", "untouched", "wrong", "unlogged")[(i - 1) // 10]
        (repo / "one.py").write_text(initial.replace("return 0", f"return {i}", 1))
        rev = commit(repo, f"case {i}")
        if category == "unlogged":
            unlogged.append(rev)
            continue
        entity = {"truthful": "one.py::f", "untouched": "other.py",
                  "wrong": "one.py::g"}[category]
        event_id = f"case-{i}"
        expected[event_id] = "verified" if category == "truthful" else "false_claim"
        record(storage, entity, rev, event_id)
        names = git(repo, "diff", "--name-only", rev + "^", rev).splitlines()
        baseline_flags.append((category, entity.split("::")[0] not in names))
    final = git(repo, "rev-parse", "HEAD")
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    status_before = git(repo, "status", "--porcelain")
    code, report = run_cli(repo, db, base + ".." + final)
    assert code == 1 and report["commits"] == 40
    actual = {r["event_id"]: r["verdict"] for r in report["items"] if r["event_id"]}
    assert actual == expected
    assert sum(flag for _, flag in baseline_flags) == 10
    assert sum(flag for category, flag in baseline_flags if category == "wrong") == 0
    assert all(any(r["commit"] == rev and r["verdict"] == "unexplained"
                   for r in report["items"]) for rev in unlogged)
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    assert not any(Path(str(db) + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))
    assert git(repo, "status", "--porcelain") == status_before


def test_mixed_nested_and_empty_claim(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    initial = "FLAG = 0\n\ndef outer():\n    def inner():\n        return 0\n    return inner()\n"
    base = create_repo(repo, {"nested.py": initial})
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    (repo / "nested.py").write_text(initial.replace("FLAG = 0", "FLAG = 1")
                                  .replace("return 0", "return 1"))
    rev = commit(repo, "mixed")
    record(storage, "nested.py::outer", rev, "outer")
    record(storage, "nested.py::outer.inner", rev, "inner")
    empty = commit(repo, "empty")
    record(storage, "nested.py::outer.inner", empty, "empty")
    code, report = run_cli(repo, db, base + ".." + empty)
    assert code == 1
    by_id = {r["event_id"]: r["verdict"] for r in report["items"] if r["event_id"]}
    assert by_id == {"outer": "unresolvable", "inner": "verified", "empty": "false_claim"}
    assert any(r["entity"] == "nested.py" and r["verdict"] == "unexplained"
               for r in report["items"])


def test_unknowns_and_invalid_revision(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base = create_repo(repo, {"one.py": "def f():\n    return 0\n"})
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    rev = commit(repo, "empty")
    record(storage, "one.py::f", "", "missing")
    record(storage, "one.py::f", "ff" * 20, "unmatched")
    code, report = run_cli(repo, db, rev)
    assert code == 3 and report["counts"] == {"unresolvable": 2}
    assert run_cli(repo, db, "no-such-revision")[0] == 2
    assert run_cli(repo, db, base + ".." + base)[0] == 3

def test_decorator_duplicate_rename_and_revert(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    initial = "def deco(f):\n    return f\n\n@deco\ndef f():\n    return 0\n"
    base = create_repo(repo, {"one.py": initial, "other.py": "def z():\n    return 0\n"})
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    (repo / "one.py").write_text(initial.replace("@deco", "@deco()"))
    rev = commit(repo, "decorator")
    record(storage, "one.py::f", rev, "decorator")
    record(storage, "one.py::deco", rev, "wrong")
    (repo / "one.py").write_text(initial)
    revert = commit(repo, "revert")
    record(storage, "one.py::f", revert, "restore")
    (repo / "one.py").write_text(initial + "\ndef f():\n    return 1\n")
    duplicate = commit(repo, "duplicate")
    record(storage, "one.py::f", duplicate, "ambiguous")
    (repo / "other.py").rename(repo / "moved.py")
    rename = commit(repo, "rename")
    record(storage, "moved.py", rename, "rename")
    code, report = run_cli(repo, db, base + ".." + rename)
    assert code == 1
    actual = {r["event_id"]: r["verdict"] for r in report["items"] if r["event_id"]}
    assert actual == {
        "decorator": "verified", "wrong": "false_claim", "restore": "verified",
        "ambiguous": "unresolvable", "rename": "unresolvable",
    }


def test_directive_only_and_missing_parent(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    initial = "def f():\n    return 0  # noqa\n\ndef g():\n    return 0\n"
    base = create_repo(repo, {"one.py": initial})
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    (repo / "one.py").write_text(initial.replace("  # noqa", "")
                                  .replace("def g():", "def g():  # noqa"))
    rev = commit(repo, "move-directive")
    record(storage, "one.py::f", rev, "directive")
    code, report = run_cli(repo, db, base + ".." + rev)
    assert code == 3
    assert next(r for r in report["items"] if r["event_id"] == "directive")["verdict"] == "unresolvable"
    shallow = tmp_path / "shallow"
    subprocess.check_call(["git", "clone", "--depth=1", repo.as_uri(), str(shallow)],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    code, report = run_cli(shallow, db, rev)
    assert code == 3
    assert any(r["reason"] == "parent_or_diff_missing" for r in report["items"])

def test_mixed_source_text_and_ast_edits(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    initial = "# header\n\ndef f():\n    # original note\n    return 0\n\ndef g():\n    return 0\n"
    base = create_repo(repo, {"one.py": initial})
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    (repo / "one.py").write_text(initial.replace("# original note", "# corrected note")
                                  .replace("# header", "# revised header")
                                  .replace("def g():\n    return 0", "def g():\n    return 1"))
    rev = commit(repo, "mixed source and AST")
    record(storage, "one.py::f", rev, "text")
    record(storage, "one.py::g", rev, "ast")
    code, report = run_cli(repo, db, base + ".." + rev)
    assert code == 3
    actual = {r["event_id"]: r["verdict"] for r in report["items"] if r["event_id"]}
    assert actual == {"text": "unresolvable", "ast": "verified"}
    assert any(r["reason"] == "python_module_text_drift" for r in report["items"])


def test_nested_source_only_does_not_implicate_outer(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    initial = "def f():\n    def g():\n        # note\n        return 0\n    return g()\n"
    base = create_repo(repo, {"one.py": initial})
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    (repo / "one.py").write_text(initial.replace("# note", "# corrected"))
    rev = commit(repo, "nested source only")
    record(storage, "one.py::f", rev, "outer")
    record(storage, "one.py::f.g", rev, "inner")
    code, report = run_cli(repo, db, base + ".." + rev)
    assert code == 1
    actual = {r["event_id"]: r["verdict"] for r in report["items"] if r["event_id"]}
    assert actual == {"outer": "false_claim", "inner": "unresolvable"}


def test_actual_cross_repo_prefix_collision(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    roots = [create_repo(repo, {"one.py": "def f():\n    return 0\n", "id.txt": repo.name})
             for repo in (a, b)]
    trees = []
    for repo in (a, b):
        (repo / "one.py").write_text("def f():\n    return 1\n")
        git(repo, "add", ".")
        trees.append(git(repo, "write-tree"))

    def raw(index: int, n: int) -> bytes:
        return (f"tree {trees[index]}\nparent {roots[index]}\n"
                "author Fixture <fixture@example.invalid> 1700000000 +0000\n"
                "committer Fixture <fixture@example.invalid> 1700000000 +0000\n\n"
                f"candidate {n}\n").encode()

    def oid(data: bytes) -> str:
        return hashlib.sha1(f"commit {len(data)}\0".encode() + data).hexdigest()

    seen = {oid(raw(0, n))[:4]: raw(0, n) for n in range(2048)}
    second = next(raw(1, n) for n in range(2048) if oid(raw(1, n))[:4] in seen)
    first = seen[oid(second)[:4]]
    a_oid, b_oid = oid(first), oid(second)
    assert a_oid != b_oid and a_oid[:4] == b_oid[:4]
    for repo, data, expected in ((a, first, a_oid), (b, second, b_oid)):
        observed = subprocess.check_output(
            ["git", "-C", str(repo), "hash-object", "-w", "-t", "commit", "--stdin"],
            input=data,
        ).decode().strip()
        assert observed == expected
        git(repo, "update-ref", "HEAD", observed)
    db = tmp_path / "a.db"
    storage = SelvedgeStorage(db)
    record(storage, "one.py::f", a_oid[:4], "wrong-prefix")
    record(storage, "one.py::f", a_oid, "wrong-full")
    code, report = run_cli(b, db, b_oid)
    assert code == 1  # B's changed function is unexplained by A's records.
    by_id = {r["event_id"]: (r["verdict"], r["reason"]) for r in report["items"] if r["event_id"]}
    assert by_id == {
        "wrong-prefix": ("unresolvable", "abbreviated_commit_unbound"),
        "wrong-full": ("unresolvable", "unmatched_or_ambiguous_commit"),
    }

def test_trailing_indented_comments_belong_to_innermost_scope(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    initial = (
        "def f():\n    return 0\n\n    # original trailing f comment\n\n"
        "def g():\n    return 0\n\n"
        "def outer():\n    def inner():\n        return 0\n\n"
        "        # original trailing inner comment\n    return inner()\n"
    )
    base = create_repo(repo, {"one.py": initial})
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    (repo / "one.py").write_text(
        initial.replace("# original trailing f comment", "# corrected trailing f comment")
        .replace("# original trailing inner comment", "# corrected trailing inner comment")
        .replace("def g():\n    return 0", "def g():\n    return 1")
    )
    rev = commit(repo, "mixed trailing comments and semantic change")
    record(storage, "one.py::f", rev, "trailing-f")
    record(storage, "one.py::g", rev, "changed-g")
    record(storage, "one.py::outer.inner", rev, "trailing-inner")
    record(storage, "one.py::outer", rev, "wrong-outer")
    code, report = run_cli(repo, db, base + ".." + rev)
    assert code == 1  # Only the outer claim is actually false.
    actual = {r["event_id"]: r["verdict"] for r in report["items"] if r["event_id"]}
    assert actual == {
        "trailing-f": "unresolvable", "changed-g": "verified",
        "trailing-inner": "unresolvable", "wrong-outer": "false_claim",
    }


def test_no_false_attribution_for_dedented_comment(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    initial = "def f():\n    return 0\n# original module comment\n\ndef g():\n    return 0\n"
    base = create_repo(repo, {"one.py": initial})
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    (repo / "one.py").write_text(initial.replace("original module", "corrected module")
                                  .replace("def g():\n    return 0", "def g():\n    return 1"))
    rev = commit(repo, "module source and g")
    record(storage, "one.py::f", rev, "wrong-f")
    record(storage, "one.py::g", rev, "changed-g")
    code, report = run_cli(repo, db, base + ".." + rev)
    assert code == 3
    actual = {r["event_id"]: r["verdict"] for r in report["items"] if r["event_id"]}
    assert actual == {"wrong-f": "unresolvable", "changed-g": "verified"}
    assert any(r["reason"] == "python_module_text_drift" for r in report["items"])

def test_invalid_event_identity_and_lookalike_schema(tmp_path: Path) -> None:
    import sqlite3

    repo = tmp_path / "repo"
    create_repo(repo, {"one.py": "def f():\n    return 0\n"})
    (repo / "one.py").write_text("def f():\n    return 1\n")
    rev = commit(repo, "edit")
    for i, invalid in enumerate(("", None, "\x1b[31m")):
        db = tmp_path / f"malformed-{i}.db"
        storage = SelvedgeStorage(db)
        record(storage, "one.py::f", rev, "valid")
        conn = sqlite3.connect(db)
        try:
            conn.execute("UPDATE events SET id=?", (invalid,))
            conn.commit()
        finally:
            conn.close()
        before = db.read_bytes()
        code, report = run_cli(repo, db, rev)
        assert code == 2 and "error" in report
        assert db.read_bytes() == before
        assert not any(Path(str(db) + s).exists() for s in ("-wal", "-shm", "-journal"))
    db = tmp_path / "lookalike.db"
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            "CREATE TABLE events(id TEXT, entity_path TEXT, entity_type TEXT,"
            "change_type TEXT,git_commit TEXT,agent TEXT,project TEXT)"
        )
        conn.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?)",
                     ("event", "one.py::f", "function", "modify", rev, "", ""))
        conn.commit()
    finally:
        conn.close()
    assert run_cli(repo, db, rev)[0] == 2


def test_unsafe_git_path_never_raw_in_human_output(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    path = "one\x1b[31m.py"
    create_repo(repo, {path: "def f():\n    return 0\n"})
    (repo / path).write_text("def f():\n    return 1\n")
    rev = commit(repo, "edit")
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    record(storage, path + "::f", rev, "é" * 400)
    code, report = run_cli(repo, db, rev)
    assert code == 3
    assert all(item["verdict"] == "unresolvable" for item in report["items"])
    assert any(item["reason"] == "unsafe_git_path" for item in report["items"])
    env = dict(os.environ, SELVEDGE_DB=str(db), SELVEDGE_QUIET="1", CI="1", NO_COLOR="1")
    p = subprocess.run(
        [str(Path(sys.executable).parent / "selvedge"), "verify", rev],
        cwd=repo, env=env, capture_output=True, text=True, timeout=30,
    )
    assert p.returncode == 3
    assert "\x1b" not in p.stdout
    assert "\\u001b" in p.stdout
    assert "\\u00e9" in p.stdout
    assert "(+240 chars)" in p.stdout.replace("\n", "")

def test_multiline_decorator_physical_opener_comment(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    initial = (
        "def deco(fn):\n    return fn\n\n"
        "@( # original note\n    deco\n)\ndef f():\n    return 0\n\n"
        "def g():\n    return 0\n"
    )
    base = create_repo(repo, {"one.py": initial})
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    (repo / "one.py").write_text(initial.replace("original note", "corrected note")
                                  .replace("def g():\n    return 0", "def g():\n    return 1"))
    rev = commit(repo, "decorator source and g AST")
    record(storage, "one.py::f", rev, "decorator-comment")
    record(storage, "one.py::g", rev, "changed-g")
    code, report = run_cli(repo, db, base + ".." + rev)
    assert code == 3
    actual = {r["event_id"]: (r["verdict"], r["reason"])
              for r in report["items"] if r["event_id"]}
    assert actual == {
        "decorator-comment": ("unresolvable", "python_symbol_text_drift"),
        "changed-g": ("verified", ""),
    }


def test_symbol_relative_movement_is_uncertain(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    f = "def f():\n    return 0\n"
    g = "def g():\n    return 0\n"
    h = "def h():\n    return 0\n"
    base = create_repo(repo, {"one.py": "\n".join((f, g, h))})
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    (repo / "one.py").write_text("\n".join((g, f, h.replace("0", "1"))))
    rev = commit(repo, "move f and g, edit h")
    record(storage, "one.py::f", rev, "moved")
    record(storage, "one.py::h", rev, "changed")
    code, report = run_cli(repo, db, base + ".." + rev)
    assert code == 3
    actual = {r["event_id"]: r["verdict"] for r in report["items"] if r["event_id"]}
    assert actual == {"moved": "unresolvable", "changed": "verified"}


def _claim(storage: SelvedgeStorage, entity: str, rev: str, event_id: str,
           change: str = "modify", agent: str = "") -> None:
    storage.log_event(ChangeEvent(
        id=event_id, entity_path=entity, entity_type="function" if "::" in entity else "file",
        change_type=change, git_commit=rev, agent=agent,
    ))


def test_unsupported_git_objects_are_not_file_matches(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base = create_repo(repo, {"file.txt": "regular"})
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    (repo / "link.txt").symlink_to("file.txt")
    git(repo, "add", "link.txt")
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{base},module")
    git(repo, "commit", "-qm", "add symlink and gitlink")
    rev = git(repo, "rev-parse", "HEAD")
    _claim(storage, "link.txt", rev, "link", "add")
    _claim(storage, "module", rev, "gitlink", "add")
    code, report = run_cli(repo, db, rev)
    actual = {r["event_id"]: (r["verdict"], r["reason"])
              for r in report["items"] if r["event_id"]}
    assert code == 3 and actual == {
        "link": ("unresolvable", "unsupported_git_object"),
        "gitlink": ("unresolvable", "unsupported_git_object"),
    }


def test_file_and_function_edit_kind_disagreement(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    create_repo(repo, {"one.py": "def f():\n    return 0\n"})
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    (repo / "one.py").write_text("def f():\n    return 1\n")
    rev = commit(repo, "modify existing file and function")
    for eid, entity, kind in (
        ("file-add", "one.py", "add"), ("file-delete", "one.py", "delete"),
        ("f-create", "one.py::f", "create"), ("f-remove", "one.py::f", "remove"),
        ("good", "one.py::f", "modify"),
    ):
        _claim(storage, entity, rev, eid, kind)
    code, report = run_cli(repo, db, rev)
    actual = {r["event_id"]: (r["verdict"], r["reason"])
              for r in report["items"] if r["event_id"]}
    assert code != 0
    assert actual == {
        "file-add": ("unresolvable", "change_kind_mismatch"),
        "file-delete": ("unresolvable", "change_kind_mismatch"),
        "f-create": ("unresolvable", "change_kind_mismatch"),
        "f-remove": ("unresolvable", "change_kind_mismatch"),
        "good": ("verified", ""),
    }


def test_agent_label_does_not_hide_supported_claim(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    create_repo(repo, {"one.txt": "before", "other.txt": "unchanged"})
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    (repo / "one.txt").write_text("after")
    rev = commit(repo, "modify")
    _claim(storage, "one.txt", rev, "good")
    _claim(storage, "other.txt", rev, "labelled-edit", agent="git-import")
    code, report = run_cli(repo, db, rev)
    actual = {r["event_id"]: r["verdict"] for r in report["items"] if r["event_id"]}
    assert code == 1 and actual == {"good": "verified", "labelled-edit": "false_claim"}
    assert report["repository_coverage"]["supported_claims"] == 2


def test_explicit_commit_in_repository_with_unborn_head(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    create_repo(repo, {"one.txt": "before"})
    (repo / "one.txt").write_text("after")
    rev = commit(repo, "modify")
    git(repo, "symbolic-ref", "HEAD", "refs/heads/unborn")
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    _claim(storage, "one.txt", rev, "good")
    code, report = run_cli(repo, db, rev)
    assert code == 0 and report["commits"] == 1
    assert next(r for r in report["items"] if r["event_id"] == "good")["verdict"] == "verified"


def test_diff_match_does_not_authenticate_mutable_event_link(tmp_path: Path) -> None:
    import sqlite3

    repo = tmp_path / "repo"
    create_repo(repo, {"one.txt": "before"})
    (repo / "one.txt").write_text("after")
    rev = commit(repo, "modify")
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    _claim(storage, "one.txt", "", "mutable")
    conn = sqlite3.connect(db)
    try:
        conn.execute("UPDATE events SET git_commit=? WHERE id='mutable'", (rev,))
        conn.commit()
    finally:
        conn.close()
    code, report = run_cli(repo, db, rev)
    assert code == 0
    item = next(r for r in report["items"] if r["event_id"] == "mutable")
    assert item["verdict"] == "verified"
    assert item["binding"] == "unprovenanced"
    assert report["verified_meaning"] == "diff match only"


def test_regular_file_without_python_parse_still_has_diff_match(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    create_repo(repo, {"one.py": "def f():\n    return 0\n"})
    (repo / "one.py").write_text("def f(\n")
    rev = commit(repo, "temporarily invalid Python")
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    _claim(storage, "one.py", rev, "file")
    _claim(storage, "one.py::f", rev, "function")
    code, report = run_cli(repo, db, rev)
    actual = {r["event_id"]: (r["verdict"], r["reason"])
              for r in report["items"] if r["event_id"]}
    assert code == 3
    assert actual == {"file": ("verified", ""),
                      "function": ("unresolvable", "python_parse_or_blob_unavailable")}


def test_valid_edit_kinds_and_explicit_detached_commit_range(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base = create_repo(repo, {"one.py": "def f():\n    return 0\n"})
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    (repo / "one.py").write_text("def f():\n    return 0\n\ndef g():\n    return 1\n")
    function_add = commit(repo, "add function")
    _claim(storage, "one.py::g", function_add, "fa", "create")
    (repo / "one.py").write_text("def f():\n    return 0\n")
    function_remove = commit(repo, "remove function")
    _claim(storage, "one.py::g", function_remove, "fr", "delete")
    (repo / "new.txt").write_text("new")
    file_add = commit(repo, "add file")
    _claim(storage, "new.txt", file_add, "a", "add")
    (repo / "new.txt").unlink()
    file_remove = commit(repo, "remove file")
    _claim(storage, "new.txt", file_remove, "d", "remove")
    # Create an actual unreferenced commit object over the visible tip,
    # leaving HEAD and the current branch untouched. Explicit selection
    # is allowed, and outside-range local objects are coverage only.
    (repo / "one.py").write_text("def f():\n    return 7\n")
    git(repo, "add", "one.py")
    tree = git(repo, "write-tree")
    detached = git(repo, "commit-tree", tree, "-p", file_remove, "-m", "unreferenced")
    _claim(storage, "one.py::f", detached, "detached")
    assert git(repo, "rev-parse", "HEAD") == file_remove
    code, selected = run_cli(repo, db, file_remove + ".." + detached)
    assert code == 0 and selected["commits"] == 1
    assert selected["resolved_endpoints"] == [file_remove, detached]
    assert {r["event_id"] for r in selected["items"] if r["event_id"]} == {"detached"}
    assert selected["repository_coverage"]["outside_selected_range"] == 4
    _, report = run_cli(repo, db, base + ".." + detached)
    assert {r["event_id"]: r["verdict"] for r in report["items"] if r["event_id"]} == {
        "fa": "verified", "fr": "verified", "a": "verified", "d": "verified", "detached": "verified",
    }


def test_unsafe_git_file_path_and_imported_revert_not_silently_hidden(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    path = "unsafe\x1b.txt"
    create_repo(repo, {path: "old", "one.txt": "before"})
    (repo / path).write_text("new")
    (repo / "one.txt").write_text("after")
    rev = commit(repo, "edit")
    db = tmp_path / "fixture.db"
    storage = SelvedgeStorage(db)
    _claim(storage, path, rev, "unsafe")
    _claim(storage, "one.txt", rev, "git-derived", "revert", agent="git-import")
    _, report = run_cli(repo, db, rev)
    assert not any(r["verdict"] == "verified" for r in report["items"])
    assert any(r["reason"] == "unsafe_git_path" for r in report["items"])
    assert next(r for r in report["items"] if r["event_id"] == "git-derived")["reason"] == "unsupported_claim"
    assert report["repository_coverage"]["self_reported_git_import_rows"] == 1
