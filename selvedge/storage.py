"""SQLite storage layer for Selvedge."""

import copy
import functools
import json
import logging
import re
import sqlite3
import time
import uuid
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TypeVar

from . import chain
from .expires_when import evaluate_expires_when
from .migrations import apply_migrations
from .models import ChangeEvent
from .timeutil import normalize_timestamp, resolve_revisit_due, utc_now_iso

logger = logging.getLogger(__name__)

# How long SQLite's internal busy handler will wait for a lock before giving up,
# in milliseconds. Set via PRAGMA on every connection. WAL mode handles most
# concurrent reads + a single writer cleanly; this timeout covers brief
# contention windows during write-write conflicts.
_BUSY_TIMEOUT_MS = 5_000

# Application-level retry on top of the C-level busy_timeout. Handles the
# rare cases where the busy handler can't engage (e.g. snapshot-isolation
# conflicts in WAL mode that surface as `database is locked` even after
# the busy_timeout expires).
_RETRY_MAX_ATTEMPTS = 5
_RETRY_INITIAL_BACKOFF = 0.05  # seconds
_RETRY_BACKOFF_MULTIPLIER = 2.0
_RETRY_BACKOFF_MAX = 1.0  # cap individual sleeps

T = TypeVar("T")


CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS events (
    id           TEXT PRIMARY KEY,
    timestamp    TEXT NOT NULL,
    entity_type  TEXT NOT NULL DEFAULT 'other',
    entity_path  TEXT NOT NULL,
    change_type  TEXT NOT NULL,
    diff         TEXT NOT NULL DEFAULT '',
    reasoning    TEXT NOT NULL DEFAULT '',
    agent        TEXT NOT NULL DEFAULT '',
    session_id   TEXT NOT NULL DEFAULT '',
    git_commit   TEXT NOT NULL DEFAULT '',
    project      TEXT NOT NULL DEFAULT '',
    changeset_id TEXT NOT NULL DEFAULT '',
    metadata     TEXT NOT NULL DEFAULT '{}',
    -- Active memory v1 (v0.3.8, migration v3). NULLABLE on purpose — pre-v3
    -- rows read back as NULL; new writes store '' for "absent". The local-only
    -- `expires_when` evaluator shipped in v0.3.11; see get_stale_decisions.
    revisit_after TEXT,
    expires_when  TEXT,
    -- Decision states + supersede flow (v0.3.9.1, migration v4). Same
    -- nullable convention. `constraint` is a SQL reserved word — quoted here
    -- and in the INSERTs; it reads back as the plain dict key "constraint".
    supersedes    TEXT,
    "constraint"  TEXT,
    stale_when    TEXT
);
"""

CREATE_TOOL_CALLS_SQL = """
CREATE TABLE IF NOT EXISTS tool_calls (
    id          TEXT PRIMARY KEY,
    timestamp   TEXT NOT NULL,
    tool_name   TEXT NOT NULL,
    entity_path TEXT NOT NULL DEFAULT '',
    success     INTEGER NOT NULL DEFAULT 1,
    error_msg   TEXT NOT NULL DEFAULT '',
    agent       TEXT NOT NULL DEFAULT ''
);
"""

# One audit row per `selvedge migrate-paths --apply` run (v0.3.7). Makes the
# entity-path re-canonicalization operation visible to `selvedge doctor` and
# to future releases, and keeps it reversible by inspection — `detail` holds
# the JSON list of {from, to} rewrites the run performed. Introduced as a
# plain ``CREATE TABLE IF NOT EXISTS`` (the same way ``tool_calls`` was added)
# rather than a versioned migration, since it's a brand-new table, not an
# alteration of an existing one — so opening a v0.3.7 DB with an older
# Selvedge doesn't trip the doctor's downgrade detector.
CREATE_PATH_MIGRATIONS_SQL = """
CREATE TABLE IF NOT EXISTS path_migrations (
    id             TEXT PRIMARY KEY,
    timestamp      TEXT NOT NULL,
    rows_scanned   INTEGER NOT NULL DEFAULT 0,
    rows_rewritten INTEGER NOT NULL DEFAULT 0,
    collisions     INTEGER NOT NULL DEFAULT 0,
    agent          TEXT NOT NULL DEFAULT '',
    detail         TEXT NOT NULL DEFAULT '{}'
);
"""

CREATE_INDEXES_SQL = [
    "CREATE INDEX IF NOT EXISTS idx_entity_path   ON events(entity_path);",
    # The exact-or-dotted-prefix read below `prior_attempts`, `blame` and the
    # PreToolUse hook is `entity_path = ? OR entity_path LIKE ?`. SQLite's
    # default LIKE is case-insensitive, so it can only use a NOCASE-collated
    # index for the prefix half — against the BINARY `idx_entity_path` above
    # it falls back to scanning every row. This index is what keeps the
    # hook's per-call cost flat as the store grows; without it the hook's p50
    # goes 68ms at 10k events to ~4.9s at 890k. Do NOT replace the LIKE with
    # a >=/< range or GLOB to avoid it: those are case-SENSITIVE and would
    # change which rows match.
    "CREATE INDEX IF NOT EXISTS idx_entity_path_nocase "
    "ON events(entity_path COLLATE NOCASE);",
    "CREATE INDEX IF NOT EXISTS idx_timestamp     ON events(timestamp);",
    "CREATE INDEX IF NOT EXISTS idx_project       ON events(project);",
    "CREATE INDEX IF NOT EXISTS idx_change_type   ON events(change_type);",
    "CREATE INDEX IF NOT EXISTS idx_tc_tool_name  ON tool_calls(tool_name);",
    "CREATE INDEX IF NOT EXISTS idx_tc_timestamp  ON tool_calls(timestamp);",
    "CREATE INDEX IF NOT EXISTS idx_pm_timestamp  ON path_migrations(timestamp);",
]

# Schema migrations are now declared in selvedge.migrations as an explicit,
# versioned list with bootstrap detection for pre-versioning databases. Each
# migration runs at most once per database, recorded in ``schema_migrations``.


# All LIKE patterns use this escape character so that user-supplied input
# containing '_' or '%' isn't interpreted as a wildcard. Without this,
# `search("user_id")` would match `userXid`, `userYid`, etc., and any
# entity name containing an underscore (which is most of them) would
# return false positives.
_LIKE_ESCAPE = "\\"


# Marker appended to an oversized field so truncation is visible in the
# stored text itself, not just inferable from a byte count. `count_truncated`
# and `selvedge stats` both key off it.
_TRUNCATION_SENTINEL = "…[truncated "


def truncate_field(text: str, max_bytes: int) -> tuple[str, int]:
    """Clip ``text`` to ``max_bytes`` UTF-8 bytes, returning (text, dropped).

    ``max_bytes <= 0`` means no limit. The marker records how much went
    missing, so a reader of the stored event can tell the difference between
    reasoning that was terse and reasoning that was cut off.

    Truncation is on an encoded-byte boundary, then decoded with
    ``errors="ignore"`` so a multi-byte character split by the cut is dropped
    rather than stored as a replacement character.
    """
    if max_bytes <= 0 or not text:
        return text, 0
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, 0
    dropped = len(encoded) - max_bytes
    kept = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return f"{kept}{_TRUNCATION_SENTINEL}{_human_bytes(dropped)}]", dropped


def _human_bytes(n: int) -> str:
    """Byte count as a short human string — `12KB`, `3.4MB`."""
    if n < 1024:
        return f"{n}B"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f}KB"
    return f"{n / (1024 * 1024):.1f}MB"


def _escape_like(s: str) -> str:
    """Escape LIKE wildcards in user input. Pair with ``ESCAPE '\\'`` in SQL."""
    return (
        s.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2)
         .replace("_", _LIKE_ESCAPE + "_")
         .replace("%", _LIKE_ESCAPE + "%")
    )


# Entity-path canonicalization (v0.3.7) -------------------------------------
#
# A single deterministic chokepoint so that ``src/auth.py::login`` and
# ``./src/auth.py::login`` resolve to the SAME entity instead of silently
# splitting history. Wired into ``_normalize_for_storage`` so EVERY write —
# the MCP ``log_change`` tool, the ``selvedge log`` CLI command, and the
# migration importers (which batch through ``log_event_batch``) — stores a
# canonical path. Nothing writes an un-canonicalized ``entity_path`` after
# this lands.
_LEADING_DOT_SLASH_RE = re.compile(r"^(?:\./)+")
_MULTI_SLASH_RE = re.compile(r"/{2,}")


def canonicalize_entity_path(entity_path: str) -> str:
    """Return the canonical form of an ``entity_path``.

    Deterministic and idempotent. Applies, in order:

      1. trim surrounding whitespace,
      2. normalize separators to ``/`` (Windows-style ``\\`` becomes ``/``),
      3. collapse runs of slashes (``a//b`` -> ``a/b``),
      4. strip any number of leading ``./`` segments (``././src`` -> ``src``).

    **Case is preserved on purpose.** Filesystems differ — macOS and Windows
    are case-insensitive by default, but most Linux filesystems are
    case-sensitive — so silently lowercasing would collapse genuinely
    distinct entities (``Users`` vs ``users``) on case-sensitive hosts.
    Case-collisions are surfaced as a ``selvedge doctor`` warning instead of
    being merged away. The ``::`` symbol separator and dotted column paths
    are left untouched (only slash separators are normalized).

    A non-empty input never canonicalizes to the empty string: if the rules
    above would strip everything (e.g. ``"./"``), the trimmed original is
    returned so a write can't end up with an empty ``entity_path``.
    """
    trimmed = entity_path.strip()
    canonical = trimmed.replace("\\", "/")
    canonical = _MULTI_SLASH_RE.sub("/", canonical)
    canonical = _LEADING_DOT_SLASH_RE.sub("", canonical)
    return canonical or trimmed


# SQLite's built-in LIKE folds ASCII letters only. Match the read-side
# exact equality OR escaped dotted-prefix predicate for import conflict
# checks; do not change stored case or explicitly linked target eligibility.
_SQLITE_LIKE_ASCII_FOLD = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"
)


def matches_dotted_entity_query(entity_path: str, query_path: str) -> bool:
    """Match the storage's binary equality or escaped dotted-prefix LIKE.

    Inputs are canonical paths; punctuation is literal, just as in _escape_like.
    LIKE also stops at an embedded NUL, unlike SQL binary equality.
    """
    if entity_path == query_path:
        return True
    candidate = entity_path.split("\0", 1)[0].translate(_SQLITE_LIKE_ASCII_FOLD)
    prefix = query_path.split("\0", 1)[0].translate(_SQLITE_LIKE_ASCII_FOLD)
    if "\0" in query_path:
        return candidate == prefix
    return candidate.startswith(prefix + ".")


def _parse_iso(ts: str) -> datetime:
    """Parse a stored canonical UTC timestamp into an aware ``datetime``.

    Stored timestamps always carry the ``Z`` suffix (see ``timeutil``), so
    this is the inverse used for proximity-window math in
    :meth:`SelvedgeStorage.get_prior_attempts`.
    """
    s = ts[:-1] + "+00:00" if ts.endswith(("Z", "z")) else ts
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


# Change types that represent the removal/teardown of an entity. An "attempt"
# (any non-removal event) is inferred as *reverted* when one of these follows
# it on the same path — the v0.3.7 add->remove proximity heuristic. The
# explicit ``revert`` type (v0.3.9.1, pulled forward from the v0.3.11 plan
# for the git-history importer) is a removal by definition. ``reject``
# (v0.3.11) counts too: the standing verdict on a rejected path is negative,
# a later supersede can re-open it, and the digest names it as a dead path —
# but in ``get_prior_attempts`` an explicit reject/revert that closes no
# earlier attempt surfaces as its OWN row (the verdict IS the record).
# Implicit removal types only fold into the attempt they close.
_REMOVAL_CHANGE_TYPES: frozenset[str] = frozenset(
    {"remove", "delete", "index_remove", "revert", "reject"}
)

# The explicit-verdict subset: change types whose presence states the outcome
# outright rather than implying it. An attempt closed by one of these reports
# ``confidence: "exact"`` in ``get_prior_attempts`` (v0.3.11) — the v0.3.7
# add->remove proximity window is only a tiebreaker for the implicit types.
_EXPLICIT_VERDICT_CHANGE_TYPES: frozenset[str] = frozenset({"revert", "reject"})

# Words too generic to count toward a stale_when keyword match. Only tokens of
# 4+ characters are considered at all, so the list only needs 4+ char glue
# words. Deliberately small — precision comes from requiring MULTIPLE
# overlapping tokens, not from an exhaustive stopword list.
_STALE_WHEN_STOPWORDS: frozenset[str] = frozenset({
    "about", "after", "again", "against", "because", "been", "before",
    "being", "between", "changed", "changes", "could", "does", "doing",
    "during", "each", "every", "from", "have", "here", "into", "longer",
    "more", "most", "much", "must", "once", "only", "other", "over",
    "same", "should", "since", "some", "such", "than", "that", "their",
    "them", "then", "there", "these", "they", "this", "those", "through",
    "under", "until", "used", "using", "very", "well", "were", "what",
    "when", "where", "which", "while", "will", "with", "would", "your",
})

# Minimum number of distinct overlapping tokens for a stale_when condition to
# count as matched by a later change event. Two is the precision floor: one
# shared word ("payment") is coincidence, two ("payment" + "provider") is
# signal.
_STALE_WHEN_MIN_OVERLAP = 2

# How many of the most recent change events get scanned for stale_when
# keyword overlap. Bounds the work on huge stores; recent events are the
# only ones that can plausibly represent "the world changed".
_STALE_WHEN_SCAN_LIMIT = 500


def _keyword_tokens(text: str) -> set[str]:
    """Lowercased 4+ character word tokens of ``text``, minus stopwords.

    The shared tokenizer for the stale_when keyword-overlap heuristic —
    deterministic, dependency-free, no LLM. Splits on any non-alphanumeric
    run so ``payments.provider`` yields both ``payments`` and ``provider``.
    """
    tokens = re.split(r"[^a-z0-9_]+", text.lower())
    return {
        t for t in tokens if len(t) >= 4 and t not in _STALE_WHEN_STOPWORDS
    }

# Read tools whose calls count as "this entity is in active use" for the
# v0.3.8 stale-decisions active-use weighting. A decision aging past its
# revisit_after only surfaces if the entity has actually been looked at (or
# its changeset kept moving) — pure age alone never surfaces. Recorded in the
# local-only ``tool_calls`` telemetry by both the MCP tools and the CLI.
_ACTIVE_USE_TOOLS: frozenset[str] = frozenset({"blame", "diff", "prior_attempts"})


def _paths_related(a: str, b: str) -> bool:
    """True if two entity paths are the same entity or a dotted-prefix pair.

    Mirrors the storage prefix convention (``X`` covers ``X.col``) in both
    directions, so a ``blame users`` tool-call counts as active use of a
    ``users.email`` decision and vice versa. Boundary is the literal ``.`` so
    ``users`` doesn't spuriously match ``users_audit``.
    """
    if a == b:
        return True
    return a.startswith(b + ".") or b.startswith(a + ".")


def _derive_path_status(events: list[dict]) -> str:
    """Derive the current decision status for one entity path.

    ``events`` is the path's full timeline, oldest first. The latest event
    wins:

      - a removal (``remove`` / ``delete`` / ``index_remove`` / ``revert`` /
        ``reject``) → ``"reverted"``
      - a ``supersede`` → ``"reopened"`` (the prior revert no longer stands)
      - anything else → ``"active"``
      - no events at all → ``"no_history"``

    Pure derivation over the append-only log — no stored state, so the
    status can never drift from the events that imply it.
    """
    if not events:
        return "no_history"
    latest = events[-1]
    if latest["change_type"] in _REMOVAL_CHANGE_TYPES:
        return "reverted"
    if latest["change_type"] == "supersede":
        return "reopened"
    return "active"


def _idless_supersede_target_id(
    removals_on_path: Iterable[dict],
    supersede_timestamp: str,
) -> str:
    """The single removal an id-less supersede re-opens, or ``""``.

    Same rule as :meth:`SelvedgeStorage.log_supersede` and
    :meth:`SelvedgeStorage.get_prior_attempts` (issue #30): an id-less
    supersede re-opens at most the most recent removal on that path at or
    before its write time. ``removals_on_path`` must be timestamp-ascending
    so the last qualifying row is the latest. Empty string when nothing
    precedes the supersede — a dangling re-open marker flips nothing.
    """
    s_ts = _parse_iso(supersede_timestamp)
    preceding = [
        rm for rm in removals_on_path if _parse_iso(rm["timestamp"]) <= s_ts
    ]
    return preceding[-1]["id"] if preceding else ""


def _reopened_event_ids(
    supersede_events: Iterable[dict],
    removals: Iterable[dict],
) -> set[str]:
    """Ids of events a later supersede re-opens (explicit id or auto-link).

    Conservative precision, matching ``log_supersede`` / issue #30:

    * **Explicit** — ``change_type == "supersede"`` and ``supersedes == E.id``.
      The id is the source of truth; path is not re-checked here (the
      writer already constrained the target).
    * **Auto-link** — an id-less supersede (``supersedes`` empty) re-opens
      at most the single removal it would have auto-linked: the latest
      prior removal on the *same* ``entity_path`` among
      :data:`_REMOVAL_CHANGE_TYPES`. Earlier unrelated siblings on that
      path stay un-reopened.

    A weaker "any later supersede on the same path" filter is deliberately
    not used — it over-filters a same-path ``revisit_after`` / ``stale_when``
    sibling the supersede did not target.
    """
    reopened: set[str] = set()
    removals_by_path: dict[str, list[dict]] = {}
    for rm in removals:
        removals_by_path.setdefault(rm["entity_path"], []).append(rm)
    for path_removals in removals_by_path.values():
        path_removals.sort(key=lambda e: e["timestamp"])

    for s in supersede_events:
        target = s.get("supersedes") or ""
        if target:
            reopened.add(target)
            continue
        linked = _idless_supersede_target_id(
            removals_by_path.get(s["entity_path"], []),
            s["timestamp"],
        )
        if linked:
            reopened.add(linked)
    return reopened


def _trail_phase(change_type: str) -> str:
    """Map a change_type to its phase label in a decision trail.

    The tried → reverted → re-opened vocabulary used by
    :meth:`SelvedgeStorage.get_decision_status` and the CLI renderers.
    """
    if change_type in _REMOVAL_CHANGE_TYPES:
        return "reverted"
    if change_type == "supersede":
        return "reopened"
    return "tried"


def _stale_reason_text(
    signals: list[str],
    matched_terms: tuple | list = (),
    expires_detail: str = "",
) -> str:
    """Render the surfacing signals into a one-line, deterministic summary.

    Pure templated assembly — the human-readable half of the ``stale_decisions``
    contract, with no LLM hop. Returns the empty string for no signals (which
    never happens on a surfaced row, but keeps the field always-present).
    ``expires_detail`` is the evaluator's one-liner for the ``expires_when``
    signals (v0.3.11), empty when neither fired.
    """
    phrases = {
        "queried": "the entity was queried (blame/diff/prior_attempts) after the decision",
        "changeset_activity": "its changeset kept moving with later sibling changes",
    }
    sentences: list[str] = []
    if "expires_when_fired" in signals:
        sentences.append(
            f"expired — its expires_when condition fired ({expires_detail})."
        )
    if "expires_manual_review" in signals:
        sentences.append(
            "manual review — its expires_when condition cannot be evaluated "
            f"locally ({expires_detail})."
        )
    parts = [phrases[s] for s in signals if s in phrases]
    if parts:
        sentences.append(
            "past its revisit date and still active — " + "; ".join(parts) + "."
        )
    if "stale_when_match" in signals:
        terms = ", ".join(matched_terms)
        sentences.append(
            "review suggested — a later change matched its stale_when "
            f"condition ({terms}); not un-retired automatically."
        )
    return " ".join(sentences)


def _coalesce_event_nullables(row: dict) -> dict:
    """Normalize one event row to the always-populated read shape, in place.

    ``revisit_after`` / ``expires_when`` are NULLABLE, so rows written before
    migration v3 read back as ``NULL`` — likewise ``supersedes`` /
    ``constraint`` / ``stale_when`` (v0.3.9.1, migration v4) for pre-v4 rows.
    This keeps every read path on the "every field always populated, never
    null" convention — so diff / history / search / changeset /
    prior_attempts agree with blame / stale_decisions instead of leaking
    ``null`` for a pre-migration row.

    ``metadata`` is decoded here too (v0.3.10). It is stored as a JSON TEXT
    column, and only the ``blame`` tool used to parse it — so ``BlameResult``
    declared ``metadata: dict`` while diff / history / search / changeset /
    prior_attempts handed back the raw string, and the documented
    rename-following idiom ``event["metadata"]["renamed_from"]`` raised
    ``TypeError: string indices must be integers`` on five of the six read
    surfaces. Decoding at this chokepoint fixes every one of them at once,
    which is the point of having a chokepoint. Malformed JSON degrades to
    ``{}`` rather than raising: a read path must not fail on one bad row.
    """
    for col in ("revisit_after", "expires_when", "supersedes", "constraint", "stale_when"):
        if row.get(col) is None:
            row[col] = ""
    md = row.get("metadata")
    if isinstance(md, str):
        try:
            row["metadata"] = json.loads(md) if md else {}
        except json.JSONDecodeError:
            row["metadata"] = {}
    elif md is None:
        row["metadata"] = {}
    return row


def _is_locked_error(exc: BaseException) -> bool:
    """Return True if ``exc`` represents a transient SQLite lock contention."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _retry_on_locked(fn: Callable[..., T]) -> Callable[..., T]:
    """
    Decorator: retry on SQLite ``database is locked`` / ``busy`` errors
    with exponential backoff. Other exceptions propagate immediately.

    The PRAGMA ``busy_timeout`` set on each connection handles the common
    case at the C level; this decorator is defense in depth for snapshot
    conflicts in WAL mode that escape the busy handler.

    Safe under retry: SQLite returns ``locked``/``busy`` *before* the
    write is applied, so re-running the wrapped method does not produce
    duplicate inserts.
    """

    @functools.wraps(fn)
    def wrapper(*args: object, **kwargs: object) -> T:
        backoff = _RETRY_INITIAL_BACKOFF
        for attempt in range(1, _RETRY_MAX_ATTEMPTS + 1):
            try:
                return fn(*args, **kwargs)
            except sqlite3.OperationalError as exc:
                if not _is_locked_error(exc):
                    raise
                if attempt == _RETRY_MAX_ATTEMPTS:
                    logger.error(
                        "selvedge.storage: database still locked after %d attempts; giving up",
                        attempt,
                    )
                    raise
                logger.warning(
                    "selvedge.storage: database busy on attempt %d/%d, retrying in %.2fs",
                    attempt,
                    _RETRY_MAX_ATTEMPTS,
                    backoff,
                )
                time.sleep(backoff)
                backoff = min(backoff * _RETRY_BACKOFF_MULTIPLIER, _RETRY_BACKOFF_MAX)
        # Unreachable — the loop either returns or raises on the final attempt
        raise RuntimeError("retry loop exited without returning")

    return wrapper


def _open_connection(db_path: Path) -> sqlite3.Connection:
    """
    Open a SQLite connection tuned for Selvedge.

    Caller is responsible for closing — prefer :meth:`SelvedgeStorage._session`
    which handles commit/rollback/close as a context manager.
    """
    conn = sqlite3.connect(str(db_path), timeout=_BUSY_TIMEOUT_MS / 1000)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
    except sqlite3.OperationalError:
        # WAL mode unsupported on some filesystems (e.g. network mounts).
        # Fall back to default DELETE journal mode — still fully functional.
        logger.debug("selvedge.storage: WAL mode unavailable; using default journal mode")
    conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS};")
    return conn


class SelvedgeStorage:
    """Thread-safe SQLite-backed event store."""

    def __init__(self, db_path: Path, *, read_only: bool = False):
        """Open storage. Candidate read_only mode never initializes or migrates.

        Reads include committed WAL data; each session owns one transaction.
        SQLite may create/update WAL/SHM sidecars: this is not filesystem
        write confinement. Separate query calls are separate snapshots.
        """
        if type(read_only) is not bool:
            raise TypeError("read_only must be a bool")
        self._read_only = read_only
        self._snapshot_connection: sqlite3.Connection | None = None
        self.db_path = Path(db_path)
        if read_only:
            self.db_path = self.db_path.resolve(strict=True)
            if not self.db_path.is_file():
                raise ValueError("Read-only database must be an existing file")
            self._validate_read_only_schema()
        else:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._init_db()

    def _require_writable(self) -> None:
        if self._read_only:
            raise PermissionError("Storage was opened read_only")

    def _validate_read_only_schema(self) -> None:
        from ._readonly_schema import REQUIRED_COLUMNS
        from .migrations import MIGRATIONS

        with self._session() as conn:
            try:
                ledger = [(row["version"], row["name"]) for row in
                          conn.execute("SELECT version, name FROM schema_migrations")]
                actual = set(ledger)
                expected = {(migration.version, migration.name) for migration in MIGRATIONS}
                if actual != expected or len(ledger) != len(expected):
                    raise ValueError("Unsupported read-only schema migration ledger")
                for table, columns in REQUIRED_COLUMNS.items():
                    kind = conn.execute("SELECT type, sql FROM sqlite_master WHERE name=?", (table,)).fetchone()
                    if kind is None or kind[0] != "table" or "VIRTUAL TABLE" in (kind[1] or "").upper():
                        raise ValueError("Unsupported read-only schema table")
                    # Historical ALTER TABLE migrations may append columns that
                    # the fresh initializer places earlier. Reads address columns
                    # by name (including SELECT * rows converted to mappings).
                    present = {tuple(row)[1:] for row in conn.execute(f'PRAGMA table_info("{table}")')}
                    if {column[1:] for column in columns} != present:
                        raise ValueError("Unsupported read-only schema columns")
            except sqlite3.DatabaseError as exc:
                raise ValueError("Unsupported or invalid read-only database schema") from exc

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        """
        Return a raw connection. Prefer :meth:`_session` which manages the
        transaction and connection lifecycle correctly.

        Retained for backward compatibility — direct use leaks connections
        unless the caller explicitly closes them.
        """
        if not self._read_only:
            return _open_connection(self.db_path)
        conn = sqlite3.connect(self.db_path.as_uri() + "?mode=ro", uri=True,
                               timeout=_BUSY_TIMEOUT_MS / 1000)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
            return conn
        except BaseException:
            conn.close()
            raise

    @contextmanager
    def _session(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        """
        Context manager that yields a connection and guarantees
        ``commit-on-success / rollback-on-error / always-close``.

        Use for every read or write — fixes the connection-leak that
        ``with self._connect() as conn`` had (sqlite3.Connection's own
        context manager handles the transaction but does NOT close the
        connection on exit).

        ``immediate=True`` opens the transaction with ``BEGIN IMMEDIATE`` so
        the write lock is taken up front. Required for any write that first
        reads the chain head (``log_event`` / ``log_event_batch`` / the
        boundary-record writers): with SQLite's default deferred
        transactions two processes could both read the same head and fork
        the chain. Same rationale as the ``BEGIN IMMEDIATE`` in
        :mod:`selvedge.migrations`; a busy ``BEGIN IMMEDIATE`` raises the
        usual locked/busy error, which :func:`_retry_on_locked` and the
        ``busy_timeout`` PRAGMA already handle.
        """
        if immediate:
            self._require_writable()
        if self._snapshot_connection is not None:
            yield self._snapshot_connection
            return
        conn = self._connect()
        try:
            if self._read_only:
                conn.execute("BEGIN")
            if immediate:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            if not self._read_only:
                conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def _read_snapshot(self) -> Iterator["SelvedgeStorage"]:
        """Pin related reads to one query-only transaction on a temporary view.

        The original store remains thread-safe and holds no shared connection.
        The view is scoped to this context and the calling thread. It does not
        initialize, migrate or validate a legacy store as a new open would.
        """
        with self._session() as conn:
            conn.execute("PRAGMA query_only=ON")
            if not conn.in_transaction:
                conn.execute("BEGIN")
            snapshot = copy.copy(self)
            snapshot._read_only = True
            snapshot._snapshot_connection = conn
            yield snapshot

    def _init_db(self) -> None:
        """
        Create the base tables and run any pending schema migrations.

        Base tables are idempotent (``CREATE TABLE IF NOT EXISTS``); the
        migration runner uses a separate ``schema_migrations`` ledger so
        every additive change after v0.1.0 runs exactly once per DB.
        """
        self._require_writable()
        with self._session() as conn:
            conn.execute(CREATE_TABLE_SQL)
            conn.execute(CREATE_TOOL_CALLS_SQL)
            conn.execute(CREATE_PATH_MIGRATIONS_SQL)
            # Tamper-evidence sidecar (v0.3.11). A brand-new table added as
            # CREATE TABLE IF NOT EXISTS — deliberately NOT a MIGRATIONS
            # entry, for the same reason as path_migrations above: opening
            # this DB with an older Selvedge must not trip verify's
            # downgrade detector.
            conn.execute(chain.CREATE_EVENT_CHAIN_SQL)
            conn.execute(chain.CREATE_EVENT_CHAIN_INDEX_SQL)
            for idx_sql in CREATE_INDEXES_SQL:
                conn.execute(idx_sql)
        # Migrations open their own connection and manage transactions
        # per-migration so a partial failure leaves the DB in a known state.
        with self._session() as conn:
            apply_migrations(conn)
            # The revisit_after index is created here — AFTER migrations — so
            # the column is guaranteed to exist on both fresh DBs (added by
            # CREATE_TABLE_SQL) and upgraded ones (added by migration v3). It
            # can't live in CREATE_INDEXES_SQL, which runs before migrations.
            #
            # PARTIAL on purpose: it indexes only rows that actually carry a
            # revisit date, which is the exact predicate get_stale_decisions
            # filters on. That keeps the index tiny AND makes building it
            # instant on a freshly-migrated multi-million-event DB where every
            # existing row is NULL (a full index would scan all N rows).
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_revisit_after "
                "ON events(revisit_after) "
                "WHERE revisit_after IS NOT NULL AND revisit_after != ''"
            )
            # Cheap read probe (no write lock) — the immediate transaction in
            # _ensure_genesis only runs on the one construction that first
            # enables the chain, keeping the hook's per-call cost flat.
            chain_empty = (
                conn.execute("SELECT seq FROM event_chain LIMIT 1").fetchone() is None
            )
        if chain_empty:
            self._ensure_genesis()

    @_retry_on_locked
    def _ensure_genesis(self) -> None:
        """Append the genesis chain record the first time the chain is enabled.

        Genesis carries ``{enabled_at, pre_chain_count, pre_chain_max_timestamp,
        selvedge_version}`` — rows already in the store are *unchained, not
        invalid* (surfaced by verify's ``chain_coverage`` warning). Runs under
        ``BEGIN IMMEDIATE`` and re-checks emptiness under the lock so N
        processes opening a fresh DB append exactly one genesis record.
        """
        self._require_writable()
        from . import __version__

        with self._session(immediate=True) as conn:
            if conn.execute("SELECT seq FROM event_chain LIMIT 1").fetchone() is not None:
                return  # another process won the race
            pre_chain_count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            max_ts = conn.execute(
                "SELECT COALESCE(MAX(timestamp), '') FROM events"
            ).fetchone()[0]
            chain.append_genesis(
                conn,
                enabled_at=utc_now_iso(),
                pre_chain_count=int(pre_chain_count),
                pre_chain_max_timestamp=str(max_ts),
                selvedge_version=__version__,
            )

    # ------------------------------------------------------------------
    # Write — change events
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_for_storage(event: ChangeEvent) -> ChangeEvent:
        """Canonicalize the entity_path and normalize the timestamp pre-insert.

        This is the single write chokepoint for entity-path canonicalization
        (v0.3.7): both :meth:`log_event` and :meth:`log_event_batch` route
        through here, so the MCP tool, the CLI, and the importers all store
        canonical paths without each having to remember to call
        :func:`canonicalize_entity_path` themselves.
        """
        event.entity_path = canonicalize_entity_path(event.entity_path)
        try:
            event.timestamp = normalize_timestamp(event.timestamp)
        except (ValueError, TypeError):
            event.timestamp = utc_now_iso()
        return event

    @staticmethod
    def _event_row(event: ChangeEvent) -> tuple:
        return (
            event.id, event.timestamp, event.entity_type,
            event.entity_path, event.change_type, event.diff,
            event.reasoning, event.agent, event.session_id,
            event.git_commit, event.project, event.changeset_id,
            event.metadata, event.revisit_after, event.expires_when,
            event.supersedes, event.constraint, event.stale_when,
        )

    # Shared column list for the two INSERT paths. `constraint` is a SQL
    # reserved word, so it must stay quoted.
    _INSERT_SQL = """
        INSERT INTO events
            (id, timestamp, entity_type, entity_path, change_type,
             diff, reasoning, agent, session_id, git_commit, project,
             changeset_id, metadata, revisit_after, expires_when,
             supersedes, "constraint", stale_when)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """

    @_retry_on_locked
    def log_event(self, event: ChangeEvent) -> ChangeEvent:
        """Persist a ChangeEvent and return it (with id/timestamp set).

        The event and its tamper-evidence chain record (v0.3.11) land in one
        ``BEGIN IMMEDIATE`` transaction — the write lock is taken before the
        chain head is read so two writers cannot fork the chain (§7.1 of the
        tamper-evidence proposal).
        """
        self._require_writable()
        self._normalize_for_storage(event)
        with self._session(immediate=True) as conn:
            conn.execute(self._INSERT_SQL, self._event_row(event))
            chain.append_event_records(conn, [event])
        return event

    @_retry_on_locked
    def log_event_batch(
        self, events: Iterable[ChangeEvent], *, require_disjoint_paths: Iterable[str] = ()
    ) -> list[ChangeEvent]:
        """
        Persist multiple ChangeEvents in a single transaction.

        Significantly faster than calling :meth:`log_event` in a loop
        when importing large migration histories — one connection, one
        commit, one fsync. Also makes the import atomic: either all
        events land or none do. Chain records are appended in the same
        transaction with ONE head read for the whole batch, so importers
        are cheaper than a per-event design.
        """
        self._require_writable()
        events = list(events)
        if not events:
            return events
        rows = [self._event_row(self._normalize_for_storage(e)) for e in events]
        disjoint = {canonicalize_entity_path(path) for path in require_disjoint_paths}
        with self._session(immediate=True) as conn:
            if disjoint:
                # Include older pre-canonicalization rows; applying exactly
                # the storage normalization prevents alias bypass.
                for row in conn.execute("SELECT DISTINCT entity_path FROM events"):
                    existing = canonicalize_entity_path(row["entity_path"])
                    if any(
                        matches_dotted_entity_query(existing, path)
                        or matches_dotted_entity_query(path, existing)
                        for path in disjoint
                    ):
                        raise ValueError("receiver already contains history overlapping an explicit imported decision")
            conn.executemany(self._INSERT_SQL, rows)
            chain.append_event_records(conn, events)
        return events

    @_retry_on_locked
    def log_supersede(
        self,
        entity_path: str,
        *,
        diff: str = "",
        reasoning: str = "",
        constraint: str = "",
        stale_when: str = "",
        revisit_after: str = "",
        expires_when: str = "",
        supersedes: str = "",
        agent: str = "",
        session_id: str = "",
        git_commit: str = "",
        project: str = "",
        changeset_id: str = "",
    ) -> ChangeEvent:
        """Record a ``supersede`` event that re-opens a reverted decision.

        The store stays append-only: nothing is edited or deleted. A new
        ``change_type="supersede"`` event is written whose ``supersedes``
        field links the prior event it overrides, and every read surface
        (``prior_attempts`` / ``blame`` / :meth:`get_decision_status`)
        derives "this verdict no longer stands" from that link.

        Linking rules:

          - ``supersedes`` given — it must be the id of an existing event on
            the same entity path (exact or dotted-prefix); otherwise
            ``ValueError``. Explicit beats inferred.
          - ``supersedes`` empty — auto-link to the most recent removal event
            (``remove`` / ``delete`` / ``index_remove`` / ``revert`` /
            ``reject`` — the full :data:`_REMOVAL_CHANGE_TYPES` set, so an
            id-less supersede after a standalone rejection re-opens the
            rejection, not an older remove) on the path. If the path has no
            removal to re-open, ``ValueError`` — superseding nothing is
            almost always a mis-targeted entity path, and an explicit error
            beats a dangling re-open marker.

        The stored event inherits the superseded event's ``entity_type`` so
        the trail stays coherent. Returns the stored :class:`ChangeEvent`.

        ``diff`` and ``revisit_after`` are accepted here for the same reason
        the other decision fields are: re-opening a reverted decision is a
        change like any other, so the migration text that re-applies it and
        the date to check it again both belong on the event. They were
        previously accepted by ``log_change``, validated, and then dropped.
        """
        self._require_writable()
        canonical = canonicalize_entity_path(entity_path)
        prefix = f"{_escape_like(canonical)}.%"
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT id, entity_path, entity_type, change_type FROM events
                WHERE entity_path = ? OR entity_path LIKE ? ESCAPE '\\'
                ORDER BY timestamp DESC
                """,
                (canonical, prefix),
            ).fetchall()

        if supersedes:
            target = next((r for r in rows if r["id"] == supersedes), None)
            if target is None:
                raise ValueError(
                    f"supersedes id {supersedes!r} does not match any event "
                    f"on entity {canonical!r}"
                )
        else:
            target = next(
                (r for r in rows if r["change_type"] in _REMOVAL_CHANGE_TYPES),
                None,
            )
            if target is None:
                raise ValueError(
                    f"no reverted decision to supersede on {canonical!r} — "
                    "no removal event (remove/delete/index_remove/revert/"
                    "reject) found; pass an explicit event id if you mean "
                    "to override a non-removal event"
                )

        event = ChangeEvent(
            entity_path=canonical,
            change_type="supersede",
            entity_type=target["entity_type"],
            diff=diff,
            reasoning=reasoning,
            agent=agent,
            session_id=session_id,
            git_commit=git_commit,
            project=project,
            changeset_id=changeset_id,
            supersedes=target["id"],
            revisit_after=revisit_after,
            expires_when=expires_when,
            constraint=constraint,
            stale_when=stale_when,
        )
        return self.log_event(event)

    @_retry_on_locked
    def log_rename(
        self,
        old_path: str,
        new_path: str,
        *,
        entity_type: str = "other",
        diff: str = "",
        reasoning: str = "",
        agent: str = "",
        session_id: str = "",
        git_commit: str = "",
        project: str = "",
        changeset_id: str = "",
        revisit_after: str = "",
        expires_when: str = "",
        constraint: str = "",
        stale_when: str = "",
    ) -> list[ChangeEvent]:
        """Record a rename as the dual-event pattern (v0.3.7).

        Emits a ``rename`` event on ``old_path`` and a ``create`` event on
        ``new_path`` whose ``metadata.renamed_from`` records the canonical old
        path. Like the dual-event importer pattern, the new-path
        ``blame`` / ``diff`` can show the create event. Prior history remains
        on the old path; query it separately. Both paths run
        through the shared write chokepoint, so both land canonicalized.

        ``revisit_after`` / ``expires_when`` / ``constraint`` / ``stale_when``
        land on the ``create`` event only. The new path represents the
        surviving entity, so duplicating the decision onto both would make
        one rename surface twice in ``stale`` and leave the nudge reading a
        value on the old path.

        Returns the two stored events ``[rename, create]``, oldest first.
        """
        self._require_writable()
        canonical_old = canonicalize_entity_path(old_path)
        rename_event = ChangeEvent(
            entity_path=old_path,
            change_type="rename",
            entity_type=entity_type,
            diff=diff,
            reasoning=reasoning,
            agent=agent,
            session_id=session_id,
            git_commit=git_commit,
            project=project,
            changeset_id=changeset_id,
        )
        create_event = ChangeEvent(
            entity_path=new_path,
            change_type="create",
            entity_type=entity_type,
            diff=diff,
            reasoning=reasoning,
            agent=agent,
            session_id=session_id,
            git_commit=git_commit,
            project=project,
            changeset_id=changeset_id,
            metadata=json.dumps({"renamed_from": canonical_old}),
            revisit_after=revisit_after,
            expires_when=expires_when,
            constraint=constraint,
            stale_when=stale_when,
        )
        return self.log_event_batch([rename_event, create_event])

    # ------------------------------------------------------------------
    # Write — tool call telemetry (local only, never networked)
    # ------------------------------------------------------------------

    @_retry_on_locked
    def backfill_git_commit(self, commit_hash: str, window_minutes: int = 60) -> int:
        """
        Backfill ``git_commit`` on recent events that don't have one yet.

        Finds events logged within the last ``window_minutes`` minutes whose
        ``git_commit`` field is empty and sets it to ``commit_hash``.

        Default window widened to 60 minutes (was 10) so longer-running
        agent sessions still get their events stamped after a commit lands.

        Called automatically by the post-commit git hook installed via
        ``selvedge install-hook``.

        Returns:
            Number of events updated.
        """
        self._require_writable()
        cutoff = normalize_timestamp(
            (datetime.now(timezone.utc) - timedelta(minutes=window_minutes)).isoformat()
        )
        with self._session() as conn:
            cursor = conn.execute(
                "UPDATE events SET git_commit = ? WHERE git_commit = '' AND timestamp >= ?",
                (commit_hash, cutoff),
            )
            return cursor.rowcount

    def count_missing_git_commit(self, since: str = "") -> int:
        """
        Count events with no ``git_commit`` set.

        Used by ``selvedge status`` to nudge users toward installing the
        post-commit hook when events are piling up unstamped — events
        without a commit hash are hard to correlate with code later.
        """
        clauses = ["git_commit = ''"]
        params: list = []
        if since:
            clauses.append("timestamp >= ?")
            params.append(since)
        sql = f"SELECT COUNT(*) FROM events WHERE {' AND '.join(clauses)}"
        with self._session() as conn:
            return conn.execute(sql, params).fetchone()[0]

    @_retry_on_locked
    def record_tool_call(
        self,
        tool_name: str,
        entity_path: str = "",
        success: bool = True,
        error_msg: str = "",
        agent: str = "",
    ) -> None:
        """
        Record a single MCP tool invocation for coverage analysis.

        This is local-only telemetry — nothing leaves the machine.
        Use ``get_tool_stats()`` or ``selvedge stats`` to view coverage.

        ``agent`` enables the per-agent breakdown in ``selvedge stats`` —
        catches the case where one agent (e.g. claude-code) is well
        instrumented but another (e.g. cursor) isn't logging changes.
        Older callers passing only the original five positional args
        keep working: ``agent`` defaults to ''.
        """
        self._require_writable()
        try:
            with self._session() as conn:
                conn.execute(
                    """
                    INSERT INTO tool_calls
                        (id, timestamp, tool_name, entity_path,
                         success, error_msg, agent)
                    VALUES (?,?,?,?,?,?,?)
                    """,
                    (
                        str(uuid.uuid4()),
                        utc_now_iso(),
                        tool_name,
                        entity_path,
                        int(success),
                        error_msg,
                        agent,
                    ),
                )
        except Exception:
            # Telemetry must never crash the tool that called it. Log so the
            # failure is visible if SELVEDGE_LOG_LEVEL=DEBUG, but swallow.
            logger.exception("selvedge.storage: failed to record tool call %r", tool_name)

    def get_agent_event_keys(self, agent: str) -> set[tuple[str, str]]:
        """Return the ``(git_commit, entity_path)`` pairs stored for ``agent``.

        The idempotency index for importers that key on commit + entity
        (v0.3.9.1 ``selvedge import --from-git``): re-running an import
        skips any pair already present instead of duplicating events.
        """
        with self._session() as conn:
            rows = conn.execute(
                "SELECT git_commit, entity_path FROM events WHERE agent = ?",
                (agent,),
            ).fetchall()
        return {(r["git_commit"], r["entity_path"]) for r in rows}

    def get_tool_query_paths(self, tool_name: str, since: str = "") -> list[str]:
        """Canonicalized entity paths passed to ``tool_name`` calls since ``since``.

        Powers the PreToolUse enforcement hook's "was prior_attempts queried
        for this entity in this session?" check (v0.3.9.1). Reads the same
        local-only ``tool_calls`` telemetry both the MCP tools and the CLI
        commands write to, so a query on either surface satisfies the hook.
        Paths are canonicalized here because ``tool_calls`` stores the raw
        agent-supplied value (same posture as ``get_stale_decisions``).
        """
        # Failed or rejected lookups are diagnostic receipts, not evidence
        # that a caller completed recall. Legacy success=1 receipts retain
        # their existing interpretation (the old schema cannot distinguish).
        clauses = ["tool_name = ?", "entity_path != ''", "success = 1"]
        params: list = [tool_name]
        if since:
            clauses.append("timestamp >= ?")
            params.append(since)
        sql = (
            f"SELECT DISTINCT entity_path FROM tool_calls "
            f"WHERE {' AND '.join(clauses)}"
        )
        with self._session() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [canonicalize_entity_path(r["entity_path"]) for r in rows]

    def get_last_tool_call_timestamp(self, *, successful_only: bool = False) -> str | None:
        """Return the latest recorded timestamp, or None when no row qualifies.

        Both CLI and MCP paths write these observations, sometimes before the
        operation runs. A row marked successful is not proof of transport,
        client wiring, activation or completion.
        """
        where = " WHERE success = 1" if successful_only else ""
        with self._session() as conn:
            row = conn.execute(
                f"SELECT timestamp FROM tool_calls{where} ORDER BY timestamp DESC LIMIT 1"
            ).fetchone()
        return row[0] if row else None

    def count_tool_calls(self) -> int:
        """Total rows in the ``tool_calls`` table.

        Used by ``selvedge doctor`` to drive the oversized-table WARN row
        introduced in v0.3.6. Exposed as its own method so doctor tests
        can stub the count via monkeypatch without inserting 100k rows.
        """
        with self._session() as conn:
            return conn.execute("SELECT COUNT(*) FROM tool_calls").fetchone()[0]

    @_retry_on_locked
    def count_events_before(self, cutoff: str) -> int:
        """How many events an events-prune would delete.

        Read-only, and shown in the confirmation prompt: "delete 412 events"
        is a decision a user can actually make; "delete old events" is not.
        """
        with self._session() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM events WHERE timestamp < ?", (cutoff,)
            ).fetchone()[0]

    @_retry_on_locked
    def prune_events(self, cutoff: str) -> int:
        """Delete ``events`` rows older than ``cutoff`` (exclusive).

        The only method in this class that destroys captured reasoning. It is
        deliberately dumb — no gating, no prompting — because the gates belong
        where the user is, in :mod:`selvedge.prune`, and a storage method that
        also enforced policy would be two things that can disagree.

        It does, however, append a count-only ``tombstone`` chain record in
        the same transaction as the ``DELETE`` (v0.3.11) whenever CHAINED
        rows were actually removed. The tombstone is not a gate — the
        deliberately-dumb posture holds — it is the audit trail: a gated
        prune becomes the first destructive operation that leaves a trace
        *inside the database* rather than only in ``.selvedge/prune.log``,
        and an ungated ``sqlite3`` deletion of chained rows now fails
        ``selvedge verify``.

        The tombstone counts only deleted rows that HAVE chain records.
        Pre-genesis (unchained) rows leave "no gap and no tombstone" per
        §5.2 of the tamper-evidence proposal — counting them would bank
        allowance that ``verify_chain``'s absent-row accounting can never
        consume, silently masking a later ungated deletion of chained rows.

        Callers must satisfy both the confirmation and ``SELVEDGE_DESTRUCTIVE``
        gates first; :func:`selvedge.prune.run_events_prune` is the supported
        entry point and re-checks the environment itself.
        """
        self._require_writable()
        with self._session(immediate=True) as conn:
            # Count the chained casualties BEFORE the DELETE, in the same
            # immediate transaction, so the tombstone matches exactly what
            # this statement removes from the chain's coverage.
            chained = conn.execute(
                "SELECT COUNT(*) FROM events e WHERE e.timestamp < ? "
                "AND EXISTS (SELECT 1 FROM event_chain c "
                "            WHERE c.event_id = e.id AND c.kind = 'event')",
                (cutoff,),
            ).fetchone()[0]
            cursor = conn.execute("DELETE FROM events WHERE timestamp < ?", (cutoff,))
            deleted = cursor.rowcount
            if chained > 0:
                chain.append_tombstone(conn, cutoff=cutoff, count=int(chained))
            return deleted

    def prune_tool_calls(self, cutoff: str) -> int:
        """Delete ``tool_calls`` rows older than ``cutoff`` (exclusive).

        ``cutoff`` is a UTC ISO timestamp; rows with ``timestamp < cutoff``
        are removed. Returns the number of rows deleted.

        Wraps with :func:`_retry_on_locked` so a concurrent ``log_change``
        insert can't lose the prune to a transient ``database is locked``
        in WAL mode.

        v0.3.6 only prunes ``tool_calls``; the events-table prune path
        lands in v0.3.10 alongside ``.selvedge/config.toml`` and an
        explicit ``SELVEDGE_DESTRUCTIVE=1`` gate.
        """
        self._require_writable()
        with self._session() as conn:
            cursor = conn.execute(
                "DELETE FROM tool_calls WHERE timestamp < ?",
                (cutoff,),
            )
            return cursor.rowcount

    # ------------------------------------------------------------------
    # Entity-path migration (v0.3.7 — `selvedge migrate-paths`)
    # ------------------------------------------------------------------

    @_retry_on_locked
    def recanonicalize_paths(self, *, apply: bool = False, agent: str = "") -> dict:
        """Re-canonicalize every stored ``entity_path`` (v0.3.7 backfill).

        Scans the events table, computes the canonical form of each path, and
        reports the rows whose stored value differs. With ``apply=False`` (the
        ``selvedge migrate-paths`` dry-run default) nothing is written — the
        caller gets the planned rewrites plus the *collisions report*:
        pre-canonicalization paths that converge to the same canonical value,
        i.e. histories that the migration would MERGE. With ``apply=True`` the
        rewrites land in one transaction and a single audit row is appended to
        ``path_migrations``.

        Idempotent on the event data: re-running after an ``apply`` rewrites
        zero rows because every path is already canonical. (Each ``apply`` run
        still records its own ``path_migrations`` audit row — the trail is the
        point.)

        With ``apply=True`` the run also appends ONE covering ``amend``
        chain record (v0.3.11) binding every rewritten row's id to its
        recomputed ``core_hash``, in the same transaction as the rewrites and
        the audit row — ``entity_path`` is inside the protected core, so a
        legitimate rewrite must re-bind it or the next ``selvedge verify``
        would read as tampering.

        Returns a report dict with ``applied``, ``rows_scanned``,
        ``rows_to_rewrite``, ``rows_rewritten`` (0 on a dry run), the
        ``rewrites`` list (``{id, from, to}``), and the ``collisions`` list
        (``{canonical, paths}``).
        """
        if apply:
            self._require_writable()
        with self._session(immediate=apply) as conn:
            rows = conn.execute("SELECT id, entity_path FROM events").fetchall()
            rows_scanned = len(rows)

            rewrites: list[dict] = []
            # canonical value -> set of distinct original paths feeding into it
            convergence: dict[str, set[str]] = {}
            for r in rows:
                original = r["entity_path"]
                canonical = canonicalize_entity_path(original)
                convergence.setdefault(canonical, set()).add(original)
                if canonical != original:
                    rewrites.append(
                        {"id": r["id"], "from": original, "to": canonical}
                    )

            # A collision is any canonical value reached from >1 DISTINCT
            # original path — applying the migration merges those histories.
            collisions = [
                {"canonical": canonical, "paths": sorted(paths)}
                for canonical, paths in sorted(convergence.items())
                if len(paths) > 1
            ]

            if apply:
                for rw in rewrites:
                    conn.execute(
                        "UPDATE events SET entity_path = ? WHERE id = ?",
                        (rw["to"], rw["id"]),
                    )
                conn.execute(
                    """
                    INSERT INTO path_migrations
                        (id, timestamp, rows_scanned, rows_rewritten,
                         collisions, agent, detail)
                    VALUES (?,?,?,?,?,?,?)
                    """,
                    (
                        str(uuid.uuid4()),
                        utc_now_iso(),
                        rows_scanned,
                        len(rewrites),
                        len(collisions),
                        agent,
                        json.dumps({"rewrites": rewrites, "collisions": collisions}),
                    ),
                )
                if rewrites:
                    # One covering amend record per run (not per row), with
                    # the full row list in detail. Recompute each rewritten
                    # row's core hash from the RAW stored columns so the
                    # binding covers exactly what is now on disk.
                    chain.append_amend(
                        conn,
                        field="entity_path",
                        rows=[
                            {
                                "event_id": rw["id"],
                                "new_core_hash": chain.core_hash_for_event_id(
                                    conn, rw["id"]
                                ),
                            }
                            for rw in rewrites
                        ],
                        reason="migrate-paths",
                    )

        return {
            "applied": apply,
            "rows_scanned": rows_scanned,
            "rows_to_rewrite": len(rewrites),
            "rows_rewritten": len(rewrites) if apply else 0,
            "rewrites": rewrites,
            "collisions": collisions,
        }

    def get_last_path_migration(self) -> dict | None:
        """Return the most recent ``path_migrations`` audit row, or None.

        Used by ``selvedge doctor`` to surface when ``migrate-paths`` last ran
        and what it rewrote — keeping the entity-path migration visible.
        """
        with self._session() as conn:
            row = conn.execute(
                "SELECT id, timestamp, rows_scanned, rows_rewritten, collisions, "
                "agent FROM path_migrations ORDER BY timestamp DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    # ------------------------------------------------------------------
    # Read — change events
    # ------------------------------------------------------------------

    def get_entity_history(
        self, entity_path: str, limit: int = 20
    ) -> list[dict]:
        """
        Return change history for an entity or entity prefix.
        e.g. "users" matches "users", "users.email", "users.created_at".

        Each row carries an always-present derived ``superseded_by`` key —
        the id of a later ``supersede`` event that explicitly links this row
        via its ``supersedes`` field, or ``""``. That makes the full
        tried → reverted → re-opened trail readable straight off the diff
        output without a second query.
        """
        canonical = canonicalize_entity_path(entity_path)
        prefix_pattern = f"{_escape_like(canonical)}.%"
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM events
                WHERE entity_path = ? OR entity_path LIKE ? ESCAPE '\\'
                ORDER BY timestamp DESC
                LIMIT ?
                """,
                (canonical, prefix_pattern, limit),
            ).fetchall()
            results = [_coalesce_event_nullables(dict(r)) for r in rows]
            ids = [r["id"] for r in results]
            superseded: dict[str, str] = {}
            if ids:
                placeholders = ",".join("?" for _ in ids)
                for link in conn.execute(
                    f"SELECT id, supersedes FROM events "
                    f"WHERE supersedes IN ({placeholders})",
                    ids,
                ).fetchall():
                    superseded[link["supersedes"]] = link["id"]
        for r in results:
            r["superseded_by"] = superseded.get(r["id"], "")
        return results

    def get_blame(self, entity_path: str) -> dict | None:
        """Return the most recent event for an exact entity path.

        The query path is canonicalized the same way the write path is, so
        ``blame("./src/auth.py")`` finds what ``log_change`` stored as
        ``src/auth.py`` — the shipped agent prompt tells agents to run
        ``prior_attempts`` and then ``blame`` on the same string, and those
        two must not disagree about what an entity is.
        """
        canonical = canonicalize_entity_path(entity_path)
        with self._session() as conn:
            row = conn.execute(
                """
                SELECT * FROM events
                WHERE entity_path = ?
                ORDER BY timestamp DESC
                LIMIT 1
                """,
                (canonical,),
            ).fetchone()
        return _coalesce_event_nullables(dict(row)) if row else None

    def get_history(
        self,
        since: str = "",
        entity_path: str = "",
        project: str = "",
        changeset_id: str = "",
        limit: int = 50,
    ) -> list[dict]:
        """Return filtered history across all entities."""
        clauses = ["1=1"]
        params: list = []

        if since:
            clauses.append("timestamp >= ?")
            params.append(since)
        if entity_path:
            canonical = canonicalize_entity_path(entity_path)
            clauses.append("(entity_path = ? OR entity_path LIKE ? ESCAPE '\\')")
            params.extend([canonical, f"{_escape_like(canonical)}.%"])
        if project:
            clauses.append("project = ?")
            params.append(project)
        if changeset_id:
            clauses.append("changeset_id = ?")
            params.append(changeset_id)

        params.append(limit)
        sql = f"SELECT * FROM events WHERE {' AND '.join(clauses)} ORDER BY timestamp DESC LIMIT ?"

        with self._session() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_coalesce_event_nullables(dict(r)) for r in rows]

    def get_changeset(self, changeset_id: str) -> list[dict]:
        """
        Return all events belonging to a changeset, oldest first.

        A changeset groups related changes made as part of a single feature
        or task (e.g. "add stripe billing" touching multiple entities).
        """
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM events WHERE changeset_id = ? ORDER BY timestamp ASC",
                (changeset_id,),
            ).fetchall()
        return [_coalesce_event_nullables(dict(r)) for r in rows]

    def list_changesets(self, project: str = "", since: str = "") -> list[dict]:
        """
        Return a summary of all changesets: id, event count, agent, time range.

        Each entry has: changeset_id, event_count, agent (most common),
        first_event, last_event, project.
        """
        clauses = ["changeset_id != ''"]
        params: list = []
        if project:
            clauses.append("project = ?")
            params.append(project)
        if since:
            clauses.append("timestamp >= ?")
            params.append(since)

        where = " AND ".join(clauses)
        sql = f"""
            SELECT
                changeset_id,
                COUNT(*)          AS event_count,
                MIN(timestamp)    AS first_event,
                MAX(timestamp)    AS last_event,
                project
            FROM events
            WHERE {where}
            GROUP BY changeset_id
            ORDER BY last_event DESC
        """
        with self._session() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    #: SQLite raises `LIKE or GLOB pattern too complex` past
    #: SQLITE_MAX_LIKE_PATTERN_LENGTH (50,000 by default). An agent pasting a
    #: large diff into a search or `prior_attempts(description=...)` would hit
    #: it and get a raw OperationalError instead of the project's error-dict
    #: convention. Truncating is the right call over rejecting: a query this
    #: long is a paste, and its first few thousand characters are the signal.
    _MAX_QUERY_CHARS = 4096

    def search(self, query: str, limit: int = 20) -> list[dict]:
        """Full-text search across entity_path, diff, reasoning, and agent.

        Deliberately does NOT match ``change_type``. It used to, undocumented,
        which meant a query like "revert" or "migrate" returned every event of
        that type rather than the events whose reasoning discusses one — a
        confidently wrong answer with nothing in the docs to explain it.
        """
        pattern = f"%{_escape_like(query[: self._MAX_QUERY_CHARS])}%"
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM events
                WHERE entity_path LIKE ? ESCAPE '\\'
                   OR diff        LIKE ? ESCAPE '\\'
                   OR reasoning   LIKE ? ESCAPE '\\'
                   OR agent       LIKE ? ESCAPE '\\'
                ORDER BY timestamp DESC
                LIMIT ?
                """,
                (pattern, pattern, pattern, pattern, limit),
            ).fetchall()
        return [_coalesce_event_nullables(dict(r)) for r in rows]

    def count(self) -> int:
        """Total number of change events logged."""
        with self._session() as conn:
            return conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    def get_reverted_entities(self, limit: int = 5) -> list[dict]:
        """Entities whose standing verdict is *reverted*, most recent first.

        Powers the session-start digest's wedge section. Derived from the
        append-only log the same way `get_decision_status` derives it — an
        entity counts as reverted when its latest event is a removal, so a
        later `supersede` correctly drops it off this list. Include the
        source event id so review annotations cannot leak between decisions
        on the same entity path.
        """
        placeholders = ",".join("?" for _ in _REMOVAL_CHANGE_TYPES)
        with self._session() as conn:
            rows = conn.execute(
                f"""
                SELECT e.id, e.entity_path, e.reasoning, e.timestamp, e.change_type
                FROM events e
                JOIN (
                    SELECT entity_path, MAX(timestamp) AS latest
                    FROM events GROUP BY entity_path
                ) last
                  ON e.entity_path = last.entity_path AND e.timestamp = last.latest
                WHERE e.change_type IN ({placeholders})
                ORDER BY e.timestamp DESC
                LIMIT ?
                """,
                (*sorted(_REMOVAL_CHANGE_TYPES), limit),
            ).fetchall()
        return [_coalesce_event_nullables(dict(r)) for r in rows]

    def get_session_logged_paths(self, session_id: str) -> set[str]:
        """Entity paths this session already has events for.

        Used by the PreCompact reminder to subtract what is already captured,
        so the hook only names work that would actually be lost.
        """
        if not session_id:
            return set()
        with self._session() as conn:
            rows = conn.execute(
                "SELECT DISTINCT entity_path FROM events WHERE session_id = ?",
                (session_id,),
            ).fetchall()
        return {r["entity_path"] for r in rows}

    def get_session_truncated_paths(self, session_id: str) -> set[str]:
        """Entity paths whose LATEST event in this session carries a truncation marker.

        Powers the PreCompact reminder's truncation line (v0.3.11): a stored
        event whose diff or reasoning ends in ``…[truncated NNKB]`` means the
        clipped text now exists only in the session context that compaction
        is about to destroy. The reminder names those entities separately
        from the never-logged ones — "log exists but was cut" is a different
        failure from "no log at all".

        Only the path's most recent event in the session is considered, so
        the reminder goes quiet for an entity once the agent follows its own
        instruction and re-logs a concise (untruncated) version — the same
        goes-quiet contract the unlogged list follows. The store stays
        append-only: the old truncated event remains; it just stops being
        the newest word on the path.
        """
        if not session_id:
            return set()
        pattern = f"%{_TRUNCATION_SENTINEL}%"
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT e.entity_path
                FROM events e
                JOIN (
                    SELECT entity_path, MAX(timestamp) AS latest
                    FROM events WHERE session_id = ?
                    GROUP BY entity_path
                ) last
                  ON e.entity_path = last.entity_path AND e.timestamp = last.latest
                WHERE e.session_id = ? AND (e.diff LIKE ? OR e.reasoning LIKE ?)
                """,
                (session_id, session_id, pattern, pattern),
            ).fetchall()
        return {r["entity_path"] for r in rows}

    def count_truncated(self) -> int:
        """How many events carry a truncation marker (v0.3.10).

        `selvedge stats` surfaces this so oversized-and-clipped reasoning is
        visible rather than silently lossy — the risk the size bounds trade
        against.
        """
        pattern = f"%{_TRUNCATION_SENTINEL}%"
        with self._session() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM events WHERE diff LIKE ? OR reasoning LIKE ?",
                (pattern, pattern),
            ).fetchone()[0]

    def scan_events_for_text(self, limit: int = 5000) -> list[dict]:
        """Newest events with just the free-text fields, for the secret scan.

        Deliberately narrow: `selvedge doctor` needs id / timestamp /
        entity_path / reasoning / diff and nothing else, and this can run over
        a large store.
        """
        with self._session() as conn:
            rows = conn.execute(
                "SELECT id, timestamp, entity_path, reasoning, diff FROM events "
                "ORDER BY timestamp DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def iter_decision_fields_for_text(
        self, *, limit: int, max_chars: int
    ) -> Iterator[dict]:
        """Stream bounded prefixes of the two unconstrained decision fields.

        Slice encoded bytes before returning rows to Python; unlike SQLite's
        text substr(), the BLOB slice does not stop at embedded NUL. Four
        bytes per character covers valid Unicode in all SQLite encodings.
        NULL and non-text legacy values are not scanned as if they were text.
        """
        with self._session() as conn:
            encoding = conn.execute("PRAGMA encoding").fetchone()[0]
            if encoding not in ("UTF-8", "UTF-16le", "UTF-16be"):
                return
            codec = {"UTF-8": "utf-8", "UTF-16le": "utf-16-le", "UTF-16be": "utf-16-be"}[encoding]
            for row in conn.execute(
                """
                SELECT id, timestamp, entity_path,
                  CASE WHEN typeof("constraint") = 'text'
                       THEN substr(CAST("constraint" AS BLOB), 1, ?) END AS "constraint",
                  CASE WHEN typeof(stale_when) = 'text'
                       THEN substr(CAST(stale_when AS BLOB), 1, ?) END AS stale_when
                FROM events ORDER BY timestamp DESC LIMIT ?
                """,
                (max_chars * 4, max_chars * 4, limit),
            ):
                data = dict(row)
                for field in ("constraint", "stale_when"):
                    value = data[field]
                    if value is not None:
                        data[field] = value.decode(codec, errors="ignore")[:max_chars]
                yield data

    def find_case_collisions(self) -> list[dict]:
        """Return groups of distinct entity_paths that differ only by case.

        Powers the ``selvedge doctor`` case-collision watch (v0.3.7). Because
        canonicalization preserves case on purpose, sibling paths like
        ``Users.email`` and ``users.email`` coexist as separate entities —
        correct on case-sensitive Linux, but usually a typo on
        case-insensitive macOS/Windows. Surfacing them keeps the divergence
        visible without silently merging it. Each group is
        ``{"lower": <lowercased path>, "paths": [<distinct originals>]}``.
        """
        with self._session() as conn:
            rows = conn.execute(
                "SELECT DISTINCT entity_path FROM events"
            ).fetchall()
        groups: dict[str, set[str]] = {}
        for r in rows:
            path = r["entity_path"]
            groups.setdefault(path.lower(), set()).add(path)
        return [
            {"lower": lower, "paths": sorted(paths)}
            for lower, paths in sorted(groups.items())
            if len(paths) > 1
        ]

    @staticmethod
    def _annotate_attempt(
        event: dict,
        *,
        outcome: str,
        confidence: str,
        outcome_reasoning: str,
        superseding: dict | None,
        path_status: str,
        match_type: str,
    ) -> dict:
        """Build one ``get_prior_attempts`` result row from an event dict.

        Shared by attempt rows and standalone explicit-verdict rows so they
        can't drift on the eight always-present trail keys.
        ``match_type`` records how the row was found (v0.3.9.1): "exact" for
        entity-path lookups, "substring" for description mode; the optional
        semantic layer contributes "fuzzy" rows with a real ``similarity`` —
        0.0 here means "not a similarity match".
        """
        annotated = _coalesce_event_nullables(dict(event))
        annotated["outcome"] = outcome
        annotated["confidence"] = confidence
        annotated["outcome_reasoning"] = outcome_reasoning
        annotated["superseded_by"] = (
            superseding["id"] if superseding is not None else ""
        )
        annotated["supersede_reasoning"] = (
            superseding["reasoning"] if superseding is not None else ""
        )
        annotated["current_status"] = path_status
        annotated["match_type"] = match_type
        annotated["similarity"] = 0.0
        return annotated

    def get_prior_attempts(
        self,
        *,
        entity_path: str = "",
        query: str = "",
        min_confidence: str = "proximity_high",
        window_minutes: int = 10080,
        limit: int = 20,
    ) -> list[dict]:
        """Return prior change attempts on an entity, each with inferred outcome.

        Storage layer for the v0.3.7 ``prior_attempts`` wedge. Two lookup
        modes (``entity_path`` takes precedence when both are given):

          - ``entity_path`` — events at that canonical path (exact + ``.``
            prefix, so a table query also sees its columns).
          - ``query`` — free-text substring across reasoning / diff /
            entity_path, to find candidate entities by description.

        For each candidate path the timeline is walked oldest-first and every
        non-removal event (the "attempt") is paired with the next removal
        event (``remove`` / ``delete`` / ``index_remove`` / ``revert`` /
        ``reject``) on the same path. A paired attempt reports
        ``outcome="reverted"`` — unless a later ``supersede`` event re-opened
        the verdict, in which case it reports ``outcome="reopened"``
        (v0.3.9.1). An unpaired attempt reports ``outcome="active"``.

        **Confidence tiers (v0.3.11 classifier upgrade).** An attempt closed
        by an *explicit* verdict event (``revert`` / ``reject``) reports
        ``confidence="exact"`` — the outcome is stated, not inferred. The
        v0.3.7 proximity heuristic is only the tiebreaker for the implicit
        removal types: ``proximity_high`` when the attempt->removal gap is
        within ``window_minutes``, else ``proximity_low`` (active attempts
        are always ``proximity_low``).

        **Standalone explicit verdicts.** A ``reject`` or ``revert`` event
        that closes no earlier recorded attempt surfaces as its OWN row
        with ``outcome="rejected"`` or ``"reverted"`` and
        ``confidence="exact"``. This includes imported reverts whose
        original attempt predates the local store. ``outcome_reasoning``
        is the verdict's own reasoning. A later supersede re-opens only
        its linked verdict to ``outcome="reopened"``, like a paired verdict.

        Conservative-recall posture: ``min_confidence="proximity_high"`` (the
        default) returns only the high-confidence "tried then rejected"
        signal — the ``exact`` tier always clears that floor; pass
        ``"proximity_low"`` to include the noisy tail. An empty list is the
        preferred answer over a false positive.

        Each result is an event dict plus eight always-present keys —
        ``outcome``, ``confidence``, ``outcome_reasoning`` (the reverting
        event's reasoning, or ``""`` while active), ``superseded_by`` (the
        supersede event's id when the revert was re-opened, else ``""``),
        ``supersede_reasoning`` (why it was re-opened, else ``""``),
        ``current_status`` (the path's derived status: ``active`` /
        ``reverted`` / ``reopened``), ``match_type`` (``exact`` for
        entity-path mode, ``substring`` for description mode; the optional
        semantic layer contributes ``fuzzy`` rows), and ``similarity``
        (``0.0`` unless the row came from a fuzzy match). Together they read
        as the full trail: tried → reverted → re-opened. Removal events are
        folded into the attempt they close; an explicit ``reject`` or
        ``revert`` closing nothing appears as its own verdict row instead.
        Newest first, capped at ``limit``.
        """
        with self._session() as conn:
            if entity_path:
                canonical = canonicalize_entity_path(entity_path)
                prefix = f"{_escape_like(canonical)}.%"
                rows = conn.execute(
                    """
                    SELECT * FROM events
                    WHERE entity_path = ? OR entity_path LIKE ? ESCAPE '\\'
                    ORDER BY entity_path ASC, timestamp ASC
                    """,
                    (canonical, prefix),
                ).fetchall()
            elif query:
                pattern = f"%{_escape_like(query[: self._MAX_QUERY_CHARS])}%"
                path_rows = conn.execute(
                    """
                    SELECT DISTINCT entity_path FROM events
                    WHERE entity_path LIKE ? ESCAPE '\\'
                       OR diff        LIKE ? ESCAPE '\\'
                       OR reasoning   LIKE ? ESCAPE '\\'
                    """,
                    (pattern, pattern, pattern),
                ).fetchall()
                paths = [r["entity_path"] for r in path_rows]
                if not paths:
                    return []
                placeholders = ",".join("?" for _ in paths)
                rows = conn.execute(
                    f"SELECT * FROM events WHERE entity_path IN ({placeholders}) "
                    "ORDER BY entity_path ASC, timestamp ASC",
                    paths,
                ).fetchall()
            else:
                return []

        # Group the (already path/time-ordered) rows by entity_path.
        by_path: dict[str, list[dict]] = {}
        for r in rows:
            by_path.setdefault(r["entity_path"], []).append(dict(r))

        window = timedelta(minutes=window_minutes)
        results: list[dict] = []
        for events in by_path.values():
            removals = [e for e in events if e["change_type"] in _REMOVAL_CHANGE_TYPES]
            supersede_events = [e for e in events if e["change_type"] == "supersede"]
            path_status = _derive_path_status(events)

            # A dense path can otherwise scan every removal for every
            # attempt (and every id-less supersede). Small paths keep the
            # original scan to avoid building an index they do not need.
            # The SQL order is lexical, so legacy mixed-offset/precision
            # timestamps may not be chronological. Never sort those rows:
            # the original walk deliberately selects in SQL order.
            removal_times: list[datetime] | None = None
            # Conservative cutoff: the work estimate cannot reach 4096
            # on paths with <=127 rows, keeping ordinary histories on the
            # legacy scan while indexing genuinely dense timelines.
            dense = len(removals) * max(1, len(events) - len(removals)) >= 4096
            if dense:
                try:
                    parsed = [_parse_iso(rm["timestamp"]) for rm in removals]
                    if all(a <= b for a, b in zip(parsed, parsed[1:], strict=False)):
                        removal_times = parsed
                except (AttributeError, TypeError, ValueError, OverflowError):
                    # Preserve the legacy scan's lazy error behavior. An
                    # invalid tail may never be reached by a first-match
                    # attempt, so building the index must not raise.
                    pass

            # Resolve each ID-LESS supersede to the single removal it
            # re-opens: the most recent removal at its write time — the same
            # rule log_supersede's auto-link applies (GitHub issue #30: the
            # old timestamp fallback matched EVERY earlier removal on the
            # path, so one hand-logged supersede flipped unrelated reverts
            # to "reopened"). Events are timestamp-ASC within the path, so
            # the last qualifying removal is the most recent one.
            idless_targets: dict[str, str] = {}
            for s in supersede_events:
                if s["supersedes"]:
                    continue
                if removal_times is None:
                    linked = _idless_supersede_target_id(removals, s["timestamp"])
                else:
                    index = bisect_right(removal_times, _parse_iso(s["timestamp"])) - 1
                    linked = removals[index]["id"] if index >= 0 else ""
                if linked:
                    idless_targets[s["id"]] = linked

            # Match next(...) in original order, not the last supersede.
            # Retain the original scanner for unusual legacy removal IDs:
            # the old comparison can match an empty or NULL target.
            first_supersedes: dict[str, dict] | None = None
            if dense and all(
                isinstance(rm["id"], str) and rm["id"] for rm in removals
            ):
                first_supersedes = {}
                for s in supersede_events:
                    for target in (s["supersedes"], idless_targets.get(s["id"])):
                        if isinstance(target, str) and target:
                            first_supersedes.setdefault(target, s)

            def _superseding_of(
                closed: dict,
                supersede_events: list[dict] = supersede_events,
                idless_targets: dict[str, str] = idless_targets,
                first_supersedes: dict[str, dict] | None = first_supersedes,
            ) -> dict | None:
                """The supersede that re-opens ``closed``, or None.

                An explicit id-link only re-opens ITS removal; an id-less
                supersede only re-opens the one removal it resolves to.
                """
                if first_supersedes is not None:
                    return first_supersedes.get(closed["id"])
                return next(
                    (
                        s
                        for s in supersede_events
                        if s["supersedes"] == closed["id"]
                        or idless_targets.get(s["id"]) == closed["id"]
                    ),
                    None,
                )

            closing_ids: set[str] = set()
            paired: list[tuple[dict, dict | None]] = []
            for e in events:
                if e["change_type"] in _REMOVAL_CHANGE_TYPES:
                    continue  # removals surface via the attempt they close
                attempt_ts = _parse_iso(e["timestamp"])
                if removal_times is None:
                    closing = next(
                        (
                            rm
                            for rm in removals
                            if _parse_iso(rm["timestamp"]) >= attempt_ts
                        ),
                        None,
                    )
                else:
                    index = bisect_left(removal_times, attempt_ts)
                    closing = removals[index] if index < len(removals) else None
                if closing is not None:
                    closing_ids.add(closing["id"])
                paired.append((e, closing))

            for e, closing in paired:
                superseding: dict | None = None
                if closing is None:
                    outcome, confidence, outcome_reasoning = (
                        "active",
                        "proximity_low",
                        "",
                    )
                else:
                    if closing["change_type"] in _EXPLICIT_VERDICT_CHANGE_TYPES:
                        # Explicit reject/revert states the outcome outright —
                        # the high-confidence tier, no window involved.
                        confidence = "exact"
                    else:
                        gap = _parse_iso(closing["timestamp"]) - _parse_iso(
                            e["timestamp"]
                        )
                        confidence = (
                            "proximity_high" if gap <= window else "proximity_low"
                        )
                    outcome = "reverted"
                    outcome_reasoning = closing["reasoning"]
                    superseding = _superseding_of(closing)
                    if superseding is not None:
                        outcome = "reopened"
                results.append(
                    self._annotate_attempt(
                        e,
                        outcome=outcome,
                        confidence=confidence,
                        outcome_reasoning=outcome_reasoning,
                        superseding=superseding,
                        path_status=path_status,
                        match_type="exact" if entity_path else "substring",
                    )
                )

            # An explicit verdict is evidence even when the original attempt
            # was never recorded (for example a pre-Selvedge Git revert).
            # Paired verdicts stay folded into their attempt: no duplicate row.
            for verdict in removals:
                if (
                    verdict["change_type"] not in _EXPLICIT_VERDICT_CHANGE_TYPES
                    or verdict["id"] in closing_ids
                ):
                    continue
                superseding = _superseding_of(verdict)
                outcome = "rejected" if verdict["change_type"] == "reject" else "reverted"
                results.append(
                    self._annotate_attempt(
                        verdict,
                        outcome="reopened" if superseding is not None else outcome,
                        confidence="exact",
                        outcome_reasoning=verdict["reasoning"],
                        superseding=superseding,
                        path_status=path_status,
                        match_type="exact" if entity_path else "substring",
                    )
                )

        if min_confidence == "proximity_high":
            # The explicit tier always clears the default floor.
            results = [
                r for r in results if r["confidence"] in ("exact", "proximity_high")
            ]

        # Newest-first, then cap.
        results.sort(key=lambda r: r["timestamp"], reverse=True)
        return results[:limit]

    def get_decision_status(self, entity_path: str) -> dict:
        """Return the derived decision status and full trail for an entity.

        The read-side companion of :meth:`log_supersede` (v0.3.9.1). Walks
        the entity's timeline (exact path + dotted-prefix, same convention as
        every other read) and derives:

          - ``status`` — ``"active"`` / ``"reverted"`` / ``"reopened"`` /
            ``"no_history"``, from the latest event (see
            :func:`_derive_path_status`).
          - ``status_line`` — a one-line, templated, deterministic summary
            suitable for printing verbatim. Explicit ``reject`` events read
            "rejected" here; the machine ``status`` and trail ``phase`` keep
            the existing "reverted" negative-verdict bucket. No LLM call.
          - ``trail`` — the events oldest-first, each annotated with a
            ``phase`` key (``tried`` / ``reverted`` / ``reopened``) and a
            derived ``superseded_by`` id (``""`` when nothing links it), so
            the tried → reverted → re-opened arc is readable in one pass.

        Every key is always present; ``trail`` is ``[]`` and ``status_line``
        still populated when the entity has no history.
        """
        canonical = canonicalize_entity_path(entity_path)
        prefix = f"{_escape_like(canonical)}.%"
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM events
                WHERE entity_path = ? OR entity_path LIKE ? ESCAPE '\\'
                ORDER BY timestamp ASC
                """,
                (canonical, prefix),
            ).fetchall()

        trail = [_coalesce_event_nullables(dict(r)) for r in rows]
        superseded: dict[str, str] = {
            e["supersedes"]: e["id"] for e in trail if e["supersedes"]
        }
        for e in trail:
            e["phase"] = _trail_phase(e["change_type"])
            e["superseded_by"] = superseded.get(e["id"], "")

        status = _derive_path_status(trail)
        if status == "no_history":
            status_line = f"no history recorded for '{canonical}'"
        else:
            latest = trail[-1]
            when = latest["timestamp"][:10]
            why = (latest["reasoning"] or "").strip()
            why_part = f": {why}" if why else ""
            if latest["change_type"] == "reject":
                status_line = f"rejected (on {when}){why_part}"
            elif status == "reverted":
                status_line = f"reverted ({latest['change_type']} on {when}){why_part}"
            elif status == "reopened":
                status_line = f"re-opened (superseded on {when}){why_part}"
            else:
                status_line = f"active (last {latest['change_type']} on {when})"

        return {
            "entity_path": canonical,
            "status": status,
            "status_line": status_line,
            "trail": trail,
        }

    @staticmethod
    def _entity_changed_after(
        conn: sqlite3.Connection,
        entity_path: str,
        after_timestamp: str,
        *,
        exclude_id: str = "",
    ) -> bool:
        """True if ``entity_path`` has an event after ``after_timestamp``.

        The log-derived probe behind ``expires_when``'s
        ``entity:PATH:changes`` pattern (v0.3.11): exact path or dotted
        prefix, same convention as every other read, over stored canonical
        timestamps (fixed-width, so the text comparison is chronological).
        ``exclude_id`` keeps the decision event itself from firing its own
        condition.
        """
        canonical = canonicalize_entity_path(entity_path)
        prefix = f"{_escape_like(canonical)}.%"
        row = conn.execute(
            """
            SELECT 1 FROM events
            WHERE (entity_path = ? OR entity_path LIKE ? ESCAPE '\\')
              AND timestamp > ? AND id != ?
            LIMIT 1
            """,
            (canonical, prefix, after_timestamp, exclude_id),
        ).fetchone()
        return row is not None

    def get_stale_decisions(
        self,
        *,
        now: str = "",
        entity_path: str = "",
        project: str = "",
        agent: str = "",
        limit: int = 20,
    ) -> list[dict]:
        """Return decisions due for a revisit — by date, or by stale-condition match.

        Storage layer for the ``stale_decisions`` surface. Three independent
        surfacing rules, each purely derived and LLM-free:

        **1. Date-based (v0.3.8) — flag ``"revisit_due"``.** A candidate is
        any event carrying a non-empty ``revisit_after`` whose resolved due
        date (see :func:`selvedge.timeutil.resolve_revisit_due`) is at or
        before ``now`` (defaults to the current UTC time). Pure age does NOT
        surface — a due decision is returned only with an additional
        active-use signal, one of:

          - ``queried`` — a ``blame`` / ``diff`` / ``prior_attempts`` tool-call
            on the entity (exact or dotted-prefix, either direction) recorded
            at or after the decision was logged; or
          - ``changeset_activity`` — the decision carries a ``changeset_id`` and
            a *later* sibling event shares it (the feature kept moving).

        **2. Condition-based (v0.3.9.1) — flag ``"review_suggested"``.** A
        candidate is any event carrying a non-empty ``stale_when`` (the
        evidence that would invalidate the verdict, e.g. "payment provider
        changed"). It surfaces when a *later* change event's text
        (entity_path + reasoning + diff) shares at least
        ``_STALE_WHEN_MIN_OVERLAP`` meaningful keywords with the condition —
        dumb, deterministic keyword overlap, precision over recall. The
        signal is ``stale_when_match``. **Surfacing only** — nothing is
        un-retired automatically; a human (or agent) follows up with
        ``supersede`` if the condition really has been triggered.

        **3. Expiry-based (v0.3.11) — flag ``"expired"`` /
        ``"manual_review"``.** A candidate is any event carrying a non-empty
        ``expires_when`` (the closed grammar in
        :mod:`selvedge.expires_when`). The condition is evaluated from local
        state only: ``date:`` against ``now``, ``entity:PATH:changes``
        against the event log (a later event on that path, exact or dotted
        prefix), ``library:NAME>=VERSION`` against installed dist metadata.
        A fired condition surfaces as ``flag="expired"`` with the pattern
        kind that fired in ``expired_pattern``. A ``library:`` condition
        whose dependency isn't locally observable surfaces as
        ``flag="manual_review"`` — presented for a human rather than
        guessed at. ``manual:LABEL`` never auto-fires and never
        auto-surfaces. Surfacing only, same as rule 2.

        Filterable by ``entity_path`` (exact + ``.`` prefix), ``project``,
        and ``agent``.

        **Superseded events are excluded.** A candidate ``E`` is skipped
        when a later ``supersede`` re-opens it — explicit
        (``supersedes == E.id``) or the issue #30 auto-link (an id-less
        supersede re-opens at most the latest prior removal on that path).
        A same-path sibling the supersede did not target still surfaces.
        Expired-but-not-superseded still surfaces: closing the loop takes
        an explicit ``supersede``.

        Each result is the event dict (NULL columns coalesced to ``""``) plus
        ten always-present keys: ``flag`` (``expired`` / ``revisit_due`` /
        ``review_suggested`` / ``manual_review`` — that precedence when
        several rules fire), ``revisit_due`` (canonical UTC ISO, ``""`` for
        condition-only rows), ``days_overdue`` (int, ``0`` on the due day or
        for condition-only rows), ``active_use_signals`` (list of signal
        names), ``matched_terms`` (the overlapping keywords, ``[]`` when no
        condition matched), ``matched_event_id`` (the most recent matching
        event, ``""`` when none), ``expires_status`` (``""`` when the row
        carries no ``expires_when``, else ``expired`` / ``pending`` /
        ``manual_review``), ``expired_pattern`` (the grammar kind that fired
        — ``date`` / ``entity`` / ``library`` — else ``""``),
        ``expires_detail`` (the evaluator's one-line explanation, ``""``
        when not evaluated), and ``stale_reason`` (a one-line human-readable
        summary). Date-due rows first (most overdue leading), then
        condition matches by decision time; capped at ``limit``.
        """
        now_dt = (
            _parse_iso(normalize_timestamp(now)) if now else datetime.now(timezone.utc)
        )

        clauses = [
            "((revisit_after IS NOT NULL AND revisit_after != '') "
            "OR (stale_when IS NOT NULL AND stale_when != '') "
            "OR (expires_when IS NOT NULL AND expires_when != ''))"
        ]
        params: list = []
        if entity_path:
            canonical = canonicalize_entity_path(entity_path)
            clauses.append("(entity_path = ? OR entity_path LIKE ? ESCAPE '\\')")
            params.extend([canonical, f"{_escape_like(canonical)}.%"])
        if project:
            clauses.append("project = ?")
            params.append(project)
        if agent:
            clauses.append("agent = ?")
            params.append(agent)
        where = " AND ".join(clauses)

        results: list[dict] = []
        with self._session() as conn:
            candidates = conn.execute(
                f"SELECT * FROM events WHERE {where} ORDER BY timestamp ASC",
                params,
            ).fetchall()
            if not candidates:
                return []

            # Events a later supersede re-opens — explicit id-link or the
            # issue #30 auto-link (id-less → latest prior removal on that
            # path). Fetched once so the per-candidate loop stays a set
            # membership test. Same rule as log_supersede / prior_attempts;
            # not a path+time filter, which would drop untargeted siblings.
            supersede_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, entity_path, timestamp, supersedes "
                    "FROM events WHERE change_type = 'supersede'"
                ).fetchall()
            ]
            reopened_ids: set[str] = set()
            if supersede_rows:
                removal_placeholders = ",".join("?" for _ in _REMOVAL_CHANGE_TYPES)
                removal_rows = [
                    dict(r)
                    for r in conn.execute(
                        f"SELECT id, entity_path, timestamp FROM events "
                        f"WHERE change_type IN ({removal_placeholders})",
                        tuple(sorted(_REMOVAL_CHANGE_TYPES)),
                    ).fetchall()
                ]
                reopened_ids = _reopened_event_ids(supersede_rows, removal_rows)

            # Active-use telemetry, fetched once: all entity-scoped read-tool
            # calls. Small in practice; matched in Python so the dotted-prefix
            # logic isn't tangled up in LIKE-escaping both directions.
            placeholders = ",".join("?" for _ in _ACTIVE_USE_TOOLS)
            tool_rows = conn.execute(
                f"SELECT entity_path, timestamp FROM tool_calls "
                f"WHERE tool_name IN ({placeholders}) AND entity_path != '' AND success = 1",
                tuple(sorted(_ACTIVE_USE_TOOLS)),
            ).fetchall()
            # Pre-parse tool-call timestamps to aware datetimes so the
            # at-or-after comparison is chronological, not lexicographic —
            # mixed-precision strings ('...00Z' vs '...00.5Z') would sort
            # wrong ('.' < 'Z'). Same posture as get_prior_attempts. The
            # tool_calls table stores the RAW agent-supplied path (unlike the
            # events table, which canonicalizes on write), so canonicalize it
            # here too — otherwise a query of './users.email' would never match
            # the canonical 'users.email' decision and the signal would be lost.
            # Bad rows are skipped rather than crashing the query.
            tool_calls: list[tuple[str, datetime]] = []
            for r in tool_rows:
                try:
                    tool_calls.append(
                        (canonicalize_entity_path(r["entity_path"]), _parse_iso(r["timestamp"]))
                    )
                except (ValueError, TypeError):
                    continue

            # Recent events, fetched once for the stale_when keyword scan.
            # Newest-first and bounded — only recent changes can plausibly
            # represent "the world changed since this decision".
            has_stale_when = any(r["stale_when"] for r in candidates)
            recent_events: list[dict] = []
            if has_stale_when:
                recent_events = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT id, timestamp, entity_path, reasoning, diff "
                        "FROM events ORDER BY timestamp DESC LIMIT ?",
                        (_STALE_WHEN_SCAN_LIMIT,),
                    ).fetchall()
                ]

            for row in candidates:
                ev = dict(row)
                ev_ts = _parse_iso(ev["timestamp"])
                if ev["id"] in reopened_ids:
                    continue  # later supersede re-opened this verdict

                # Rule 1: revisit date passed + active use.
                due_dt = None
                signals: list[str] = []
                if ev["revisit_after"]:
                    try:
                        due = resolve_revisit_due(ev["timestamp"], ev["revisit_after"])
                    except ValueError:
                        due = None  # unparseable — skip the date rule, not the row
                    if due is not None and due <= now_dt:
                        # Signal 1: the entity was queried at/after the decision.
                        if any(
                            tc_dt >= ev_ts and _paths_related(tc_path, ev["entity_path"])
                            for tc_path, tc_dt in tool_calls
                        ):
                            signals.append("queried")
                        # Signal 2: a later sibling shares the decision's changeset.
                        if ev.get("changeset_id"):
                            sibling = conn.execute(
                                "SELECT 1 FROM events WHERE changeset_id = ? "
                                "AND timestamp > ? AND id != ? LIMIT 1",
                                (ev["changeset_id"], ev["timestamp"], ev["id"]),
                            ).fetchone()
                            if sibling is not None:
                                signals.append("changeset_activity")
                        if signals:
                            due_dt = due
                        # else: pure age — active-use weighting drops the rule

                # Rule 2: a later change event matches the stale_when condition.
                matched_terms: list[str] = []
                matched_event_id = ""
                if ev["stale_when"]:
                    condition_tokens = _keyword_tokens(ev["stale_when"])
                    for cand in recent_events:  # newest first
                        if cand["id"] == ev["id"]:
                            continue
                        if _parse_iso(cand["timestamp"]) <= ev_ts:
                            continue
                        overlap = condition_tokens & _keyword_tokens(
                            f"{cand['entity_path']} {cand['reasoning']} {cand['diff']}"
                        )
                        if len(overlap) >= _STALE_WHEN_MIN_OVERLAP:
                            matched_terms = sorted(overlap)
                            matched_event_id = cand["id"]
                            signals.append("stale_when_match")
                            break

                # Rule 3 (v0.3.11): evaluate the expires_when condition from
                # local state. `manual:` never auto-fires; an unobservable
                # `library:` presents as manual review rather than a guess.
                expires_status = ""
                expired_pattern = ""
                expires_detail = ""
                if ev["expires_when"]:
                    try:
                        evaluation = evaluate_expires_when(
                            ev["expires_when"],
                            decision_timestamp=ev["timestamp"],
                            now=now_dt,
                            entity_changed_after=functools.partial(
                                self._entity_changed_after,
                                conn,
                                exclude_id=ev["id"],
                            ),
                        )
                    except ValueError:
                        # A value written around the validator (raw INSERT /
                        # pre-grammar row) — skip the rule, not the row.
                        evaluation = None
                    if evaluation is not None:
                        expires_status = evaluation.status
                        expires_detail = evaluation.detail
                        if evaluation.status == "expired":
                            expired_pattern = evaluation.kind
                            signals.append("expires_when_fired")
                        elif (
                            evaluation.status == "manual_review"
                            and evaluation.kind == "library"
                        ):
                            signals.append("expires_manual_review")

                expires_fired = "expires_when_fired" in signals
                expires_manual = "expires_manual_review" in signals
                if (
                    due_dt is None
                    and not matched_event_id
                    and not expires_fired
                    and not expires_manual
                ):
                    continue  # no rule fired

                annotated = {k: ("" if v is None else v) for k, v in ev.items()}
                if expires_fired:
                    annotated["flag"] = "expired"
                elif due_dt is not None:
                    annotated["flag"] = "revisit_due"
                elif matched_event_id:
                    annotated["flag"] = "review_suggested"
                else:
                    annotated["flag"] = "manual_review"
                annotated["revisit_due"] = (
                    normalize_timestamp(due_dt.isoformat()) if due_dt is not None else ""
                )
                annotated["days_overdue"] = (
                    max(0, (now_dt - due_dt).days) if due_dt is not None else 0
                )
                annotated["active_use_signals"] = signals
                annotated["matched_terms"] = matched_terms
                annotated["matched_event_id"] = matched_event_id
                annotated["expires_status"] = expires_status
                annotated["expired_pattern"] = expired_pattern
                annotated["expires_detail"] = expires_detail
                annotated["stale_reason"] = _stale_reason_text(
                    signals,
                    matched_terms=matched_terms,
                    expires_detail=expires_detail,
                )
                results.append(annotated)

        # Date-due rows first (most overdue leading), then condition-only
        # matches ordered by decision time. Deterministic, then cap.
        results.sort(
            key=lambda r: (r["revisit_due"] == "", r["revisit_due"] or r["timestamp"])
        )
        return results[:limit]

    def summarize(
        self, *, since: str = "", project: str = "", top_n: int = 10
    ) -> dict:
        """Return aggregate activity counts for ``selvedge.aggregates.summary()``.

        Pure read. Powers the schema-versioned digest dataclass that v0.3.9's
        ``selvedge audit`` / ``digest`` will consume. Returns the total event
        count, the distinct changesets and agents touched in the window, and
        the top entities by event count (capped at ``top_n``).
        """
        clauses = ["1=1"]
        params: list = []
        if since:
            clauses.append("timestamp >= ?")
            params.append(since)
        if project:
            clauses.append("project = ?")
            params.append(project)
        where = " AND ".join(clauses)
        with self._session() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) FROM events WHERE {where}", params
            ).fetchone()[0]
            changesets = [
                r[0]
                for r in conn.execute(
                    f"SELECT DISTINCT changeset_id FROM events WHERE {where} "
                    "AND changeset_id != '' ORDER BY changeset_id",
                    params,
                ).fetchall()
            ]
            agents = [
                r[0]
                for r in conn.execute(
                    f"SELECT DISTINCT agent FROM events WHERE {where} "
                    "AND agent != '' ORDER BY agent",
                    params,
                ).fetchall()
            ]
            top_entities = [
                {"entity_path": r["entity_path"], "event_count": r["cnt"]}
                for r in conn.execute(
                    f"SELECT entity_path, COUNT(*) AS cnt FROM events WHERE {where} "
                    "GROUP BY entity_path ORDER BY cnt DESC, entity_path ASC LIMIT ?",
                    [*params, top_n],
                ).fetchall()
            ]
        return {
            "total_events": total,
            "changesets": changesets,
            "agents": agents,
            "top_entities": top_entities,
        }

    # ------------------------------------------------------------------
    # Read — tool call telemetry
    # ------------------------------------------------------------------

    def get_tool_stats(self, since: str = "") -> dict:
        """
        Return tool call statistics for coverage analysis.

        Returns a dict with:
          - by_tool:              call count per tool name
          - by_agent:             {agent_name: {"total": int, "log_change": int,
                                                "ratio": float}}, sorted by
                                  total calls desc. Catches under-instrumented
                                  agents — e.g. claude-code is logging changes
                                  but cursor is only querying history.
          - total_calls:          total MCP tool invocations recorded
          - log_change_calls:     how many of those were log_change
          - log_change_ratio:     log_change / total (0.0–1.0)
          - missing_reasoning:    count of log_change events in the same window
                                  whose reasoning fails the quality validator
                                  (empty, too short, or generic placeholder).
                                  An agent that ignores the warnings shows up
                                  here.
          - recent:               10 most recent tool call records
        """
        clause = "WHERE timestamp >= ?" if since else ""
        params: list = [since] if since else []

        with self._session() as conn:
            rows = conn.execute(
                f"SELECT tool_name, COUNT(*) as cnt FROM tool_calls {clause} "
                "GROUP BY tool_name ORDER BY cnt DESC",
                params,
            ).fetchall()
            by_tool = {r["tool_name"]: r["cnt"] for r in rows}

            recent_rows = conn.execute(
                f"SELECT timestamp, tool_name, entity_path, success, error_msg, agent "
                f"FROM tool_calls {clause} ORDER BY timestamp DESC LIMIT 10",
                params,
            ).fetchall()
            recent = [dict(r) for r in recent_rows]

            # Per-agent breakdown: total calls and log_change calls.
            # Agents are reported under the literal string they passed —
            # empty agent rolls up into "(unknown)" so the breakdown
            # always sums to total_calls without surprises.
            agent_rows = conn.execute(
                f"SELECT agent, tool_name, COUNT(*) as cnt FROM tool_calls "
                f"{clause} GROUP BY agent, tool_name",
                params,
            ).fetchall()

            # Missing-reasoning count: scan log_change events in the same
            # window through the validator, tally the ones that fail.
            # Doing this at query time (rather than persisting a flag at
            # insert time) means the count works retroactively for events
            # logged before the v0.3.1 validator regex was fixed.
            reasoning_clause = "WHERE timestamp >= ?" if since else ""
            reasoning_rows = conn.execute(
                f"SELECT reasoning FROM events {reasoning_clause}",
                params,
            ).fetchall()

        # Aggregate per-agent.
        from .validation import check_reasoning_quality

        per_agent: dict[str, dict[str, float]] = {}
        for r in agent_rows:
            agent_name = r["agent"] or "(unknown)"
            entry = per_agent.setdefault(
                agent_name, {"total": 0, "log_change": 0, "ratio": 0.0}
            )
            entry["total"] = int(entry["total"]) + int(r["cnt"])
            if r["tool_name"] == "log_change":
                entry["log_change"] = int(entry["log_change"]) + int(r["cnt"])
        for entry in per_agent.values():
            t = int(entry["total"])
            entry["ratio"] = (
                round(int(entry["log_change"]) / t, 3) if t > 0 else 0.0
            )
        # Sort by total desc for stable, useful display order.
        by_agent = dict(
            sorted(per_agent.items(), key=lambda kv: int(kv[1]["total"]), reverse=True)
        )

        missing_reasoning = sum(
            1 for r in reasoning_rows if check_reasoning_quality(r["reasoning"] or "")
        )

        total = sum(by_tool.values())
        log_calls = by_tool.get("log_change", 0)

        return {
            "by_tool": by_tool,
            "by_agent": by_agent,
            "total_calls": total,
            "log_change_calls": log_calls,
            "log_change_ratio": round(log_calls / total, 3) if total > 0 else 0.0,
            "missing_reasoning": missing_reasoning,
            "recent": recent,
        }
