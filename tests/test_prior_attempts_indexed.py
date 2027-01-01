"""Differential tests for the prior-attempt walk.

Reference: a brute-force reading of docs/design/verdict-attribution.md. It is
deliberately quadratic and shares no code with selvedge.attribution.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

import pytest

from selvedge import storage as storage_module
from selvedge.storage import (
    SelvedgeStorage,
    _escape_like,
    _parse_iso,
    canonicalize_entity_path,
)

_TEARDOWN = ("remove", "delete", "index_remove", "revert")
_NEGATIVE = (*_TEARDOWN, "reject")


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
        everything = [dict(r) for r in conn.execute("SELECT rowid AS seq, * FROM events")]
        if entity_path:
            canonical = canonicalize_entity_path(entity_path)
            paths = {r[0] for r in conn.execute(
                "SELECT entity_path FROM events WHERE entity_path = ? "
                "OR entity_path LIKE ? ESCAPE '\\'",
                (canonical, f"{_escape_like(canonical)}.%"),
            )}
        else:
            needle = query[: self._MAX_QUERY_CHARS].lower()
            paths = {
                e["entity_path"] for e in everything
                if any(needle in e[f].lower() for f in ("entity_path", "diff", "reasoning"))
            }

    results = []
    for path in sorted(paths):
        events = [e for e in everything if e["entity_path"] == path]
        events.sort(key=lambda e: (e["timestamp"], e["seq"]))
        try:
            events.sort(key=lambda e: (_parse_iso(e["timestamp"]), e["seq"]))
        except ValueError:
            pass  # stored order stands when a time cannot be read

        def may_link(s, t):
            return not (s["project"] and t["project"] and s["project"] != t["project"])

        def target_of(s, events=events):
            at = events.index(s)
            if s["supersedes"]:
                named = [t for t in events if t["id"] == s["supersedes"]]
                return named[0]["id"] if named and may_link(s, named[0]) else None
            earlier = [
                t for t in events[:at]
                if t["change_type"] in _NEGATIVE
                and t["project"] == s["project"] and t["seq"] < s["seq"]
            ]
            return earlier[-1]["id"] if earlier else None

        targets = [(target_of(s), s) for s in events if s["change_type"] == "supersede"]

        def reopener(t, targets=targets):
            naming = [s for named, s in targets if t["id"] and named == t["id"]]
            by_name = sorted((s for s in naming if s["supersedes"]), key=lambda s: s["seq"])
            return next(iter(by_name or naming), None)

        def status(project, events=events, targets=targets):
            ids = {e["id"] for e in events}
            own = [e for e in events if e["project"] == project]
            lively = [i for i, e in enumerate(own)
                      if e["change_type"] not in (*_NEGATIVE, "supersede")]
            last_live = lively[-1] if lively else -1
            negative = [(i, e) for i, e in enumerate(own) if e["change_type"] in _NEGATIVE]
            if any(
                reopener(e) is None and (e["change_type"] == "reject" or i > last_live)
                for i, e in negative
            ):
                return "reverted"
            markers = [
                e for e in own[last_live + 1:]
                if e["change_type"] == "supersede"
                and not (e["supersedes"] in ids and (None, e) in targets)
            ]
            if markers or any(i > last_live for i, _ in negative):
                return "reopened"
            return "active" if lively else "no_history"

        def names(s, t):
            return s["change_type"] == "supersede" and (
                s["supersedes"] == t["id"] or reopener(t) is s
            )

        def next_teardown(e, same, events=events):
            return next(
                (
                    t for t in events[events.index(e):]
                    if t["change_type"] in _TEARDOWN
                    and (t["project"] == e["project"]) is same
                    and may_link(t, e)
                ),
                None,
            )

        statuses = {p: status(p) for p in {e["project"] for e in events}}
        for e in events:
            kind = e["change_type"]
            if kind in ("reject", "revert"):
                cause, outcome, confidence = e, kind + ("ed"), "exact"
            elif kind in _NEGATIVE:
                continue
            else:
                cause = next_teardown(e, True)
                if cause is not None and names(e, cause):
                    cause = None
                sure = cause is not None
                cause = cause or next_teardown(e, False)
                outcome = "reverted" if cause else "active"
                if sure and cause["change_type"] == "revert":
                    rivals = [
                        o for o in events
                        if o["change_type"] not in _NEGATIVE and o["project"] == e["project"]
                        and next_teardown(o, True) is cause and not names(o, cause)
                    ]
                    sure = len(rivals) == 1
                try:
                    sure = sure and (
                        _parse_iso(cause["timestamp"]) - _parse_iso(e["timestamp"])
                        <= timedelta(minutes=window_minutes)
                    )
                except ValueError:
                    sure = False
                confidence = "proximity_high" if sure else "proximity_low"
            by = reopener(cause) if cause else None
            row = {k: v for k, v in e.items() if k != "seq"}
            results.append((e["timestamp"], e["seq"], self._annotate_attempt(
                row,
                outcome="reopened" if by else outcome,
                confidence=confidence,
                outcome_reasoning=cause["reasoning"] if cause else "",
                superseding=by,
                path_status=statuses[e["project"]],
                match_type="exact" if entity_path else "substring",
            )))

    results.sort(key=lambda r: r[:2], reverse=True)
    rows = [r for _, _, r in results]
    if min_confidence == "proximity_high":
        rows = [r for r in rows if r["confidence"] != "proximity_low"]
    return rows[:limit]


def _insert(storage, rows):
    # Raw rows intentionally exercise historical stores, including lexical
    # timestamp ordering and links that the current validated writer rejects.
    with storage._session() as conn:
        conn.executemany(
            "INSERT INTO events (id, timestamp, entity_path, change_type, reasoning, "
            "diff, supersedes, project) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(*row, "")[:8] for row in rows],
        )


def _timestamp(minutes):
    dt = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=minutes)
    return dt.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _history(path, rng, n=144, projects=("",)):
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
        rows.append((event_id, stamp, path, kind, f"reason {i}", "same facts", target,
                     rng.choice(projects)))
    return rows


def _assert_parity(storage, **kwargs):
    assert storage.get_prior_attempts(**kwargs) == _reference_prior_attempts(storage, **kwargs)


@pytest.mark.parametrize("projects", [
    ("",), ("alpha", "beta"), ("", "alpha"), ("", "alpha", "beta"),
])
def test_generated_histories_match_the_reference(tmp_path, projects):
    """Dates and write order disagree often here, and links cross projects."""
    storage = SelvedgeStorage(tmp_path / "generated.db")
    rng = random.Random(1729)
    rows = []
    for i in range(125):
        rows.extend(_history(f"sample_{i}", rng, rng.choice([3, 9, 27]), projects))
    _insert(storage, rows)
    for i in range(125):
        for low in ("proximity_high", "proximity_low"):
            _assert_parity(
                storage,
                entity_path=f"sample_{i}",
                limit=1000,
                min_confidence=low,
                window_minutes=rng.choice([1, 10, 10080]),
            )


def test_other_projects_never_change_a_projects_rows(tmp_path):
    """Isolation stated directly: take beta's events away, alpha reads the same."""
    rng = random.Random(7)
    for i in range(60):
        rows = _history("x", rng, rng.choice([6, 15, 30]), ("alpha", "beta"))
        both = SelvedgeStorage(tmp_path / f"both{i}.db")
        alone = SelvedgeStorage(tmp_path / f"alone{i}.db")
        _insert(both, rows)
        _insert(alone, [r for r in rows if r[7] == "alpha"])

        def alpha(storage):
            found = storage.get_prior_attempts(
                entity_path="x", min_confidence="proximity_low", limit=1000
            )
            # A stored link into beta is void; with beta gone it is dangling.
            # Both leave the verdicts alone, which is what matters here.
            return [
                {k: v for k, v in r.items() if k != "current_status"}
                for r in found if r["project"] == "alpha"
            ]

        assert alpha(both) == alpha(alone)


@pytest.mark.parametrize("size", [100, 1000])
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


def test_malformed_timestamp_degrades_instead_of_failing_the_read(tmp_path):
    """Contract change: one unreadable legacy time used to raise ValueError and
    hide the whole path. The stored order stands and nothing is high-confidence
    on the strength of a time nobody can read."""
    storage = SelvedgeStorage(tmp_path / "bad.db")
    rows = _history("x", random.Random(10))
    rows.extend([
        ("bad", "zzz", "x", "remove", "malformed", "", ""),
        ("idless", _timestamp(10000), "x", "supersede", "idless", "", ""),
    ])
    _insert(storage, rows)
    found = storage.get_prior_attempts(entity_path="x", min_confidence="proximity_low", limit=1000)
    assert len(found) > 100
    assert not [
        r for r in found
        if r["outcome_reasoning"] == "malformed" and r["confidence"] != "proximity_low"
    ]


def test_empty_removal_id_fallback(tmp_path):
    storage = SelvedgeStorage(tmp_path / "empty.db")
    rows = _history("x", random.Random(3))
    rows[0] = ("", _timestamp(10000), "x", "reject", "empty id", "", "")
    _insert(storage, rows)
    _assert_parity(storage, entity_path="x", min_confidence="proximity_low", limit=1000)


def test_dense_parse_count_is_linear(tmp_path, monkeypatch):
    storage = SelvedgeStorage(tmp_path / "parse-count.db")
    _insert(storage, _history("x", random.Random(41), 1000))
    calls = 0
    parse = storage_module._parse_iso

    def counted(ts):
        nonlocal calls
        calls += 1
        return parse(ts)

    monkeypatch.setattr(storage_module, "_parse_iso", counted)
    storage.get_prior_attempts(entity_path="x", limit=1000)
    assert calls <= 2 * 1000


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


def test_digest_agrees_with_the_full_timeline_and_reads_little(tmp_path, monkeypatch):
    """The digest reads only recent rows, so check it against reading them all."""
    storage = SelvedgeStorage(tmp_path / "digest.db")
    rng = random.Random(99)
    rows = []
    for i in range(200):
        rows.extend(_history(f"p{i}", rng, rng.choice([2, 5, 12]), ("", "alpha", "beta")))
    _insert(storage, rows)
    expected = set()
    for path, project in {(r[2], r[7]) for r in rows}:
        decision = storage.get_decision_status(path, project=project, exact=True)
        if decision["status"] == "reverted":
            expected.add(decision["event_id"])
    assert expected
    assert {r["id"] for r in storage.get_reverted_entities(limit=10_000)} == expected
    top = [r["timestamp"] for r in storage.get_reverted_entities(limit=7)]
    everything = [r["timestamp"] for r in storage.get_reverted_entities(limit=10_000)]
    assert top == everything[:7] == sorted(everything, reverse=True)[:7]

    dense = SelvedgeStorage(tmp_path / "dense-digest.db")
    _insert(dense, [
        (f"d{i}", _timestamp(i), "dense", ("remove", "add")[i % 2], "r", "", "")
        for i in range(2001)
    ])
    read = []
    timeline = storage_module._timeline
    monkeypatch.setattr(
        storage_module, "_timeline", lambda rows, *now: read.append(len(rows)) or timeline(rows, *now)
    )
    assert [r["id"] for r in dense.get_reverted_entities()] == ["d2000"]
    assert sum(read) <= 2
