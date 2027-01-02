"""Experimental closed-snapshot Decision Explorer projection (not a CLI/UI).

A caller explicitly selects a detached, quiesced rollback-journal SQLite
snapshot and a literal project label. This module never asks SQLite to open
the source path: bounded bytes are copied into an in-memory SQLite connection.
No database files, sidecars, telemetry, network, or migration are created.
The producer's closed-snapshot contract is required; stat checks are not a
proof of quiescence or freshness. The OS may update access metadata on reads. POSIX no-follow directory walking and
sqlite3.deserialize are required; unsupported hosts fail closed.
Only use trusted, user-produced snapshots; in-process SQLite is not a
sandbox for hostile or externally supplied database files.
"""

from __future__ import annotations

import codecs
import json
import os
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from ._readonly_schema import REQUIRED_COLUMNS
from .migrations import MIGRATIONS
from .models import VALID_CHANGE_TYPES
from .storage import canonicalize_entity_path
from .timeutil import normalize_timestamp

MAX_SOURCE_BYTES = 32 * 1024 * 1024
MAX_OUTPUT_BYTES = 4 * 1024 * 1024
MAX_ROWS = 1000
MAX_SCOPE_ENTITIES = 32
MAX_TEXT_BYTES = 4096
MAX_ID_BYTES = 256
MAX_ENTITY_BYTES = 1024
MAX_PROJECT_BYTES = 512
MAX_SQL_STEPS = 4_000_000
_READ_CHUNK = 1024 * 1024

_IDENTITY_LIMITS = {"id": MAX_ID_BYTES, "entity_path": MAX_ENTITY_BYTES,
                    "timestamp": 128, "change_type": 64}
_TEXT_FIELDS = ("reasoning", "agent", "constraint", "stale_when", "expires_when", "revisit_after")
_VERDICTS = frozenset({"reject", "revert", "remove", "delete", "index_remove"})


class ExplorerError(ValueError):
    """Safe, path/content-free error; code can drive a future onboarding state."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _path_supported() -> bool:
    return (
        os.name == "posix"
        and all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK"))
        and os.open in os.supports_dir_fd
        and os.stat in os.supports_dir_fd
        and os.stat in os.supports_follow_symlinks
    )


def _absolute(path: Path) -> Path:
    path = Path(path)
    if ".." in path.parts or path.anchor not in ("", "/"):
        raise ExplorerError("unsafe_path", "Select a local path without parent traversal.")
    return path.absolute()


@contextmanager
def _directory(path: Path) -> Iterator[int]:
    """Walk every parent by descriptor, not resolve()/symlink following."""
    if not _path_supported():
        raise ExplorerError("unsupported_host", "Safe no-follow directory walking is unavailable.")
    path = _absolute(path)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for component in path.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _stat_at(fd: int, name: str) -> os.stat_result:
    return os.stat(name, dir_fd=fd, follow_symlinks=False)


def _identity(info: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
            info.st_nlink)


def inspect_repository(repo: Path) -> dict:
    """Inspect only the explicitly selected project directory, never open a DB.

    A Git marker is not required. No environment, HOME or ancestor fallback.
    A present store is not proof that it contains this project's decisions.
    """
    try:
        with _directory(repo) as root:
            try:
                folder = _stat_at(root, ".selvedge")
            except FileNotFoundError:
                return {"state": "uninitialized", "source_opened": False}
            if not stat.S_ISDIR(folder.st_mode):
                raise ExplorerError("unsafe_path", "The selected project folder is not a safe directory.")
            child = os.open(".selvedge", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
            try:
                opened = os.fstat(child)
                if (opened.st_dev, opened.st_ino) != (folder.st_dev, folder.st_ino):
                    raise ExplorerError("source_changed", "The selected project folder changed.")
                try:
                    info = _stat_at(child, "selvedge.db")
                except FileNotFoundError:
                    return {"state": "missing", "source_opened": False}
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ExplorerError("unsafe_path", "The selected project store is not a safe file.")
                return {"state": "snapshot_required", "source_opened": False}
            finally:
                os.close(child)
    except FileNotFoundError:
        return {"state": "absent", "source_opened": False}
    except NotADirectoryError:
        return {"state": "wrong_root", "source_opened": False}
    except OSError:
        raise ExplorerError("unsafe_path", "Cannot safely inspect the selected directory.") from None


def _reject_sidecars(parent: int, name: str) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            _stat_at(parent, name + suffix)
        except FileNotFoundError:
            continue
        raise ExplorerError("snapshot_not_closed", "Snapshot sidecars are present; use a closed detached copy.")


def _read_snapshot(path: Path) -> bytes:
    path = _absolute(path)
    if path.name == "selvedge.db" and path.parent.name == ".selvedge":
        raise ExplorerError("live_source", "Select a detached snapshot, not the project database.")
    try:
        with _directory(path.parent) as parent:
            parent_info = os.fstat(parent)
            _reject_sidecars(parent, path.name)
            before = _stat_at(parent, path.name)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise ExplorerError("unsafe_path", "Snapshot must be a regular non-hardlinked file.")
            if not 100 <= before.st_size <= MAX_SOURCE_BYTES:
                raise ExplorerError("source_size", "Snapshot is empty, too short, or exceeds the size limit.")
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(path.name, flags, dir_fd=parent)
            try:
                if _identity(os.fstat(fd)) != _identity(before):
                    raise ExplorerError("source_changed", "Snapshot changed before reading.")
                data = bytearray()
                while len(data) <= MAX_SOURCE_BYTES:
                    part = os.read(fd, min(_READ_CHUNK, MAX_SOURCE_BYTES + 1 - len(data)))
                    if not part:
                        break
                    data.extend(part)
                after = os.fstat(fd)
                if (len(data) != before.st_size or len(data) > MAX_SOURCE_BYTES
                        or _identity(after) != _identity(before)):
                    raise ExplorerError("source_changed", "Snapshot changed while reading.")
                _reject_sidecars(parent, path.name)
                # Rewalk the selected path as well as checking the actual
                # descriptor so replacement/rename of an ancestor is visible.
                with _directory(path.parent) as check:
                    check_info = os.fstat(check)
                    if ((check_info.st_dev, check_info.st_ino)
                            != (parent_info.st_dev, parent_info.st_ino)
                            or _identity(_stat_at(check, path.name)) != _identity(before)):
                        raise ExplorerError("source_changed", "Snapshot path changed while reading.")
                    _reject_sidecars(check, path.name)
            finally:
                os.close(fd)
    except FileNotFoundError:
        raise ExplorerError("snapshot_missing", "The explicit snapshot is missing.") from None
    except OSError:
        raise ExplorerError("unsafe_path", "Cannot safely read the explicit snapshot.") from None
    # A WAL-format database can be missing committed data even with no visible
    # sidecar. Only detached rollback-format copies are accepted, never an
    # immutable shortcut on a live file.
    if data[:16] != b"SQLite format 3\x00" or data[18:20] != b"\x01\x01":
        raise ExplorerError("snapshot_format", "Snapshot must be a standalone rollback-format SQLite file.")
    page_size = int.from_bytes(data[16:18], "big") or 0
    if page_size == 1:
        page_size = 65536
    if (page_size < 512 or page_size > 65536 or page_size & (page_size - 1)
            or len(data) % page_size):
        raise ExplorerError("snapshot_format", "Snapshot page layout is invalid.")
    return bytes(data)


def _schema(conn: sqlite3.Connection) -> None:
    for kind, name, table, sql in conn.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master"
    ):
        if kind == "table":
            if (name not in REQUIRED_COLUMNS and name != "sqlite_sequence"
                    or not isinstance(sql, str)
                    or not sql.lstrip().upper().startswith("CREATE TABLE ")):
                raise ExplorerError("schema", "Unsupported snapshot schema objects.")
        elif kind != "index" or table not in REQUIRED_COLUMNS:
            raise ExplorerError("schema", "Unsupported snapshot schema objects.")
    for table, expected in REQUIRED_COLUMNS.items():
        kind = conn.execute(
            "SELECT type, sql FROM sqlite_master WHERE name=?", (table,)
        ).fetchone()
        if kind is None or kind[0] != "table" or not isinstance(kind[1], str):
            raise ExplorerError("schema", "Unsupported snapshot schema.")
        if not kind[1].lstrip().upper().startswith("CREATE TABLE "):
            raise ExplorerError("schema", "Unsupported snapshot schema.")
        present = conn.execute(f'PRAGMA table_xinfo("{table}")').fetchall()
        if (any(row[6] != 0 for row in present)
                or {tuple(row)[1:6] for row in present} != {column[1:] for column in expected}):
            raise ExplorerError("schema", "Unsupported snapshot schema columns.")
    ledger = [
        (row[0], row[1]) for row in conn.execute("SELECT version,name FROM schema_migrations NOT INDEXED")
    ]
    expected_ledger = {(m.version, m.name) for m in MIGRATIONS}
    if len(ledger) != len(expected_ledger) or set(ledger) != expected_ledger:
        raise ExplorerError("schema", "Unsupported snapshot migration ledger.")


def _authorize(action: int, arg1: str | None, arg2: str | None,
               database: str | None, source: str | None) -> int:
    if source is not None:
        return sqlite3.SQLITE_DENY  # no views/triggers
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and database == "main" and arg1 in (
        "events", "schema_migrations", "sqlite_master", "sqlite_schema",
    ):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and arg2 in (
        "count", "sum", "coalesce", "length", "substr", "typeof",
    ):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and arg1 == "table_xinfo" and arg2 in REQUIRED_COLUMNS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _budget(conn: sqlite3.Connection) -> Callable[[], bool]:
    calls = 0
    exhausted = False

    def stop() -> int:
        nonlocal calls, exhausted
        calls += 1000
        if calls > MAX_SQL_STEPS:
            exhausted = True
        return int(exhausted)

    conn.set_progress_handler(stop, 1000)
    return lambda: exhausted


def _json_size(value: object) -> int:
    # Canonical projection size only. Future HTML rendering needs its own
    # safe embedding/escaping, CSP and rendering tests.
    return len(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")))


def _validate_scope(project: str, entities: tuple[str, ...], limit: int) -> list[str]:
    if not isinstance(project, str) or "\x00" in project:
        raise ExplorerError("project", "Select an explicit literal project label.")
    if len(project.encode("utf-8", errors="surrogatepass")) > MAX_PROJECT_BYTES:
        raise ExplorerError("project", "Project label exceeds the limit.")
    if not isinstance(entities, (tuple, list)) or len(entities) > MAX_SCOPE_ENTITIES:
        raise ExplorerError("scope", "Too many entity selections.")
    paths = []
    for raw in entities:
        if not isinstance(raw, str) or "\x00" in raw:
            raise ExplorerError("scope", "Entity selections must be nonempty text.")
        path = canonicalize_entity_path(raw)
        if not path or len(path.encode("utf-8", errors="surrogatepass")) > MAX_ENTITY_BYTES:
            raise ExplorerError("scope", "Entity selection is empty or too long.")
        paths.append(path)
    try:
        project.encode("utf-8")
        for path in paths:
            path.encode("utf-8")
    except UnicodeError:
        raise ExplorerError("scope", "Project and entity labels must be valid UTF-8.") from None
    if type(limit) is not int or not 1 <= limit <= MAX_ROWS:
        raise ExplorerError("limit", "Row limit must be between 1 and 1000.")
    return sorted(set(paths))


def _scope_sql(project: str, paths: list[str], utf8_range: bool = False) -> tuple[str, list[str]]:
    where = "project = ? COLLATE BINARY"
    params = [project]
    if paths and not utf8_range:
        # BINARY uses the database's text encoding. UTF-16LE code units
        # such as U+012E can compare between "." and "/" in byte order.
        # Keep the original literal predicate for non-UTF-8 snapshots.
        where += " AND (" + " OR ".join(
            "(entity_path = ? COLLATE BINARY OR substr(entity_path,1,length(?)+1)=?||'.' COLLATE BINARY)"
            for _ in paths
        ) + ")"
        for path in paths:
            params.extend((path, path, path))
        return where, params
    if paths:
        # Keep literal BINARY equality and dotted descendants, without
        # evaluating substr/length/concatenation for every row and selector.
        # In UTF-8 the half-open byte range [path + ".", path + "/") is
        # exactly the dotted prefix: "." and "/" are adjacent ASCII values. Explicit
        # BINARY collation keeps case, Unicode and wildcard-looking text
        # literal. BLOB values cannot match either the TEXT equality or range.
        where += (
            " AND (entity_path COLLATE BINARY IN ("
            + ",".join("?" for _ in paths)
            + ") OR "
            + " OR ".join(
                "(entity_path COLLATE BINARY >= ? AND entity_path COLLATE BINARY < ?)"
                for _ in paths
            )
            + ")"
        )
        params.extend(paths)
        for path in paths:
            params.extend((path + ".", path + "/"))
    return where, params


def _decode(raw: object, *, clipped: bool = False) -> str:
    if not isinstance(raw, bytes):
        raise ExplorerError("row", "Snapshot contains an invalid selected field.")
    try:
        return codecs.getincrementaldecoder("utf-8")().decode(raw, final=not clipped)
    except UnicodeError:
        raise ExplorerError("row", "Snapshot contains invalid selected text.") from None


def _time(value: str) -> datetime:
    try:
        if normalize_timestamp(value) != value:
            raise ValueError("noncanonical timestamp")
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise ExplorerError("row", "Snapshot contains an invalid selected timestamp.") from None


def _project(conn: sqlite3.Connection, project: str, paths: list[str], limit: int,
             integrity: dict[str, str], utf8_range: bool = False) -> dict:
    where, params = _scope_sql(project, paths, utf8_range)
    # Count only the chosen project/entity scope; no foreign labels, actors,
    # IDs, counts, hashes or traversal are exported.
    evidence = (
        "(change_type IN ('reject','revert','supersede') "
        "OR coalesce(\"constraint\",'')!='' OR coalesce(stale_when,'')!='' "
        "OR coalesce(expires_when,'')!='' OR coalesce(revisit_after,'')!='')"
    )
    total, evidence_total = conn.execute(
        f"SELECT count(*), coalesce(sum(CASE WHEN {evidence} THEN 1 ELSE 0 END),0) "
        f"FROM events NOT INDEXED WHERE {where}", params,
    ).fetchone()
    state = "matched"
    if not total:
        # Distinguish an empty selected project from an empty entity filter;
        # do not query whether any other project contains records.
        if conn.execute("SELECT 1 FROM events NOT INDEXED WHERE project=? COLLATE BINARY LIMIT 1",
                        (project,)).fetchone() is None:
            state = "empty"
        else:
            state = "filtered_empty"

    fields = [
        f"CASE WHEN typeof(project)='text' AND length(CAST(project AS BLOB))<={MAX_PROJECT_BYTES} "
        "THEN CAST(project AS BLOB) END AS actual_project"
    ]
    identity_exprs = {}
    for field, cap in _IDENTITY_LIMITS.items():
        identity_exprs[field] = (
            f'CASE WHEN typeof("{field}")=\'text\' AND length(CAST("{field}" AS BLOB)) BETWEEN 1 AND {cap} '
            f'THEN CAST("{field}" AS BLOB) END'
        )
    fields.extend(f'{expr} AS "{field}"' for field, expr in identity_exprs.items())
    for field in _TEXT_FIELDS:
        fields.append(
            f'CASE WHEN "{field}" IS NULL OR "{field}"=\'\' THEN X\'\' WHEN typeof("{field}")=\'text\' '
            f'THEN substr(CAST("{field}" AS BLOB),1,{MAX_TEXT_BYTES}) END AS "{field}"'
        )
        fields.append(f'length(CAST("{field}" AS BLOB))>{MAX_TEXT_BYTES} AS "{field}_clipped"')
    fields.append(
        f'CASE WHEN supersedes IS NULL THEN X\'\' WHEN typeof(supersedes)=\'text\' '
        f'AND length(CAST(supersedes AS BLOB))<={MAX_ID_BYTES} THEN CAST(supersedes AS BLOB) END AS target'
    )
    fields.append(f"CASE WHEN {evidence} THEN 1 ELSE 0 END AS evidence")
    # Pick bounded rowids using the original projected identity sort keys
    # before computing clipped text fields. Raw timestamp/id ordering would
    # change the selected set for malformed fields (which become NULL here).
    # Only rowids and bounded keys enter the inner sorter; no secondary index
    # is used. The exact supported events schema is a rowid table: its TEXT
    # primary key is nullable in table_xinfo, unlike WITHOUT ROWID.
    # Keep the outer order, independent scope checks and all resource limits.
    cursor = conn.execute(
        f"SELECT {','.join(fields)} FROM events NOT INDEXED WHERE rowid IN ("
        f"SELECT rowid FROM events NOT INDEXED WHERE {where} "
        f"ORDER BY {identity_exprs['timestamp']} COLLATE BINARY DESC,"
        f"{identity_exprs['id']} COLLATE BINARY DESC LIMIT ?) "
        "ORDER BY timestamp COLLATE BINARY DESC,id COLLATE BINARY DESC",
        [*params, limit],
    )
    events: list[dict] = []
    targets: dict[str, str | None] = {}
    times: dict[str, datetime] = {}
    scope = {"project": project, "entities": paths, "match": "literal_project_exact_or_dotted_case_sensitive"}
    # Reserve a bounded header plus space for each possible explicit link.
    used = 8192 + _json_size(scope)
    evidence_shown = 0
    for raw in cursor:
        row: dict = {field: _decode(raw[field]) for field in _IDENTITY_LIMITS}
        if any("\x00" in value for value in row.values()) or row["id"] in targets:
            raise ExplorerError("row", "Snapshot contains invalid or duplicate selected identities.")
        if (_decode(raw["actual_project"]) != project or
                paths and not any(row["entity_path"] == path or
                                  row["entity_path"].startswith(path + ".") for path in paths)):
            raise ExplorerError("scope", "Snapshot selected row does not match the requested scope.")
        if row["change_type"] not in VALID_CHANGE_TYPES:
            raise ExplorerError("row", "Snapshot contains an unsupported selected change type.")
        when = _time(row["timestamp"])
        clipped_fields = []
        for field in _TEXT_FIELDS:
            clipped = bool(raw[field + "_clipped"])
            row[field] = _decode(raw[field], clipped=clipped)
            if clipped:
                clipped_fields.append(field)
        row["truncated_fields"] = clipped_fields
        row["recorded_evidence"] = bool(raw["evidence"])
        # Link target is never exposed unless both selected endpoints qualify.
        target = None
        if raw["target"] is not None:
            try:
                target = _decode(raw["target"])
            except ExplorerError:
                pass  # unresolved reference; never disclose malformed target
        row["revision_reference"] = "unresolved" if (
            row["change_type"] == "supersede" or target is None or target
        ) else "none"
        cost = _json_size(row) + 2 * MAX_ID_BYTES * 6 + 128
        if used + cost > MAX_OUTPUT_BYTES:
            break
        used += cost
        events.append(row)
        targets[row["id"]] = target
        times[row["id"]] = when
        evidence_shown += int(row["recorded_evidence"])
    by_id = {event["id"]: event for event in events}
    links = []
    for row in events:
        target_id = targets[row["id"]]
        target_row = by_id.get(target_id) if target_id else None
        if (row["change_type"] == "supersede" and target_row is not None
                and target_row["change_type"] in _VERDICTS
                and target_row["entity_path"] == row["entity_path"]
                and times[target_row["id"]] < times[row["id"]]):
            row["revision_reference"] = "selected_explicit"
            links.append({"from": row["id"], "to": target_row["id"], "kind": "recorded_supersession"})
    shown = len(events)
    result = {
        "format": "selvedge.explorer-snapshot/0",
        "source": "explicit_closed_detached_snapshot",
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "snapshot_capture_time": "unknown",
        "scope": scope,
        "state": "projection_empty" if total and not shown else state,
        "total_matching": total, "shown": shown, "omitted": total - shown,
        "omitted_by_limit": max(0, total - limit),
        "omitted_by_budget": min(total, limit) - shown,
        "recorded_evidence_total": evidence_total,
        "recorded_evidence_shown": evidence_shown,
        "recorded_evidence_omitted": evidence_total - evidence_shown,
        "integrity": integrity,
        "events": events,
        "links": links,
        "warnings": [
            "Detached snapshot observed, not a live or latest view; source/project ownership is unverified.",
            "Recorded reasons, actor labels and links are assertions; correctness, identity and completeness are not established.",
            "Bounded SQLite quick_check only; index/table agreement, uniqueness, decision-chain integrity and provenance are not established.",
            "Only selected explicit earlier same-entity verdict links appear; other references are unresolved.",
            "Revisit conditions are recorded text, not evaluated. Missing history is not approval.",
            "Field and row/byte omissions are explicit. This is data, not an HTML-safe rendering.",
        ],
    }
    if _json_size(result) > MAX_OUTPUT_BYTES:
        raise ExplorerError("projection_budget", "Projection exceeds its encoded size limit.")
    return result


def read_explorer_snapshot(*, snapshot: Path, project: str, closed_snapshot: bool,
                           repo: Path | None = None, entities: tuple[str, ...] = (),
                           limit: int = 100) -> dict:
    """Read a bounded, explicit local snapshot without touching a live store."""
    if closed_snapshot is not True:
        raise ExplorerError("snapshot_required", "Confirm a detached, quiesced standalone snapshot.")
    if not _path_supported() or not callable(getattr(sqlite3.Connection, "deserialize", None)):
        raise ExplorerError("unsupported_host", "This prototype requires POSIX no-follow and SQLite deserialize.")
    paths = _validate_scope(project, entities, limit)
    if repo is not None:
        inspection = inspect_repository(repo)
        if inspection["state"] != "snapshot_required":
            raise ExplorerError(inspection["state"], "The selected repository has no usable local store.")
    data = _read_snapshot(snapshot)
    conn = sqlite3.connect(":memory:")
    budget_exhausted: Callable[[], bool] | None = None
    try:
        deserialize = getattr(conn, "deserialize", None)
        if not callable(deserialize):
            raise ExplorerError("unsupported_host", "SQLite deserialize is unavailable.")
        setlimit = getattr(conn, "setlimit", None)
        if not callable(setlimit):
            raise ExplorerError("unsupported_host", "SQLite runtime limits are unavailable.")
        for name, value in (
            ("SQLITE_LIMIT_LENGTH", MAX_SOURCE_BYTES), ("SQLITE_LIMIT_SQL_LENGTH", 65_536),
            ("SQLITE_LIMIT_COLUMN", 256), ("SQLITE_LIMIT_VARIABLE_NUMBER", 256),
            ("SQLITE_LIMIT_ATTACHED", 0), ("SQLITE_LIMIT_EXPR_DEPTH", 100),
            ("SQLITE_LIMIT_COMPOUND_SELECT", 10),
        ):
            setlimit(getattr(sqlite3, name), value)
        deserialize(data)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA query_only=ON")
        if (conn.execute("PRAGMA trusted_schema").fetchone()[0] != 0
                or conn.execute("PRAGMA temp_store").fetchone()[0] != 2
                or conn.execute("PRAGMA query_only").fetchone()[0] != 1):
            raise ExplorerError("unsupported_host", "Required SQLite safety settings are unavailable.")
        # Inspect SQLite's actual encoding after deserialization, before
        # installing the restrictive authorizer. Only UTF-8 may use the
        # binary dotted-prefix range; all other encodings keep legacy scope.
        utf8_range = conn.execute("PRAGMA encoding").fetchone()[0] == "UTF-8"
        budget_exhausted = _budget(conn)
        conn.execute("BEGIN")
        conn.set_authorizer(_authorize)
        _schema(conn)
        # Only known plain tables/indexes passed inspection. quick_check
        # may read other tables, but returns only a generic structural result.
        conn.set_authorizer(None)
        if conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
            raise ExplorerError("snapshot_format", "Snapshot failed its bounded consistency check.")
        conn.set_authorizer(_authorize)
        integrity = {
            "status": "checked", "scope": "sqlite_quick_check_only",
            "decision_chain": "not_checked",
        }
        result = _project(conn, project, paths, limit, integrity, utf8_range)
        result["scope"]["repository_store_presence_checked"] = repo is not None
        result["scope"]["repository_provenance"] = "unverified"
        if _json_size(result) > MAX_OUTPUT_BYTES:
            raise ExplorerError("projection_budget", "Projection exceeds its encoded size limit.")
        return result
    except ExplorerError:
        raise
    except (sqlite3.DatabaseError, UnicodeError, TypeError, ValueError, OverflowError) as exc:
        # Preserve the existing machine-readable error/exit contract. Only
        # the actual progress callback can establish that our work cap fired.
        if isinstance(exc, sqlite3.DatabaseError) and budget_exhausted is not None and budget_exhausted():
            raise ExplorerError(
                "snapshot_invalid",
                "Snapshot exceeded the read work limit. Try a smaller explicit entity "
                "selection or a smaller trusted closed snapshot; reducing the displayed "
                "row limit alone may not reduce read work.",
            ) from None
        raise ExplorerError("snapshot_invalid", "Snapshot is invalid or unsupported.") from None
    finally:
        conn.close()
