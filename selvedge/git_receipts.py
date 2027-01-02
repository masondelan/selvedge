"""Read-only Git receipt report. A structural comparison is not proof of authorship."""

from __future__ import annotations

import ast
import os
import re
import sqlite3
import subprocess
import tokenize
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from copy import deepcopy
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

from ._readonly_schema import validate_read_only_schema
from .config import resolve_db_path
from .models import VALID_CHANGE_TYPES, VALID_ENTITY_TYPES

_NONCLAIMS = {"reject", "supersede"}
_EDIT_KIND = {"add": "A", "create": "A", "modify": "M", "remove": "D", "delete": "D"}
_EDITS = set(_EDIT_KIND)
_HEX = re.compile(r"^[0-9a-fA-F]+$")
_DIRECTIVE = re.compile(r"\b(?:noqa|type:\s*ignore|pylint|ruff|fmt|pyright|mypy)\b")


class EvidenceError(RuntimeError):
    """A required evidence source is unavailable or invalid."""


def _git(repo: Path, *args: str) -> bytes:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1")
    try:
        p = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            env=env,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EvidenceError("Git evidence unavailable") from exc
    if p.returncode:
        raise EvidenceError("Git could not resolve the requested evidence")
    return p.stdout


def _commit(repo: Path, revision: str) -> str:
    if not revision or revision.startswith("-") or "\x00" in revision:
        raise EvidenceError("Invalid revision")
    return _git(repo, "rev-parse", "--verify", "--end-of-options",
                revision + "^{commit}").decode().strip()


def _revisions(repo: Path, expression: str) -> tuple[list[str], tuple[str, ...]]:
    if "..." in expression or expression.count("..") > 1:
        raise EvidenceError("Use a commit or a two-endpoint A..B range")
    if ".." not in expression:
        oid = _commit(repo, expression)
        return [oid], (oid,)
    first, last = expression.split("..")
    left, right = _commit(repo, first), _commit(repo, last)
    return (_git(repo, "rev-list", "--reverse", "--topo-order",
                 f"{left}..{right}").decode().splitlines(), (left, right))


def _unsafe_text(value: str) -> bool:
    return any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in value)


def _rows(repo: Path, project: str | None) -> list[dict[str, str]]:
    resolved = resolve_db_path(read_only=True)
    expected = repo / ".selvedge" / "selvedge.db"
    local = resolved.path == expected.resolve()
    if not local and project is None and resolved.source != "env":
        raise EvidenceError("No repo-local database; use an explicitly scoped database")
    if not resolved.path.is_file():
        raise EvidenceError("Database does not exist")
    sidecars = [Path(str(resolved.path) + suffix) for suffix in ("-wal", "-shm", "-journal")]
    # A static snapshot avoids SQLite creating or mutating WAL/SHM lock state.
    # Never choose immutable=1 when live sidecars are present.
    if any(p.exists() for p in sidecars):
        raise EvidenceError("Use a frozen database snapshot without WAL/journal sidecars")
    try:
        before = resolved.path.stat()
        with closing(sqlite3.connect(
            resolved.path.as_uri() + "?mode=ro&immutable=1", uri=True
        )) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            validate_read_only_schema(conn)
            projects = [r[0] for r in conn.execute("SELECT DISTINCT project FROM events")]
            if any(type(p) is not str for p in projects):
                raise EvidenceError("Invalid project field in event database")
            if project is None:
                if any(p != "" for p in projects) and not local:
                    raise EvidenceError("Use --project to scope the explicitly selected database")
                if len(projects) > 1:
                    raise EvidenceError("Use --project to select one project")
                project = projects[0] if projects else ""
            if projects and project not in projects:
                raise EvidenceError("Requested project is absent from the database")
            rows = conn.execute(
                "SELECT id,entity_path,entity_type,change_type,git_commit,agent "
                "FROM events WHERE project = ? ORDER BY id", (project,),
            ).fetchall()
            seen: set[str] = set()
            result: list[dict[str, str]] = []
            for row in rows:
                fields = dict(row)
                if any(type(value) is not str for value in fields.values()):
                    raise EvidenceError("Invalid event field type")
                event_id = fields["id"]
                if not event_id.strip() or _unsafe_text(event_id) or event_id in seen:
                    raise EvidenceError("Invalid or duplicate event identity")
                if (not fields["entity_path"].strip()
                        or fields["change_type"] not in VALID_CHANGE_TYPES
                        or fields["entity_type"] not in VALID_ENTITY_TYPES):
                    raise EvidenceError("Invalid event entity or change type")
                seen.add(event_id)
                result.append(fields)
        after = resolved.path.stat()
        if (before.st_mtime_ns, before.st_size, before.st_ino) != (
            after.st_mtime_ns, after.st_size, after.st_ino
        ) or any(p.exists() for p in sidecars):
            raise EvidenceError("Database snapshot changed while reading")
        return result
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise EvidenceError("Could not read existing event database") from exc


class _StripNested(ast.NodeTransformer):
    """Remove independently named function definitions from a structural comparison."""

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        return None

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        return None


class _Functions(ast.NodeVisitor):
    def __init__(self) -> None:
        self.stack: list[str] = []
        self.symbols: dict[str, list[str]] = defaultdict(list)
        self.spans: dict[str, list[tuple[int, int, int, int]]] = defaultdict(list)

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        name = ".".join([*self.stack, node.name])
        copied = deepcopy(node)
        stripped = _StripNested().generic_visit(copied)
        self.symbols[name].append(ast.dump(stripped, include_attributes=False))
        first = min([node.lineno, *[d.lineno for d in node.decorator_list]])
        self.spans[name].append((first, node.end_lineno or node.lineno, node.lineno,
                                 len(node.decorator_list)))
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._function(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()


@dataclass
class _Structure:
    symbols: dict[str, list[str]]
    residual: str
    directives: list[tuple[int, str]]
    source_symbols: dict[str, list[str]]
    source_residual: str


def _structure(data: bytes) -> _Structure:
    tree = ast.parse(data)
    visitor = _Functions()
    visitor.visit(tree)
    residual = _StripNested().visit(tree)
    tokens = list(tokenize.tokenize(BytesIO(data).readline))
    directives = [
        (token.start[0], token.string)
        for token in tokens
        if token.type == tokenize.COMMENT and _DIRECTIVE.search(token.string)
    ]
    # A decorator expression's AST lineno can start AFTER its physical @
    # (e.g. a comment on the opener of a parenthesized expression).
    # Recognize only @ at the start of a logical statement, not matrix
    # operators or an @ inside a continued expression.
    openers: list[tuple[int, int]] = []
    at_start = True
    for token in tokens:
        if token.type == tokenize.NEWLINE:
            at_start = True
            continue
        if token.type in {tokenize.ENCODING, tokenize.INDENT, tokenize.DEDENT,
                          tokenize.NL, tokenize.COMMENT}:
            continue
        if at_start and token.type == tokenize.OP and token.string == "@":
            openers.append(token.start)
        at_start = False
    encoding, _ = tokenize.detect_encoding(BytesIO(data).readline)
    text = data.decode(encoding)
    if re.search(r"\r(?!\n)", text):
        raise ValueError("unsupported source line ending")
    lines = text.split("\n")
    if any(re.match(r"^[ \t\f]*\f", line) for line in lines):
        raise ValueError("ambiguous form-feed indentation")

    def indentation(line: str) -> int:
        prefix = line[:len(line) - len(line.lstrip(" \t"))]
        if line[len(prefix):].startswith("\f"):
            raise ValueError("ambiguous form-feed indentation")
        return len(prefix.expandtabs(8))

    def extended_span(first: int, last: int, header: int,
                      decorator_count: int) -> tuple[int, int]:
        # ast.end_lineno ends at the last syntactic statement. Trailing
        # comment-only lines in its indented suite are still source drift
        # for this function. A nested scope must own its trailing comments
        # before the enclosing scope's mask is built. Never include a
        # dedented comment, a real intervening statement, or arbitrary
        # trailing whitespace beyond the final owned comment.
        if first < 1 or last > len(lines) or not first <= header <= last:
            raise ValueError("unresolvable source span")
        header_line = lines[header - 1]
        if decorator_count:
            col = len(header_line) - len(header_line.lstrip(" \t"))
            candidates = [line for line, start_col in openers if line < header and start_col == col]
            chosen = candidates[-decorator_count:]
            if len(chosen) != decorator_count or chosen[0] > first:
                raise ValueError("unresolvable physical decorator span")
            first = chosen[0]
        threshold = indentation(header_line)
        end = last
        for n in range(last + 1, len(lines) + 1):
            line = lines[n - 1]
            if not line.strip():
                continue
            if not line.lstrip(" \t").startswith("#") or indentation(line) <= threshold:
                break
            end = n
        return first, end

    extended = {
        name: [extended_span(*span) for span in group]
        for name, group in visitor.spans.items()
    }
    spans = [span for group in extended.values() for span in group]

    def remaining(start: int, end: int, excluded: list[tuple[int, int]]) -> str:
        if start < 1 or end > len(lines):
            raise ValueError("unresolvable source span")
        removed = {line for first, last in excluded for line in range(first, last + 1)}
        return "\n".join(lines[i - 1] for i in range(start, end + 1) if i not in removed)

    sources: dict[str, list[str]] = defaultdict(list)
    for name, group in extended.items():
        for first, last in group:
            nested = [(a, b) for a, b in spans if first < a and b <= last]
            sources[name].append(remaining(first, last, nested))
    return _Structure(
        visitor.symbols, ast.dump(residual, include_attributes=False), directives,
        dict(sources), remaining(1, len(lines), spans),
    )


@dataclass
class _Change:
    path: str
    old: str
    new: str
    status: str
    old_mode: str
    new_mode: str
    symbols: set[str] = field(default_factory=set)
    changed: set[str] = field(default_factory=set)
    added: set[str] = field(default_factory=set)
    removed: set[str] = field(default_factory=set)
    ambiguous: set[str] = field(default_factory=set)
    source_only: set[str] = field(default_factory=set)
    residual: bool = False
    residual_text_drift: bool = False
    residual_source_changed: bool = False
    error: str = ""


def _changes(repo: Path, commit: str, parent: str) -> dict[str, _Change]:
    args = ["diff-tree", "--raw", "-r", "-z", "--no-abbrev", "--no-renames", "--no-commit-id"]
    if parent:
        args.extend([parent, commit])
    else:
        args.extend(["--root", commit])
    chunks = _git(repo, *args).split(b"\0")
    if chunks[-1] != b"" or (len(chunks) - 1) % 2:
        raise EvidenceError("Invalid Git diff record")
    changes = {}
    for i in range(0, len(chunks) - 1, 2):
        fields = chunks[i].decode().split()
        if len(fields) != 5 or not fields[0].startswith(":"):
            raise EvidenceError("Invalid Git diff fields")
        old_mode, new_mode, old, new, status = fields
        path = os.fsdecode(chunks[i + 1])
        changes[path] = _Change(path, old, new, status, old_mode[1:], new_mode)
    return changes


def _prepare(repo: Path, change: _Change, rename_possible: bool) -> None:
    if _unsafe_text(change.path):
        change.error = "unsafe_git_path"
        return
    # A file path alone cannot turn a symlink/gitlink into a regular-file
    # receipt. Check modes for every path, before the non-Python fast path.
    if any(m not in {"000000", "100644", "100755"}
           for m in (change.old_mode, change.new_mode)):
        change.error = "unsupported_git_object"
        return
    if rename_possible and change.status in {"A", "D"}:
        change.error = "possible_rename"
        return
    if not change.path.endswith(".py"):
        change.residual = True
        return
    try:
        old = b"" if change.old_mode == "000000" else _git(repo, "cat-file", "blob", change.old)
        new = b"" if change.new_mode == "000000" else _git(repo, "cat-file", "blob", change.new)
        before = _structure(old)
        after = _structure(new)
    except (EvidenceError, SyntaxError, ValueError, UnicodeError, tokenize.TokenError,
            RecursionError, LookupError):
        change.error = "python_parse_or_blob_unavailable"
        return
    change.symbols = set(before.symbols) | set(after.symbols)
    change.ambiguous = {
        name for name in change.symbols
        if len(before.symbols.get(name, [])) > 1 or len(after.symbols.get(name, [])) > 1
    }
    change.changed = {
        name for name in change.symbols - change.ambiguous
        if before.symbols.get(name, []) != after.symbols.get(name, [])
    }
    change.added = set(after.symbols) - set(before.symbols) - change.ambiguous
    change.removed = set(before.symbols) - set(after.symbols) - change.ambiguous
    change.source_only = {
        name for name in change.symbols - change.ambiguous - change.changed
        if before.source_symbols.get(name, []) != after.source_symbols.get(name, [])
    }
    # A relative movement of common symbols is source evidence even when
    # their contents are AST-equivalent. New/deleted functions alone do
    # not shift this common-order comparison.
    common = (set(before.symbols) & set(after.symbols)) - change.ambiguous
    before_order = {name: i for i, name in enumerate(n for n in before.symbols if n in common)}
    after_order = {name: i for i, name in enumerate(n for n in after.symbols if n in common)}
    change.source_only.update(name for name in common - change.changed
                              if before_order[name] != after_order[name])
    change.residual = (before.residual != after.residual
                       or change.old_mode != change.new_mode)
    change.residual_source_changed = before.source_residual != after.source_residual
    change.residual_text_drift = not change.residual and change.residual_source_changed
    if before.directives != after.directives:
        change.error = "python_directive_change"
    elif change.old != change.new and not (
        change.changed or change.ambiguous or change.residual
        or change.source_only or change.residual_text_drift
    ):
        change.error = "python_ast_equivalent_change"



def _path(entity_path: str, entity_type: str) -> tuple[str, str] | None:
    path, sep, symbol = entity_path.partition("::")
    if (not path or path.startswith("/") or "\\" in path or _unsafe_text(entity_path)
            or any(s in {"", ".", ".."} for s in path.split("/"))):
        return None
    if entity_type == "file" and not sep:
        return path, ""
    if entity_type in {"function", "other"} and sep and path.endswith(".py") and symbol:
        if all(part.isidentifier() for part in symbol.split(".")):
            return path, symbol
    return None


def _unchanged(repo: Path, commit: str, path: str, symbol: str) -> str:
    data = _git(repo, "ls-tree", "-z", commit, "--", ":(literal)" + path)
    if not data:
        return "missing_entity"
    if b"\t" not in data or data.count(b"\0") != 1:
        return "unsupported_git_object"
    metadata = data.split(b"\t", 1)[0].split()
    if len(metadata) != 3 or metadata[0] not in {b"100644", b"100755"}:
        return "unsupported_git_object"
    if not symbol:
        return ""
    try:
        found = _structure(_git(repo, "cat-file", "blob", metadata[2].decode())).symbols
    except (EvidenceError, SyntaxError, ValueError, UnicodeError, tokenize.TokenError,
            RecursionError, LookupError):
        return "python_parse_or_blob_unavailable"
    count = len(found.get(symbol, []))
    return "" if count == 1 else "missing_or_ambiguous_symbol"


def _item(kind: str, commit: str, entity: str, event: str = "", reason: str = "") -> dict[str, str]:
    return dict(verdict=kind, commit=commit, entity=entity, event_id=event, reason=reason,
                binding="unprovenanced" if event else "not_applicable")


def _report_commit(repo: Path, commit: str, events: list[dict[str, str]]) -> list[dict[str, str]]:
    # Parse raw commit headers, not rev-list's parents (shallow grafts can hide a parent).
    raw = _git(repo, "cat-file", "commit", commit)
    parents = [line[7:].decode() for line in raw.split(b"\n\n", 1)[0].splitlines()
               if line.startswith(b"parent ")]
    if len(parents) > 1:
        return [_item("unresolvable", commit, e["entity_path"], e["id"], "merge_parent_ambiguous")
                for e in events] + [_item("unresolvable", commit, "", reason="merge_parent_ambiguous")]
    try:
        if parents:
            _git(repo, "cat-file", "-t", parents[0])
        changes = _changes(repo, commit, parents[0] if parents else "")
    except EvidenceError:
        return [_item("unresolvable", commit, e["entity_path"], e["id"], "parent_or_diff_missing")
                for e in events] + [_item("unresolvable", commit, "", reason="parent_or_diff_missing")]
    rename_possible = any(c.status == "A" for c in changes.values()) and any(
        c.status == "D" for c in changes.values()
    )
    for changed_path in changes.values():
        _prepare(repo, changed_path, rename_possible)
    result = []
    covered_files: set[str] = set()
    covered_symbols: set[tuple[str, str]] = set()
    for event in events:
        entity, eid = event["entity_path"], event["id"]
        parsed = _path(entity, event["entity_type"])
        if not parsed or event["change_type"] not in _EDITS:
            result.append(_item("unresolvable", commit, entity, eid, "unsupported_claim"))
            continue
        path, symbol = parsed
        change = changes.get(path)
        if change is None:
            error = _unchanged(repo, commit, path, symbol)
            result.append(_item("unresolvable" if error else "false_claim",
                                commit, entity, eid, error or "unchanged_entity"))
            continue
        if change.error in {"unsafe_git_path", "possible_rename", "unsupported_git_object"}:
            result.append(_item("unresolvable", commit, entity, eid, change.error))
        elif not symbol:
            # A regular-file path comparison does not require valid Python
            # syntax. But contradictory add/delete/modify claims cannot
            # account for a different Git edit kind. The entity was touched,
            # so this is incomplete claim evidence, not "unchanged_entity".
            if _EDIT_KIND[event["change_type"]] != change.status:
                result.append(_item("unresolvable", commit, entity, eid, "change_kind_mismatch"))
            else:
                covered_files.add(path)
                result.append(_item("verified", commit, entity, eid))
        elif change.error or symbol in change.ambiguous or symbol not in change.symbols:
            result.append(_item("unresolvable", commit, entity, eid,
                                change.error or "missing_or_ambiguous_symbol"))
        elif symbol in change.source_only:
            result.append(_item("unresolvable", commit, entity, eid, "python_symbol_text_drift"))
        elif symbol in change.changed:
            symbol_kind = ("A" if symbol in change.added else
                           "D" if symbol in change.removed else "M")
            if _EDIT_KIND[event["change_type"]] != symbol_kind:
                result.append(_item("unresolvable", commit, entity, eid, "change_kind_mismatch"))
            else:
                covered_symbols.add((path, symbol))
                result.append(_item("verified", commit, entity, eid))
        elif change.residual_source_changed:
            # Not every textual change outside our spans has an
            # unambiguous owner. Avoid a false accusation where raw
            # residual source drift remains, even alongside AST changes.
            result.append(_item("unresolvable", commit, entity, eid,
                                "python_source_ownership_uncertain"))
        else:
            result.append(_item("false_claim", commit, entity, eid, "unchanged_entity"))
    for path, change in changes.items():
        if path in covered_files:
            continue
        if change.error:
            result.append(_item("unresolvable", commit, path, reason=change.error))
            continue
        for symbol in sorted(change.ambiguous):
            result.append(_item("unresolvable", commit, f"{path}::{symbol}",
                                reason="ambiguous_symbol"))
        for symbol in sorted(change.changed):
            if (path, symbol) not in covered_symbols:
                result.append(_item("unexplained", commit, f"{path}::{symbol}"))
        for symbol in sorted(change.source_only):
            result.append(_item("unresolvable", commit, f"{path}::{symbol}",
                                reason="python_symbol_text_drift"))
        if change.residual:
            result.append(_item("unexplained", commit, path, reason="file_or_module_change"))
        elif change.residual_text_drift:
            result.append(_item("unresolvable", commit, path, reason="python_module_text_drift"))
    return result


def receipt_report(cwd: Path, revision: str, project: str | None = None) -> dict:
    """Report selected Git comparisons and explicitly unassigned event evidence."""
    repo = Path(os.fsdecode(_git(cwd, "rev-parse", "--show-toplevel").rstrip(b"\n")))
    commits, endpoints = _revisions(repo, revision)
    selected = set(commits)
    rows = _rows(repo, project)
    # A unique local prefix does not bind historical evidence to this
    # repository. Require full object IDs. Even full IDs attest contents,
    # not the originating repository or the author of a logged claim.
    format_name = _git(repo, "rev-parse", "--show-object-format").decode().strip()
    oid_width = {"sha1": 40, "sha256": 64}.get(format_name)
    if oid_width is None:
        raise EvidenceError("Unsupported Git object format")
    # The comparison set is the caller's explicit commit/range, even if
    # unreferenced or HEAD is unborn. Other locally visible refs and both
    # explicit endpoints are only a coverage bookkeeping universe, not
    # evidence of event-to-commit origin or current-branch ancestry.
    locally_visible = set(_git(repo, "rev-list", "--all", *endpoints).decode().splitlines()) | selected
    buckets: dict[str, list[dict[str, str]]] = defaultdict(list)
    items: list[dict[str, str]] = []
    excluded: Counter[str] = Counter()
    coverage: Counter[str] = Counter()
    scoped_ids: set[str] = set()
    for row in rows:
        # "git-import" is a mutable attribution label, not provenance.
        # Never let that unchecked label hide a supported edit claim.
        if row["agent"] == "git-import":
            coverage["self_reported_git_import_rows"] += 1
        if row["change_type"] in _NONCLAIMS:
            excluded["nonclaims"] += 1
            continue
        supported = (row["change_type"] in _EDITS and (row["entity_type"] == "file"
                     or (row["entity_type"] in {"function", "other"}
                         and ".py::" in row["entity_path"])))
        if supported:
            coverage["supported_claims"] += 1
            scoped_ids.add(row["id"])
        sha = row["git_commit"].lower()
        reason = ""
        if not sha:
            reason = "missing_commit"
        elif _HEX.fullmatch(sha) and len(sha) < oid_width:
            reason = "abbreviated_commit_unbound"
        elif len(sha) != oid_width or not _HEX.fullmatch(sha) or sha not in locally_visible:
            reason = "unmatched_or_ambiguous_commit"
        if reason:
            if supported:
                coverage[reason] += 1
            items.append(_item("unresolvable", "", row["entity_path"], row["id"], reason))
            continue
        if supported:
            coverage["locally_resolved_full_oid_claims"] += 1
            if sha not in selected:
                coverage["outside_selected_range"] += 1
        buckets[sha].append(row)
    if not commits:
        items.append(_item("unresolvable", "", "", reason="empty_range"))
    for commit in commits:
        items.extend(_report_commit(repo, commit, buckets.get(commit, [])))
    counts = Counter(item["verdict"] for item in items)
    coverage["unresolvable_in_report"] = len({
        item["event_id"] for item in items
        if item["verdict"] == "unresolvable" and item["event_id"] in scoped_ids
    })
    coverage["scoped_denominator_in_report"] = (
        coverage["supported_claims"] - coverage["outside_selected_range"]
    )
    code = 1 if counts["false_claim"] or counts["unexplained"] else (
        3 if counts["unresolvable"] else 0
    )
    return dict(mode="git-receipt-report-v1", revision=revision, commits=len(commits),
                resolved_endpoints=list(endpoints),
                scope="explicit selected commits; other locally visible refs/endpoints for coverage only",
                binding="events.git_commit is an unprovenanced claim; no authenticated event linkage or authorship",
                verified_meaning="diff match only",
                items=items, counts=dict(counts), repository_coverage=dict(coverage),
                excluded=dict(excluded), exit_code=code)
