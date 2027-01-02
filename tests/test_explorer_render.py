"""Renderer-only controls also exercise this path on the Python floor.

The detached snapshot CLI has its own integration suite. This synthetic
projection tests presentation semantics without SQLite deserialize or file I/O.
"""
from __future__ import annotations

from copy import deepcopy
from html.parser import HTMLParser

import pytest

from selvedge.explorer_render import ExplorerRenderError, render_explorer_html
from selvedge.timeutil import normalize_timestamp


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attributes):
        self.tags.append((tag, dict(attributes)))


def _row(i, kind="modify", entity="src/export.py::render", revision="none"):
    return {
        "id": f"event-{i}",
        "entity_path": entity,
        "timestamp": normalize_timestamp(f"2026-12-26T01:{i:02d}:00Z"),
        "change_type": kind,
        "reasoning": f"Recorded reason {i}.",
        "agent": "synthetic agent",
        "constraint": "Preserve CSV default.",
        "stale_when": "Importer supports explicit TSV.",
        "expires_when": "",
        "revisit_after": "2027-01-01",
        "truncated_fields": [],
        "recorded_evidence": i == 3,
        "revision_reference": revision,
    }


def _projection(events, links):
    n = len(events)
    evidence = sum(row["recorded_evidence"] for row in events)
    return {
        "format": "selvedge.explorer-snapshot/0",
        "source": "explicit_closed_detached_snapshot",
        "scope": {
            "project": "P",
            "entities": [],
            "match": "literal_project_exact_or_dotted_case_sensitive",
            "repository_provenance": "unverified",
            "repository_store_presence_checked": False,
        },
        "integrity": {
            "status": "checked",
            "scope": "sqlite_quick_check_only",
            "decision_chain": "not_checked",
        },
        "snapshot_capture_time": "unknown",
        "observed_at": "2026-12-26T02:00:00+00:00",
        "events": events,
        "links": links,
        "total_matching": n,
        "shown": n,
        "omitted": 0,
        "omitted_by_limit": 0,
        "omitted_by_budget": 0,
        "recorded_evidence_total": evidence,
        "recorded_evidence_shown": evidence,
        "recorded_evidence_omitted": 0,
        "state": "matched" if n else "empty",
    }


def _parse(document):
    page = Page()
    page.feed(document.decode())
    return page.tags


def test_shared_trace_topology_records_and_direction():
    events = [
        _row(4, "supersede", revision="unresolved"),
        _row(3, "supersede", revision="selected_explicit"),
        _row(2, "modify", entity="src/other.py"),
        _row(1, "reject"),
    ]
    links = [{"from": "event-3", "to": "event-1", "kind": "recorded_supersession"}]
    document = render_explorer_html(_projection(events, links))
    tags = _parse(document)
    rows = [a for t, a in tags if t == "tr" and "data-record" in a]
    nodes = [a for t, a in tags if t == "g" and "data-record" in a]
    assert [a["data-record"] for a in rows] == [a["data-record"] for a in nodes] == ["0", "1", "2", "3"]
    assert [a["data-entity"] for a in rows] == [a["data-entity"] for a in nodes]
    assert int(nodes[3]["data-x"]) < int(nodes[1]["data-x"])
    assert nodes[3]["data-y"] == nodes[1]["data-y"] != nodes[2]["data-y"]
    edges = [a for t, a in tags if t == "path" and "data-source" in a]
    assert len(edges) == 1
    assert edges[0]["data-source"] == "1" and edges[0]["data-target"] == "3"
    assert edges[0]["d"].startswith(f'M{int(nodes[3]["data-x"]) + 192} ')
    assert edges[0]["marker-end"] == "url(#arrow)"
    assert b"superseded by</text>" in document
    forward = [a for t, a in tags if t == "a" and "data-revision-target" in a]
    reverse = [a for t, a in tags if t == "a" and "data-backlink-target" in a]
    assert forward == [{"href": "#record-3", "data-revision-target": "record-3"}]
    assert reverse == [{"href": "#record-1", "data-backlink-target": "record-1"}]
    assert b"Unresolved reference: target unavailable in this projection" in document


def test_native_table_is_default_without_script_and_evidence_labels_are_honest():
    projection = _projection([_row(1)], [])
    document = render_explorer_html(projection)
    tags = _parse(document)
    ids = {a["id"]: a for _, a in tags if "id" in a}
    assert "hidden" not in ids["trace-panel"]
    assert "hidden" in ids["topology-panel"] and "hidden" in ids["inspector"]
    assert "hidden" in ids["view-switch"] and "hidden" in ids["controls"]
    assert ids["hide-nonmatches"].get("checked") is None
    assert ids["view-trace"].get("hidden") is None
    assert ids["center-selected"]["type"] == "button"
    assert {a["data-pan"] for t, a in tags if t == "button" and "data-pan" in a} == {
        "left", "right", "up", "down",
    }
    assert b"Back to selected record" in document and b"0 omitted" in document
    assert b"Capture time unknown" in document
    for phrase in (
        b"Not recorded", b"Preserve CSV default.", b"Recorded reason 1.",
        b"Importer supports explicit TSV.", b"2027-01-01", b"Recorded evidence marker",
        b"Evidence content unavailable here", b"Decision chain not checked.",
        b"snapshot capture time unknown", b"Missing history is not approval",
    ):
        assert phrase in document
    assert all(t not in {"img", "iframe", "object", "embed", "link", "form"} for t, _ in tags)
    assert all(not any(k.startswith("on") or k == "style" for k in a) for _, a in tags)
    assert all(a["href"].startswith("#") for _, a in tags if "href" in a)


def test_empty_projection_and_foreign_reference_fail_closed():
    empty = render_explorer_html(_projection([], []))
    assert b"Selected project has no recorded events" in empty
    assert b"No projected nodes to display" in empty
    assert b"0 shown / 0 matching" in empty
    good = _projection([_row(2, "supersede", revision="selected_explicit"), _row(1, "reject")],
                       [{"from": "event-2", "to": "event-1", "kind": "recorded_supersession"}])
    bad = deepcopy(good)
    bad["links"][0]["to"] = "SECRET_FOREIGN_TARGET"
    with pytest.raises(ExplorerRenderError) as caught:
        render_explorer_html(bad)
    assert "SECRET_FOREIGN_TARGET" not in str(caught.value)
    reversed_order = deepcopy(good)
    reversed_order["events"].reverse()
    with pytest.raises(ExplorerRenderError):
        render_explorer_html(reversed_order)


def test_scope_labels_use_text_not_markup_and_preserve_projection_data():
    row = _row(1, entity='x"><script>alert(1)</script>')
    row["reasoning"] = '</script><img src="https://bad.invalid/x"> \\u202e'
    row["truncated_fields"] = ["reasoning"]
    projection = _projection([row], [])
    before = deepcopy(projection)
    document = render_explorer_html(projection)
    assert render_explorer_html(projection) == document
    assert projection == before
    assert b"&lt;script&gt;alert(1)&lt;/script&gt;" in document
    assert b"&lt;/script&gt;&lt;img" in document
    assert b"Truncated fields: reasoning" in document
    assert b'data-reason-truncated="true"' in document
    assert b"https://bad.invalid/x" in document  # escaped recorded text only
    assert b"<img" not in document
