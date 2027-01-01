"""Experimental offline HTML view of an explicit Explorer projection.

No source database, path, output file, server, network, or HTML from storage.
Only the already bounded trusted-producer projection is accepted. Rendering
does not establish database provenance, chain integrity, or decision status.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import unicodedata
from datetime import datetime
from typing import Any, NoReturn

from .explorer_snapshot import (
    MAX_ENTITY_BYTES,
    MAX_ID_BYTES,
    MAX_OUTPUT_BYTES,
    MAX_PROJECT_BYTES,
    MAX_ROWS,
    MAX_SCOPE_ENTITIES,
    MAX_TEXT_BYTES,
)
from .models import VALID_CHANGE_TYPES
from .timeutil import normalize_timestamp

MAX_HTML_BYTES = 16 * 1024 * 1024
_TEXT_FIELDS = ("reasoning", "agent", "constraint", "stale_when", "expires_when", "revisit_after")
_NEGATIVE = frozenset({"reject", "revert", "remove", "delete", "index_remove"})
_ROW_KEYS = frozenset({
    "id", "entity_path", "timestamp", "change_type", *_TEXT_FIELDS,
    "truncated_fields", "recorded_evidence", "revision_reference",
})

_STYLE = """
:root{color-scheme:light;--paper:#faf6ec;--cream:#f5efe0;--ink:#0e1525;--indigo:#1f3057;--red:#b23a2a;--rule:#c9bfb0}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.55 system-ui,sans-serif}
main{max-width:1280px;padding:24px clamp(16px,4vw,56px) 64px;margin:auto}
header{border-bottom:1px solid var(--rule);padding-bottom:22px;margin-bottom:28px}
.brand{font:700 25px/1.3 ui-monospace,monospace;letter-spacing:-.06em;color:var(--indigo)}
.brand::before{content:"";display:inline-block;width:22px;height:22px;margin-right:10px;
border-left:3px solid var(--red);border-right:3px solid var(--red);box-shadow:inset 6px 0 0 var(--paper),inset 9px 0 0 var(--red)}
.eyebrow,th,.meta,caption,label{font:600 12px/1.6 ui-monospace,monospace;letter-spacing:.04em}
.eyebrow{color:var(--red);text-transform:uppercase;margin:20px 0 4px}
h1{font:500 clamp(32px,4vw,54px)/1.1 Georgia,serif;margin:0 0 10px}
h2{font:500 26px/1.25 Georgia,serif;margin:28px 0 8px}
p{margin:8px 0}.meta{color:#4b5365}.scope{overflow-wrap:anywhere}
.notice{border-left:3px solid var(--red);padding:12px 16px;background:var(--cream);margin:16px 0}
.controls{display:flex;gap:12px;flex-wrap:wrap;align-items:end;margin:20px 0}
label{display:block}input,select,button{font:inherit;min-height:44px;padding:8px 12px;
border:1px solid var(--indigo);border-radius:0;background:var(--paper);color:var(--ink)}
input{max-width:100%;width:min(360px,80vw)}button{background:var(--indigo);color:white;cursor:pointer}
a{color:var(--indigo);text-underline-offset:.2em}a:focus-visible,button:focus-visible,input:focus-visible,
select:focus-visible,[tabindex]:focus-visible{outline:3px solid var(--red);outline-offset:3px}
.canvas{border:1px solid var(--rule);background:var(--cream);overflow:auto;max-height:52vh;min-height:120px}
svg{display:block;min-width:700px;width:100%;height:auto}
.node rect{fill:var(--paper);stroke:var(--indigo);stroke-width:1.4}
.node.negative rect{stroke:var(--red);stroke-dasharray:4 3}.node text{fill:var(--ink)}
.node a:focus-visible rect{stroke:var(--red);stroke-width:3}
.seam{stroke:var(--red);stroke-width:1.8;fill:none;stroke-dasharray:6 3}
.date{font:11px ui-monospace,monospace;fill:#4b5365}
.legend{display:flex;flex-wrap:wrap;gap:12px;font-size:13px}.legend strong{font-weight:600}
.table-wrap{overflow:auto;border-top:1px solid var(--rule);margin-top:12px}
table{border-collapse:collapse;width:100%;min-width:680px}caption{text-align:left;padding:8px 0}
th,td{text-align:left;padding:12px 10px;vertical-align:top;border-bottom:1px solid var(--rule)}
th{color:var(--indigo)}td{overflow-wrap:anywhere;min-width:90px}td:first-child{width:25%}
td:nth-child(2){width:22%}td:nth-child(3){width:35%}
tr:target,tr:focus{background:#efe4d0}td p{white-space:pre-wrap}
.kind{font:700 12px/1.6 ui-monospace,monospace;text-transform:uppercase;color:var(--indigo)}
.kind.negative{color:var(--red)}.warnings{font-size:14px}.muted{color:#4b5365;font-size:13px}
bdi{unicode-bidi:isolate} [hidden]{display:none!important} .skip{position:absolute;left:-1000px}
.skip:focus{left:12px;top:12px;background:var(--paper);padding:12px;z-index:5}
@media(max-width:640px){main{padding:16px 12px 40px}.canvas{max-height:45vh}.controls{gap:8px}}
@media print{.controls,.canvas{display:none}table{min-width:0}.table-wrap{overflow:visible}}
"""

_SCRIPT = """
"use strict";
const rows = Array.from(document.querySelectorAll("tr[data-record]"));
const nodes = Array.from(document.querySelectorAll(".node[data-record]"));
const seams = Array.from(document.querySelectorAll(".seam[data-source][data-target]"));
const search = document.getElementById("search");
const kind = document.getElementById("kind");
const status = document.getElementById("filter-status");
function applyFilter() {
  const query = search.value.trim().toLocaleLowerCase();
  const visible = new Set();
  for (const row of rows) {
    const match = (!query || row.textContent.toLocaleLowerCase().includes(query)) &&
      (kind.value === "all" || row.dataset.category === kind.value);
    row.hidden = !match;
    if (match) visible.add(row.dataset.record);
  }
  for (const node of nodes) node.toggleAttribute("hidden", !visible.has(node.dataset.record));
  for (const seam of seams) seam.toggleAttribute("hidden",
    !visible.has(seam.dataset.source) || !visible.has(seam.dataset.target));
  status.textContent = visible.size + " of " + rows.length + " projected records shown.";
}
search.addEventListener("input", applyFilter);
kind.addEventListener("change", applyFilter);
document.getElementById("clear").addEventListener("click", () => {
  search.value = ""; kind.value = "all"; applyFilter(); search.focus();
});
for (const anchor of document.querySelectorAll(".node a")) {
  anchor.addEventListener("click", () => {
    const target = document.getElementById(anchor.dataset.row);
    if (target && !target.hidden) target.focus({preventScroll: true});
  });
}
for (const anchor of document.querySelectorAll("a[data-revision-target]")) {
  anchor.addEventListener("click", () => {
    const target = document.getElementById(anchor.dataset.revisionTarget);
    if (!target) return;
    if (target.hidden) {
      search.value = ""; kind.value = "all"; applyFilter();
      status.textContent = "Filters cleared to reveal linked record. " + status.textContent;
    }
    target.focus({preventScroll: true});
  });
}
document.getElementById("controls").hidden = false;
applyFilter();
"""


class ExplorerRenderError(ValueError):
    """Generic, content-free rejection of unsupported projection/render size."""


def _fail() -> NoReturn:
    raise ExplorerRenderError("Invalid, unsupported, or oversized Explorer projection.")


def _text(value: Any, cap: int, *, nonempty: bool = False) -> str:
    if not isinstance(value, str) or (nonempty and not value):
        _fail()
    try:
        if len(value.encode("utf-8")) > cap:
            _fail()
    except UnicodeError:
        _fail()
    return value


def _integer(value: Any, *, upper: int = 10_000_000) -> int:
    if type(value) is not int or not 0 <= value <= upper:
        _fail()
    return value


def _canonical_time(value: Any) -> str:
    timestamp = _text(value, 128, nonempty=True)
    try:
        if normalize_timestamp(timestamp) != timestamp:
            _fail()
    except (ValueError, OverflowError):
        _fail()
    return timestamp


def _validate(projection: dict) -> tuple[list[dict], list[dict]]:
    if not isinstance(projection, dict) or projection.get("format") != "selvedge.explorer-snapshot/0":
        _fail()
    if projection.get("source") != "explicit_closed_detached_snapshot":
        _fail()
    scope = projection.get("scope")
    if not isinstance(scope, dict) or scope.get("match") != "literal_project_exact_or_dotted_case_sensitive":
        _fail()
    _text(scope.get("project"), MAX_PROJECT_BYTES)
    paths = scope.get("entities")
    if not isinstance(paths, list) or len(paths) > MAX_SCOPE_ENTITIES:
        _fail()
    for path in paths:
        _text(path, MAX_ENTITY_BYTES, nonempty=True)
    if scope.get("repository_provenance") != "unverified":
        _fail()
    if type(scope.get("repository_store_presence_checked")) is not bool:
        _fail()
    if projection.get("integrity") != {
        "status": "checked", "scope": "sqlite_quick_check_only", "decision_chain": "not_checked",
    } or projection.get("snapshot_capture_time") != "unknown":
        _fail()
    observed = _text(projection.get("observed_at"), 128, nonempty=True)
    try:
        if datetime.fromisoformat(observed).tzinfo is None:
            _fail()
    except ValueError:
        _fail()
    events, links = projection.get("events"), projection.get("links")
    if not isinstance(events, list) or not isinstance(links, list):
        _fail()
    if len(events) > MAX_ROWS or len(links) > len(events):
        _fail()
    total = _integer(projection.get("total_matching"))
    shown = _integer(projection.get("shown"), upper=MAX_ROWS)
    omitted = _integer(projection.get("omitted"))
    limit_omitted = _integer(projection.get("omitted_by_limit"))
    budget_omitted = _integer(projection.get("omitted_by_budget"))
    evidence_total = _integer(projection.get("recorded_evidence_total"))
    evidence_shown = _integer(projection.get("recorded_evidence_shown"), upper=MAX_ROWS)
    evidence_omitted = _integer(projection.get("recorded_evidence_omitted"))
    if (shown != len(events) or total != shown + omitted or omitted != limit_omitted + budget_omitted
            or evidence_total != evidence_shown + evidence_omitted
            or evidence_total > total or evidence_shown > shown or evidence_omitted > omitted):
        _fail()
    state = projection.get("state")
    if state not in ("matched", "empty", "filtered_empty", "projection_empty"):
        _fail()
    if ((state == "matched" and shown == 0) or (state == "projection_empty" and (shown or not total))
            or (state in ("empty", "filtered_empty") and total)):
        _fail()
    by_id: dict[str, dict] = {}
    for row in events:
        if not isinstance(row, dict) or set(row) != _ROW_KEYS:
            _fail()
        ident = _text(row["id"], MAX_ID_BYTES, nonempty=True)
        entity = _text(row["entity_path"], MAX_ENTITY_BYTES, nonempty=True)
        _canonical_time(row["timestamp"])
        if ident in by_id or row["change_type"] not in VALID_CHANGE_TYPES:
            _fail()
        if paths and not any(entity == p or entity.startswith(p + ".") for p in paths):
            _fail()
        for field in _TEXT_FIELDS:
            _text(row[field], MAX_TEXT_BYTES)
        clipped = row["truncated_fields"]
        if not isinstance(clipped, list) or len(clipped) > len(_TEXT_FIELDS):
            _fail()
        if any(field not in _TEXT_FIELDS for field in clipped) or len(set(clipped)) != len(clipped):
            _fail()
        if type(row["recorded_evidence"]) is not bool:
            _fail()
        if row["revision_reference"] not in ("none", "unresolved", "selected_explicit"):
            _fail()
        by_id[ident] = row
    if sum(row["recorded_evidence"] for row in events) != evidence_shown:
        _fail()
    linked: set[str] = set()
    for edge in links:
        if not isinstance(edge, dict) or set(edge) != {"from", "to", "kind"}:
            _fail()
        origin = _text(edge["from"], MAX_ID_BYTES, nonempty=True)
        destination = _text(edge["to"], MAX_ID_BYTES, nonempty=True)
        a, b = by_id.get(origin), by_id.get(destination)
        if (edge["kind"] != "recorded_supersession" or a is None or b is None
                or origin in linked or a["change_type"] != "supersede"
                or a["revision_reference"] != "selected_explicit"
                or b["change_type"] not in _NEGATIVE
                or a["entity_path"] != b["entity_path"] or b["timestamp"] >= a["timestamp"]):
            _fail()
        linked.add(origin)
    if linked != {row["id"] for row in events if row["revision_reference"] == "selected_explicit"}:
        _fail()
    # Rebuild only known bounded data, never embed extra fields, arbitrary
    # metadata, stored URLs, foreign raw references or a source path.
    size = len(json.dumps({"scope": {"project": scope["project"], "entities": paths},
                           "events": events, "links": links},
                          ensure_ascii=True, sort_keys=True, separators=(",", ":")))
    if size > MAX_OUTPUT_BYTES:
        _fail()
    return events, links


def _display(value: str) -> str:
    # Preserve natural RTL words, expose directional/format controls rather
    # than allowing them to visually spoof labels. Keep line separators visible.
    value = "".join(
        f"\\u{ord(ch):04x}" if (unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp")
                               and ch not in ("\n", "\t")) else ch
        for ch in value
    )
    return html.escape(value, quote=True)


def _bdi(value: str) -> str:
    return f'<bdi dir="auto">{_display(value)}</bdi>'


def _hash(content: str) -> str:
    return base64.b64encode(hashlib.sha256(content.encode("utf-8")).digest()).decode("ascii")


def _category(row: dict) -> str:
    if row["change_type"] in _NEGATIVE:
        return "negative"
    if row["change_type"] == "supersede":
        return "revision"
    return "other"


def _graph(events: list[dict], links: list[dict], indices: dict[str, int]) -> str:
    if not events:
        return '<p class="muted">No projected nodes to display.</p>'
    height = 64 * len(events) + 24
    parts = [f'<svg viewBox="0 0 960 {height}" role="group" aria-labelledby="timeline-title">'
             '<title id="timeline-title">Woven Timeline, recorded events and explicit revisions</title>'
             '<defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" '
             'orient="auto"><path d="M0 0 L8 4 L0 8 Z" fill="#b23a2a"/></marker></defs>']
    # Only explicit selected supersession links get a seam. Placement by
    # category is visual grouping, not an inferred chronological edge.
    for edge in links:
        origin, destination = indices[edge["from"]], indices[edge["to"]]
        sy, ty = 32 + 64 * origin, 32 + 64 * destination
        parts.append(f'<path class="seam" data-source="{origin}" data-target="{destination}" '
                     f'd="M820 {sy} H900 V{ty} H580" marker-end="url(#arrow)"/>')
    for i, row in enumerate(events):
        category = _category(row)
        y = 32 + i * 64
        x = 200 if category == "negative" else 440
        title = _display(row["entity_path"])
        label = _display(row["entity_path"][:36] + ("…" if len(row["entity_path"]) > 36 else ""))
        kind = _display(row["change_type"])
        parts.append(
            f'<g class="node {category}" data-record="{i}">'
            f'<text class="date" x="12" y="{y + 4}">{_display(row["timestamp"][:10])}</text>'
            f'<a href="#record-{i}" data-row="record-{i}" aria-label="Go to record {i + 1}: {title}">'
            f'<title>{title} · {kind}</title><rect x="{x}" y="{y - 21}" width="380" height="42" rx="2"/>'
            f'<text x="{x + 12}" y="{y - 3}" font-size="12">{kind}</text>'
            f'<text x="{x + 12}" y="{y + 14}" font-size="13" direction="ltr">{label}</text></a></g>'
        )
    parts.append("</svg>")
    return "".join(parts)


def _table(events: list[dict], links: list[dict], indices: dict[str, int]) -> str:
    revisions = {edge["from"]: indices[edge["to"]] for edge in links}
    parts = ['<div class="table-wrap" tabindex="0" role="region" aria-label="Decision records table">'
             '<table><caption>Recorded decisions in this projection</caption><thead><tr>'
             '<th scope="col">Recorded entity</th><th scope="col">Event</th>'
             '<th scope="col">Reason and conditions</th><th scope="col">Revision seam</th>'
             '</tr></thead><tbody>']
    for i, row in enumerate(events):
        category = _category(row)
        reason = []
        for field, label in (("reasoning", "Reason"), ("constraint", "Constraint"),
                             ("stale_when", "Review condition"), ("expires_when", "Expiry condition"),
                             ("revisit_after", "Revisit after")):
            value = row[field]
            if value:
                reason.append(f'<p><strong>{label}:</strong> {_bdi(value)}</p>')
        if not reason:
            reason.append('<p class="muted">No reason or condition recorded.</p>')
        clipped = row["truncated_fields"]
        if clipped:
            reason.append(f'<p class="muted">Truncated fields: {_display(", ".join(clipped))}.</p>')
        target = revisions.get(row["id"])
        if target is not None:
            revision = (f'<a href="#record-{target}" data-revision-target="record-{target}">'
                        f'Recorded supersession → record {target + 1}</a>')
        elif row["revision_reference"] == "unresolved":
            revision = "Unresolved reference"
        else:
            revision = "No explicit selected revision"
        parts.append(
            f'<tr id="record-{i}" tabindex="-1" data-record="{i}" data-category="{category}">'
            f'<th scope="row"><span class="muted">Record {i + 1}</span><br>{_bdi(row["entity_path"])}'
            f'<br><span class="muted">ID {_bdi(row["id"])}</span></th>'
            f'<td><span class="kind {category}">{_display(row["change_type"])}</span>'
            f'<p><time>{_display(row["timestamp"])}</time></p><p>Actor: {_bdi(row["agent"] or "not recorded")}</p>'
            f'<p class="muted">Recorded evidence marker: {"yes" if row["recorded_evidence"] else "no"}</p></td>'
            f'<td>{"".join(reason)}</td><td>{revision}</td></tr>'
        )
    parts.append('</tbody></table></div>')
    return "".join(parts)


def render_explorer_html(projection: dict) -> bytes:
    """Return one bounded, deterministic offline HTML document; never write it."""
    try:
        events, links = _validate(projection)
    except (TypeError, KeyError, ValueError, OverflowError):
        raise ExplorerRenderError("Invalid, unsupported, or oversized Explorer projection.") from None
    indices = {row["id"]: i for i, row in enumerate(events)}
    scope = projection["scope"]
    project = _bdi(scope["project"]) if scope["project"] else "(unlabeled, literal empty project)"
    paths = ", ".join(_bdi(path) for path in scope["entities"]) or "all entities in this project"
    state_text = {
        "matched": "Recorded events shown",
        "empty": "Selected project has no recorded events in this snapshot.",
        "filtered_empty": "Selected project has no events matching the entity filter.",
        "projection_empty": "Matching events omitted by projection budget.",
    }[projection["state"]]
    csp = (
        "default-src 'none'; base-uri 'none'; object-src 'none'; form-action 'none'; "
        f"script-src 'sha256-{_hash(_SCRIPT)}'; style-src 'sha256-{_hash(_STYLE)}'; "
        "connect-src 'none'; img-src 'none'; font-src 'none'; frame-src 'none'; media-src 'none'"
    )
    document = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta http-equiv="Content-Security-Policy" content="{html.escape(csp, quote=True)}">'
        '<title>Selvedge · Decision Explorer</title>'
        f'<style>{_STYLE}</style></head><body><a class="skip" href="#records">Skip to records</a><main>'
        '<header><div class="brand">selvedge</div><p class="eyebrow">Experimental / detached snapshot</p>'
        '<h1>Decision Explorer</h1><p>Remember why. Know when it no longer applies.</p>'
        f'<p class="meta scope">Project: {project}<br>Entities: {paths}</p>'
        f'<p class="meta">Observed: {_display(projection["observed_at"])} · capture time unknown</p></header>'
        '<section class="notice" aria-label="Scope and evidence limits">'
        f'<strong>{state_text}</strong><p>{projection["shown"]} shown / {projection["total_matching"]} matching; '
        f'{projection["omitted_by_limit"]} omitted by row limit, {projection["omitted_by_budget"]} by byte budget.</p>'
        f'<p>Recorded evidence markers: {projection["recorded_evidence_shown"]} shown, '
        f'{projection["recorded_evidence_omitted"]} omitted. Markers do not verify decisions.</p>'
        '<p>Trusted detached snapshot only. Repository provenance, current applicability, '
        'correctness and decision-chain integrity are unverified. SQLite bounded quick check '
        'does not establish index/table agreement or uniqueness.</p></section>'
        '<section id="controls" class="controls" aria-label="Filter projected records" hidden>'
        '<div><label for="search">Search projected text</label><input id="search" type="search" maxlength="256"></div>'
        '<div><label for="kind">Recorded event category</label><select id="kind">'
        '<option value="all">All</option><option value="negative">Negative</option>'
        '<option value="revision">Revision</option><option value="other">Other</option></select></div>'
        '<button id="clear" type="button">Clear</button></section>'
        f'<p id="filter-status" role="status" aria-live="polite">{len(events)} projected records.</p>'
        '<noscript><p>Search is unavailable without JavaScript. All projected records remain in the table.</p></noscript>'
        '<section aria-labelledby="weave"><h2 id="weave">Woven Timeline</h2>'
        '<p class="legend"><strong>Indigo — recorded event</strong><strong>Red dashed border — negative event</strong>'
        '<strong>Red dashed arrow — explicit selected revision</strong></p>'
        '<p class="muted">Select a node to read its record. Only recorded same-entity revision seams appear; '
        'placement does not establish dependencies or active decisions.</p>'
        '<div class="canvas" tabindex="0" role="region" aria-label="Scrollable woven timeline">'
        f'{_graph(events, links, indices)}</div></section>'
        '<section id="records" aria-labelledby="record-heading"><h2 id="record-heading">Decision records</h2>'
        f'{_table(events, links, indices)}</section>'
        '<section class="warnings" aria-label="Interpretation"><h2>Read with care</h2>'
        '<ul><li>Recorded reasons, actor labels and links are assertions, not verified facts.</li>'
        '<li>Revisit conditions are recorded text, not evaluated. Missing history is not approval.</li>'
        '<li>Unresolved, unselected and foreign references remain unresolved; raw target identifiers are not displayed.</li>'
        '<li>Projection and field omissions are labeled. Search only covers this bounded projection.</li></ul></section>'
        f'</main><script>{_SCRIPT}</script></body></html>'
    )
    encoded = document.encode("utf-8")
    if len(encoded) > MAX_HTML_BYTES:
        raise ExplorerRenderError("Explorer HTML exceeds the render byte budget.")
    return encoded
