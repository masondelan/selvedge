"""Differential tests for the indexed dense-path prior-attempt walk.

Reference: the pre-optimization storage walk from 1c45409dfdcb.
Keep it deliberately simple and independent of the indexed lookup.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

import pytest

from selvedge import storage as storage_module
from selvedge.storage import (
    _EXPLICIT_VERDICT_CHANGE_TYPES,
    _REMOVAL_CHANGE_TYPES,
    SelvedgeStorage,
    _derive_path_status,
    _escape_like,
    _idless_supersede_target_id,
    _parse_iso,
    canonicalize_entity_path,
)


def _reference_prior_attempts(
    self,
    *,
    entity_path="",
    query="",
    min_confidence="proximity_high",
    window_minutes=10080,
    limit=20,
):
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
            linked = _idless_supersede_target_id(removals, s["timestamp"])
            if linked:
                idless_targets[s["id"]] = linked

        def _superseding_of(
            closed: dict,
            supersede_events: list[dict] = supersede_events,
            idless_targets: dict[str, str] = idless_targets,
        ) -> dict | None:
            """The supersede that re-opens ``closed``, or None.

            An explicit id-link only re-opens ITS removal; an id-less
            supersede only re-opens the one removal it resolves to.
            """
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
            closing = next(
                (
                    rm
                    for rm in removals
                    if _parse_iso(rm["timestamp"]) >= attempt_ts
                ),
                None,
            )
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


def _insert(storage, rows):
    # Raw rows intentionally exercise historical stores, including lexical
    # timestamp ordering and links that the current validated writer rejects.
    with storage._session() as conn:
        conn.executemany(
            "INSERT INTO events (id, timestamp, entity_path, change_type, reasoning, "
            "diff, supersedes) VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )


def _timestamp(minutes):
    dt = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=minutes)
    return dt.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _history(path, rng, n=144):
    rows = []
    removal_ids = []
    for i in range(n):
        event_id = f"{path}-{i}"
        if i % 3 == 0:
            kind = rng.choice(["reject", "revert", "remove", "delete", "index_remove"])
            removal_ids.append(event_id)
        else:
            kind = rng.choice(["add", "modify", "supersede", "supersede"])
        target = ""
        if kind == "supersede":
            target = rng.choice(["", None, "dangling", *removal_ids])
        # Repeated physical timestamps exercise first/last tie selection.
        stamp = _timestamp((i // rng.choice([1, 2, 3])) * rng.choice([1, 10, 60]))
        rows.append((event_id, stamp, path, kind, f"reason {i}", "same facts", target))
    return rows


def _assert_parity(storage, **kwargs):
    assert storage.get_prior_attempts(**kwargs) == _reference_prior_attempts(storage, **kwargs)


def test_500_generated_dense_histories_preserve_full_rows(tmp_path, monkeypatch):
    storage = SelvedgeStorage(tmp_path / "indexed.db")
    rng = random.Random(1729)
    rows = []
    for i in range(500):
        rows.extend(_history(f"sample_{i}", rng))
    _insert(storage, rows)
    # Exactly 48 removals and 96 attempts per path: 4608 exceeds the
    # conservative threshold. Verify that all generated queries use indexing,
    # rather than accidentally comparing two copies of the old walk.
    calls = 0
    bisect = storage_module.bisect_left

    def counted(keys, value):
        nonlocal calls
        calls += 1
        return bisect(keys, value)

    monkeypatch.setattr(storage_module, "bisect_left", counted)
    for i in range(500):
        _assert_parity(
            storage,
            entity_path=f"sample_{i}",
            limit=rng.choice([1, 20, 1000]),
            min_confidence=rng.choice(["proximity_high", "proximity_low"]),
            window_minutes=rng.choice([1, 10, 10080]),
        )
    assert calls == 500 * 96


@pytest.mark.parametrize("size", [100, 1000, 10000])
def test_dense_paths_keep_prefix_query_and_limit(tmp_path, size):
    storage = SelvedgeStorage(tmp_path / "dense.db")
    rng = random.Random(31415)
    rows = _history("parent.child", rng, size)
    rows.extend(_history("parent.sibling", rng))
    rows.extend(_history("parent_other", rng))
    _insert(storage, rows)
    _assert_parity(storage, entity_path="parent", min_confidence="proximity_low", limit=41)
    # Description mode selects complete paths, not just matching rows.
    _assert_parity(storage, query="same facts", min_confidence="proximity_high", limit=31)


def test_mixed_offset_and_precision_preserve_sql_order(tmp_path):
    storage = SelvedgeStorage(tmp_path / "offsets.db")
    rows = _history("legacy", random.Random(8), 144)
    rows[0] = ("first", "2026-01-01T00:00:00-08:00", "legacy", "reject", "first", "", "")
    rows[3] = ("second", "2026-01-01T00:01:00+02:00", "legacy", "reject", "second", "", "")
    rows[6] = ("third", "2026-01-01T00:02:00Z", "legacy", "revert", "third", "", "")
    _insert(storage, rows)
    _assert_parity(storage, entity_path="legacy", min_confidence="proximity_low", limit=1000)


def test_malformed_unreached_tail_keeps_legacy_success(tmp_path):
    storage = SelvedgeStorage(tmp_path / "tail.db")
    rows = [
        (f"a{i}", _timestamp(i), "x", "add", "attempt", "", "")
        for i in range(65)
    ]
    rows.extend(
        (f"r{i}", _timestamp(100 + i), "x", "remove", "removed", "", "")
        for i in range(65)
    )
    rows.append(("bad", "zzz", "x", "reject", "unreached malformed tail", "", ""))
    _insert(storage, rows)
    _assert_parity(storage, entity_path="x", min_confidence="proximity_low", limit=1000)


def test_malformed_tail_reached_by_idless_supersede_still_errors(tmp_path):
    storage = SelvedgeStorage(tmp_path / "bad.db")
    rows = _history("x", random.Random(10))
    rows.extend([
        ("bad", "zzz", "x", "reject", "malformed", "", ""),
        ("idless", _timestamp(10000), "x", "supersede", "idless", "", ""),
    ])
    _insert(storage, rows)
    with pytest.raises(ValueError) as earlier:
        _reference_prior_attempts(storage, entity_path="x")
    with pytest.raises(ValueError) as indexed:
        storage.get_prior_attempts(entity_path="x")
    assert str(indexed.value) == str(earlier.value)


def test_empty_removal_id_fallback(tmp_path):
    storage = SelvedgeStorage(tmp_path / "empty.db")
    rows = _history("x", random.Random(3))
    rows[0] = ("", _timestamp(10000), "x", "reject", "empty id", "", "")
    _insert(storage, rows)
    _assert_parity(storage, entity_path="x", min_confidence="proximity_low", limit=1000)


def test_dense_parse_count_is_subquadratic(tmp_path, monkeypatch):
    storage = SelvedgeStorage(tmp_path / "parse-count.db")
    _insert(storage, _history("x", random.Random(41), 1000))
    calls = 0
    parse = storage_module._parse_iso

    def counted(ts):
        nonlocal calls
        calls += 1
        return parse(ts)

    # The reference has a local imported parser and also invokes the original
    # id-less helper, which reads the module global. Count both surfaces.
    monkeypatch.setattr(storage_module, "_parse_iso", counted)
    monkeypatch.setitem(globals(), "_parse_iso", counted)
    expected = _reference_prior_attempts(storage, entity_path="x", limit=1000)
    baseline_calls = calls
    calls = 0
    actual = storage.get_prior_attempts(entity_path="x", limit=1000)
    assert actual == expected
    assert calls * 20 < baseline_calls

def test_legacy_naive_and_aware_timestamp_order(tmp_path):
    storage = SelvedgeStorage(tmp_path / "naive-aware.db")
    rows = _history("legacy", random.Random(101), 144)
    rows[0] = ("rm-naive", "2026-01-01T00:00:00", "legacy", "reject", "naive", "", "")
    rows[3] = (
        "rm-aware", "2026-01-01T00:01:00+02:00", "legacy", "reject", "aware", "", "",
    )
    rows[6] = ("rm-z", "2026-01-01T00:02:00Z", "legacy", "revert", "UTC", "", "")
    rows[1] = ("a-naive", "2026-01-01T00:00:00.000000", "legacy", "add", "try", "", "")
    _insert(storage, rows)
    _assert_parity(storage, entity_path="legacy", min_confidence="proximity_low", limit=1000)


def test_duplicate_null_legacy_removal_ids_preserve_fallback(tmp_path):
    storage = SelvedgeStorage(tmp_path / "null-ids.db")
    rows = _history("legacy", random.Random(202), 144)
    # SQLite's rowid table permits multiple NULL values in a TEXT PRIMARY KEY.
    # The original idless lookup's absent dict value can match a NULL id.
    rows[0] = (None, _timestamp(10000), "legacy", "reject", "null one", "", None)
    rows[3] = (None, _timestamp(10001), "legacy", "revert", "null two", "", "")
    _insert(storage, rows)
    with storage._session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM events WHERE id IS NULL").fetchone()[0] == 2
    _assert_parity(storage, entity_path="legacy", min_confidence="proximity_low", limit=1000)

@pytest.mark.parametrize(("removals", "attempts", "expected_bisect_calls"), [
    (63, 65, 0),
    (64, 64, 64),
])
def test_dense_index_boundary(tmp_path, monkeypatch, removals, attempts, expected_bisect_calls):
    storage = SelvedgeStorage(tmp_path / "cutoff.db")
    rows = [
        (f"a{i}", _timestamp(i), "cutoff", "add", "attempt", "", "")
        for i in range(attempts)
    ]
    rows.extend(
        (f"r{i}", _timestamp(100 + i), "cutoff", "reject", "rejected", "", "")
        for i in range(removals)
    )
    _insert(storage, rows)
    called = 0
    bisect = storage_module.bisect_left

    def counted(keys, value):
        nonlocal called
        called += 1
        return bisect(keys, value)

    monkeypatch.setattr(storage_module, "bisect_left", counted)
    _assert_parity(storage, entity_path="cutoff", min_confidence="proximity_low", limit=1000)
    assert called == expected_bisect_calls
