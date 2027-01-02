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
:root{color-scheme:dark;--background:#10151d;--surface:#141b25;--panel:#111821;--raised:#1b2330;--border:#303a48;--text:#edf0f5;--muted:#aab5c5;--accent:#a6a9ff;--selection:#292d4d;--red:#ef777e;--focus:#d9dfff;font:14px/1.5 system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
*{box-sizing:border-box}body{margin:0;background:var(--background);color:var(--text)}a{color:var(--accent);text-underline-offset:3px}button,input,select{font:inherit;color:inherit;border:1px solid #657286;border-radius:6px;background:var(--raised);min-height:44px;padding:8px 12px}button{cursor:pointer}button:hover,a:hover{color:#fff}a:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible,summary:focus-visible,[tabindex]:focus-visible{outline:2px solid var(--focus);outline-offset:3px}button[aria-pressed=true]{background:var(--selection);border-color:#747cac;color:#f0f0ff}button:disabled{opacity:.55;cursor:not-allowed}.mono,time,.brand,code,.record-id{font-family:ui-monospace,SFMono-Regular,Consolas,monospace}
h1,h2,h3,p{margin:0}h1{font-size:18px;font-weight:650;letter-spacing:-.025em}h2{font-size:15px;font-weight:650}h3{font-size:13px;font-weight:600}bdi{unicode-bidi:isolate;overflow-wrap:anywhere}p,dd{overflow-wrap:anywhere}a{overflow-wrap:anywhere}[hidden]{display:none!important}.skip{position:absolute;left:-999px}.skip:focus{left:8px;top:8px;z-index:5;background:var(--raised);padding:12px}
.topbar{display:flex;align-items:center;gap:18px;flex-wrap:wrap;padding:14px 24px;background:var(--panel);border-bottom:1px solid var(--border);min-height:68px}.brand{font-weight:750;font-size:21px;letter-spacing:-.065em;white-space:nowrap;display:flex;gap:9px;align-items:center}.brand-mark{color:var(--red);letter-spacing:-.18em;font-size:22px}.bar-divider{width:1px;height:24px;background:var(--border)}.top-project{min-width:0;flex:1;overflow-wrap:anywhere;color:var(--muted)}.status-badge{font-size:12px;color:var(--text);border:1px solid var(--border);border-radius:4px;padding:4px 8px;white-space:nowrap}.eyebrow{font:600 11px/1.5 ui-monospace,monospace;letter-spacing:.08em;color:var(--muted);text-transform:uppercase}.muted{color:var(--muted)}.small{font-size:12px}
.workspace{display:block;min-height:calc(100vh - 68px)}.enhanced .workspace{display:grid;grid-template-columns:minmax(180px,220px) minmax(0,1fr) minmax(300px,37%);min-height:calc(100vh - 68px);align-items:start}.sidebar{border-right:1px solid var(--border);padding:24px 14px;min-width:0;align-self:stretch;background:#101720}.sidebar h2{margin:20px 8px 8px;font-size:13px;color:var(--muted)}.sidebar h2:first-child{margin-top:0}.sidebar-item{width:100%;display:flex;align-items:center;justify-content:space-between;gap:6px;text-align:left;border-color:transparent;background:transparent;font-size:13px;padding:8px 10px;overflow-wrap:anywhere}.sidebar-item span:first-child{min-width:0}.sidebar-count{font:12px ui-monospace,monospace;color:var(--muted)}.sidebar hr{border:0;border-top:1px solid var(--border);margin:20px 4px}.sidebar .small{padding:0 8px}.entity-list{max-height:46vh;overflow:auto}.sidebar-filters{display:grid;gap:3px}.center{min-width:0;padding:24px 20px}.section-heading{display:flex;justify-content:space-between;align-items:start;gap:12px;margin:0 0 16px}.section-heading p{margin-top:4px}.view-switch{display:flex;gap:4px;flex-wrap:wrap}.view-switch button{white-space:nowrap}.controls{display:flex;align-items:end;gap:10px;flex-wrap:wrap;margin-bottom:12px}.controls label{display:block;font-size:12px;margin-bottom:4px;color:var(--muted)}.controls>div{min-width:0;max-width:100%}.controls>.search-control{flex:1 1 240px;min-width:min(100%,240px)}.search-control input{width:100%}.controls select{max-width:min(100%,190px)}.check-control{display:flex!important;align-items:center;gap:8px;min-height:44px;margin:0!important;cursor:pointer;color:var(--text)!important}.check-control input{min-height:0;width:20px;height:20px;accent-color:var(--accent)}.results-summary{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;font-size:12px;color:var(--muted);margin:0 0 12px}
.table-wrap{border:1px solid var(--border);border-radius:7px;overflow:auto;max-width:100%;background:var(--panel)}table{width:100%;border-collapse:collapse;text-align:left;table-layout:fixed}caption{text-align:left;color:var(--muted);font-size:12px;padding:8px 12px;border-bottom:1px solid var(--border)}thead{background:var(--raised);color:var(--muted);font:600 11px/1.5 ui-monospace,monospace;letter-spacing:.04em;text-transform:uppercase}th,td{padding:13px 11px;vertical-align:top;overflow-wrap:anywhere;border-bottom:1px solid var(--border);font-weight:400}thead th{font-weight:600}thead th:nth-child(1){width:112px}thead th:nth-child(2){width:102px}tbody tr:last-child>*{border-bottom:0}.date-cell{color:var(--muted);font:12px/1.5 ui-monospace,monospace}.date-cell time{display:block}.full-date{word-break:break-all}.record-select{display:block;color:var(--text);text-decoration:none;font-weight:650;min-height:44px;padding:0 0 4px}.record-select:hover{text-decoration:underline}.record-preview{font:12px/1.55 ui-monospace,monospace;color:var(--muted);white-space:pre-wrap;overflow-wrap:anywhere}.row-detail{border-top:1px solid var(--border);margin-top:12px;padding-top:10px}.enhanced .row-detail,.enhanced .full-date{display:none}.enhanced tr.selected{background:var(--selection)}tr.match:not(.selected){background:#1d293c}tr.dim:not(.selected){opacity:1;color:var(--muted)}tr.dim:not(.selected) .record-select{color:var(--muted)}.kind{display:inline-flex;align-items:center;border-radius:4px;border:1px solid var(--border);padding:3px 6px;font:600 11px/1.45 ui-monospace,monospace;overflow-wrap:anywhere;text-transform:lowercase}.kind.negative{color:var(--red);border-color:#794853}.kind.revision{color:var(--accent);border-color:#545b97}.kind.other{color:#d4d9e4}.inspector{align-self:start;position:sticky;top:0;max-height:100vh;overflow:auto;min-width:0;border-left:1px solid var(--border);background:var(--panel);padding:26px 24px}#view-trace{margin-bottom:10px}.inspector-head{display:flex;align-items:start;gap:8px;justify-content:space-between;margin-bottom:20px}.inspector h2{font-size:20px;font-weight:650;line-height:1.35;overflow-wrap:anywhere}.inspector .eyebrow{margin-bottom:7px}.inspector-status{margin-top:8px;color:var(--muted);font-size:13px}.field{padding:15px 0;border-top:1px solid var(--border)}.field h3{margin:0 0 8px;color:var(--muted);font-size:12px;text-transform:none}.field p{font-size:14px;white-space:pre-wrap;overflow-wrap:anywhere}.field .reason{background:#0f151e;border:1px solid var(--border);border-radius:6px;padding:12px 14px;font-size:13px;line-height:1.65}.field ul{margin:0;padding-left:18px}.field li{margin:5px 0}.warning{border-left:2px solid var(--red);padding:8px 12px;background:#231e2a;color:var(--text);font-size:13px;margin:10px 0}.scope-info{margin:20px 0 0;border-top:1px solid var(--border);padding-top:12px;font-size:12px;color:var(--muted)}.scope-info summary{cursor:pointer;min-height:44px;padding:10px 0;color:var(--text);font-weight:600}.scope-info p{margin:8px 0}.scope-info ul{padding-left:18px}.scope-info li{margin:5px 0}.record-id{font-size:12px;overflow-wrap:anywhere}
.topology-controls{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:10px}.topology-controls button{min-width:44px}.zoom-label{font:12px ui-monospace,monospace;color:var(--muted)}.canvas{border:1px solid var(--border);border-radius:7px;overflow:hidden;background:#101720;min-height:330px;position:relative}.canvas svg{display:block;width:100%;height:clamp(330px,56vh,650px);touch-action:none;cursor:grab}.canvas svg:active{cursor:grabbing}.node a{cursor:pointer}.node a:focus{outline:none}.node rect{fill:#1b2330;stroke:#697789;stroke-width:1.5}.node.negative rect{stroke:var(--red)}.node.revision rect{stroke:var(--accent)}.node.selected rect,.node a:focus-visible rect{fill:#292d4d;stroke:#d9dfff;stroke-width:3}.node.match rect{stroke:#bcc0ff;stroke-width:2.5}.node text{fill:var(--text);font:13px system-ui,sans-serif;pointer-events:none}.node .node-meta,.lane-label,.edge-label{fill:var(--muted);font:11px ui-monospace,monospace}.node .node-kind{font-weight:600}.node.negative .node-kind{fill:var(--red)}.node.revision .node-kind{fill:var(--accent)}.seam{stroke:#adb2ff;stroke-width:1.5;fill:none}.lane-label{font-size:12px}.edge-label{fill:#d9dfff}.legend{display:flex;gap:16px;flex-wrap:wrap;margin:12px 0;color:var(--muted);font-size:12px}.legend span{display:inline-flex;align-items:center;gap:7px}.legend .swatch{width:12px;height:12px;border:1px solid #8b98aa;border-radius:2px}.legend .negative-swatch{border-color:var(--red)}.legend .revision-swatch{border-color:var(--accent)}.empty{padding:22px;color:var(--muted)}
@media(max-width:1200px){.enhanced .workspace{grid-template-columns:minmax(160px,190px) minmax(0,1fr) minmax(280px,36%)}.center{padding:20px 14px}.inspector{padding:22px 16px}thead th:nth-child(1){width:89px}thead th:nth-child(2){width:78px}.kind{font-size:10px}}
@media(max-width:900px){.enhanced .workspace{grid-template-columns:minmax(0,1fr) minmax(280px,42%)}.sidebar{grid-column:1/-1;border-right:0;border-bottom:1px solid var(--border);padding:10px 16px;display:grid;grid-template-columns:1fr 1fr;gap:10px}.sidebar h2,.sidebar hr,.sidebar .small{display:none}.sidebar-filters,.entity-list{min-width:0;display:flex;overflow:auto;max-height:none;gap:4px}.sidebar-item{width:auto;min-width:100px;flex-shrink:0}.topbar{padding:12px 16px;gap:10px}.topbar .bar-divider{display:none}.center{padding:20px 14px}.inspector{padding:20px 14px}}
@media(max-width:620px){.enhanced .workspace{display:flex;flex-direction:column}.workspace>*{width:100%;min-width:0}.sidebar{display:block}.entity-list{padding-top:6px}.inspector{position:static;max-height:none;overflow:visible;border-left:0;border-top:1px solid var(--border);padding:20px 16px}.section-heading{display:block}.view-switch{margin-top:12px}.topbar{gap:12px}.top-project{flex-basis:100%;order:4}.status-badge{white-space:normal}.center{padding:16px 12px}.controls{gap:8px}.controls>div{min-width:0}.search-control{flex-basis:100%!important}.check-control{margin-top:4px!important}.canvas svg{height:340px}thead th:nth-child(1){width:78px}thead th:nth-child(2){width:72px}th,td{padding:11px 7px}.record-preview{font-size:11px}.record-select{font-size:13px}}
@media print{body{color:#111;background:#fff}.enhanced .workspace{display:block}.sidebar,.inspector,.controls,.view-switch,#topology-panel{display:none!important}.topbar,.table-wrap,thead{background:#fff;color:#111}.enhanced .row-detail,.enhanced .full-date,#trace-panel{display:block!important}tr[hidden]{display:table-row!important}*{color:#111!important}}

/* Dense bounded search navigation and record comparison, shared across views. */
.search-control input{width:100%}.search-control #search-help{margin-top:5px;line-height:1.4}.match-nav{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:7px}.match-nav button{min-width:44px}.match-nav span{color:var(--muted)}#applied-filters{margin:4px 0 8px;overflow-wrap:anywhere}
.exception-panel{border:1px solid #a98c58;border-left:3px solid #d8b778;border-radius:6px;background:#242521;color:#f3e6c7;padding:10px 12px;margin:10px 0}.exception-panel p{margin:4px 0}.exception-panel button{margin-top:6px}.row-exception{display:inline-block;max-width:100%;font-size:11px;color:#f3e6c7;border:1px solid #a98c58;padding:2px 6px;border-radius:4px;margin:0 0 4px;overflow-wrap:anywhere}.enhanced tr.exception>.date-cell{box-shadow:inset 3px 0 #d8b778}.node.exception rect{stroke:#d8b778;stroke-dasharray:5 3}.node.exception.selected rect{stroke:#d9dfff}
.enhanced .table-wrap{max-height:64vh;overflow:auto;scroll-padding-block-start:4rem}.enhanced .table-wrap thead{position:sticky;top:0;z-index:1}
.comparison{border:1px solid var(--border);border-radius:7px;padding:12px;margin:10px 0 14px;background:#101720}.comparison>h3{font-size:15px;color:var(--text)}.comparison>p{margin:5px 0 12px}.compare-field{border-top:1px solid var(--border);padding:12px 0 0;margin-top:12px}.compare-field>h4,.compare-item>h4{margin:0 0 7px;font-size:12px;color:var(--text)}.compare-item h5{margin:0 0 6px;font-size:11px;font-weight:600;color:var(--muted)}.compare-pair{display:grid;grid-template-columns:minmax(0,1fr);gap:7px}.compare-item{min-width:0;background:#151d28;border:1px solid var(--border);border-radius:5px;padding:9px;overflow-wrap:anywhere}.compare-item p{font-size:12px;white-space:pre-wrap;margin:4px 0}.compare-item .reason{font:12px/1.55 system-ui,sans-serif;color:var(--text)}.compare-item .warning{margin:6px 0;font-size:11px;padding:5px 7px}.compare-item p[data-missing=true]{color:var(--muted)}.comparison .small{font-size:11px}
@media(min-width:1350px){.compare-pair{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}}
@media(max-width:620px){.enhanced .table-wrap{max-height:56vh}.comparison{padding:10px}}
@media print{.enhanced .table-wrap{max-height:none;overflow:visible}.exception-panel,.match-nav{display:none!important}}
"""

_SCRIPT = """
"use strict";
const byId = id => document.getElementById(id);
const rows = Array.from(document.querySelectorAll("tr[data-record]"));
const nodes = Array.from(document.querySelectorAll(".node[data-record]"));
const seams = Array.from(document.querySelectorAll(".seam[data-source][data-target]"));
const labels = Array.from(document.querySelectorAll(".edge-label[data-source][data-target]"));
const search = byId("search"), kind = byId("kind"), entity = byId("entity");
const hide = byId("hide-nonmatches"), status = byId("filter-status");
const graph = byId("graph"), canvas = byId("canvas");
const textIndex = rows.map(row => Array.from(row.querySelectorAll("[data-search-value]"),
  item => item.textContent.toLocaleLowerCase()));
// BEGIN pure search and exception policy
function filterRecords(records, query, category, entityKey, hideNonmatches) {
  const baseVisible = new Set(), matching = new Set(), matchKeys = [];
  for (const record of records) {
    const match = !!query && record.values.some(value => value.includes(query));
    const scope = (category === "all" || record.category === category) &&
      (entityKey === "all" || record.entity === entityKey);
    if (scope && match) {matching.add(record.key); matchKeys.push(record.key);}
    if (scope && (!hideNonmatches || !query || match)) baseVisible.add(record.key);
  }
  return {baseVisible,matching,matchKeys};
}
function nextMatchKey(keys,selectedKey,direction) {
  if (keys.length === 0) return null;
  const current = keys.indexOf(selectedKey);
  const index = current < 0 ? (direction > 0 ? 0 : keys.length-1) :
    (current + direction + keys.length) % keys.length;
  return keys[index];
}
function visibleWithException(base,previous) {
  const exception = previous !== null && base.has(previous) ? null : previous;
  const visible = new Set(base);
  if (exception !== null) visible.add(exception);
  return {visible,exception};
}
// END pure search and exception policy
const filterRecordsData = rows.map((row,i) => ({
  key:row.dataset.record,category:row.dataset.category,entity:row.dataset.entity,values:textIndex[i]
}));
const entityNames = new Map(rows.map(row => [row.dataset.entity, row.querySelector(".record-entity").textContent]));
let selected = null, visible = new Set(), baseVisible = new Set(), matching = new Set();
let matchKeys = [], exceptionKey = null, topology = false, focused = false, lastInspectorSignature = "";
let bounds = graph ? graph.getAttribute("viewBox").split(" ").map(Number) : [0,0,960,450];
// BEGIN pure topology camera policy
function cameraScale(v, size) { return Math.min(size[0]/v[2],size[1]/v[3]); }
function cameraCenter(v) { return [v[0]+v[2]/2,v[1]+v[3]/2]; }
function cameraAt(world,size,center,scale) {
  scale = Math.max(cameraScale(world,size)/2,Math.min(4,scale));
  const w = size[0]/scale, h = size[1]/scale;
  const axis = (c,origin,length,span) => span >= length ? origin+(length-span)/2 :
    Math.max(origin,Math.min(origin+length-span,c-span/2));
  return [axis(center[0],world[0],world[2],w),axis(center[1],world[1],world[3],h),w,h];
}
function cameraFit(world,size,content) {
  return cameraAt(world,size,cameraCenter(content),cameraScale(content,size));
}
function cameraFocus(world,size,current,card,force=false) {
  const scale = cameraScale(current,size);
  const available = Math.min(Math.max(1,size[0]-24)/card[2],Math.max(1,size[1]-24)/card[3]);
  const target = Math.min(1,available);
  const inside = card[0] >= current[0] && card[1] >= current[1] &&
    card[0]+card[2] <= current[0]+current[2] && card[1]+card[3] <= current[1]+current[3];
  if (!force && inside && scale >= target-1e-9) return current;
  return cameraAt(world,size,cameraCenter(card),Math.max(target,Math.min(scale,available)));
}
// END pure topology camera policy
let view = [...bounds], fitContent = bounds, lastViewport = null, fitMode = false, drag = null;
const neighbors = new Map();
for (const edge of seams) {
  const a = edge.dataset.source, b = edge.dataset.target;
  if (!neighbors.has(a)) neighbors.set(a, []);
  if (!neighbors.has(b)) neighbors.set(b, []);
  neighbors.get(a).push(b); neighbors.get(b).push(a);
}
function lineage() {
  if (selected === null) return new Set();
  const found = new Set([selected]), queue = [selected];
  for (let i=0; i<queue.length; i++) for (const n of neighbors.get(queue[i]) || []) {
    if (!found.has(n)) {found.add(n); queue.push(n);}
  }
  return found;
}
function paintGraph() {
  const connected = focused ? lineage() : null;
  const shown = new Set(), shownEntities = new Set();
  for (const node of nodes) {
    const key = node.dataset.record;
    const display = visible.has(key) && (!connected || connected.has(key));
    node.toggleAttribute("hidden", !display);
    if (display) node.removeAttribute("aria-hidden"); else node.setAttribute("aria-hidden", "true");
    if (display) {shown.add(key); shownEntities.add(node.dataset.entity);}
    node.classList.toggle("selected", key === selected);
    node.classList.toggle("exception", key === exceptionKey);
    node.classList.toggle("match", search.value.trim() !== "" && matching.has(key));
    const anchor = node.querySelector("a");
    if (anchor) {
      anchor.setAttribute("tabindex", display ? "0" : "-1");
      if (key === selected) anchor.setAttribute("aria-current", "true"); else anchor.removeAttribute("aria-current");
    }
  }
  for (const edge of [...seams, ...labels]) edge.toggleAttribute("hidden",
    !shown.has(edge.dataset.source) || !shown.has(edge.dataset.target));
  for (const lane of document.querySelectorAll(".lane-label[data-entity]")) {
    lane.toggleAttribute("hidden", !shownEntities.has(lane.dataset.entity));
  }
  byId("center-selected").disabled = selected === null || !shown.has(selected);
  byId("focus-lineage").disabled = selected === null || !graph;
  const normalShown = shown.size - (exceptionKey !== null && shown.has(exceptionKey) ? 1 : 0);
  byId("graph-status").textContent = normalShown + " of " + baseVisible.size +
    " normally filtered records in topology" + (focused ? " (explicit selected lineage only)" : "") +
    (exceptionKey === null ? "." : shown.has(exceptionKey) ? " · 1 temporary exact-record exception shown." :
      " · Temporary exception hidden by lineage focus.");
}
const comparisonFields = [
  ["reasoning","Rationale"], ["constraint","Constraint"], ["stale_when","Review condition"],
  ["revisit_after","Revisit after"], ["expires_when","Expiry condition"]
];
function fieldOf(row, name) { return row.querySelector("[data-field=" + name + "]"); }
function element(tag, text, className="") {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}
function comparisonDetail(older, newer, target) {
  const section = element("section", "", "comparison");
  section.append(element("h3", "Compare recorded decisions"), element("p", "Recorded only · Not independently verified", "small muted"));
  const headers = element("div", "", "compare-pair");
  for (const [record, label] of [[older, "Earlier recorded negative"], [newer, "Later recorded supersession"]]) {
    const box = element("section", "", "compare-item");
    box.append(element("h4", label), element("p", record.querySelector(".kind").textContent, "small"));
    for (const [key, prefix] of [["record_id","ID: "],["timestamp","Recorded: "]]) {
      const value = fieldOf(record, key);
      const line = element("p", prefix, "small muted");
      if (value) line.append(value.querySelector("bdi").cloneNode(true));
      box.appendChild(line);
    }
    headers.appendChild(box);
  }
  section.appendChild(headers);
  if (older.hidden) {
    const note = element("p", "Linked record hidden by applied filters. ", "warning");
    note.appendChild(target.cloneNode(true)); section.appendChild(note);
  } else if (older.dataset.record === exceptionKey) {
    section.appendChild(element("p", "Earlier record temporarily revealed; applied filters unchanged.", "warning"));
  }
  for (const [key, label] of comparisonFields) {
    const group = element("section", "", "compare-field");
    group.appendChild(element("h4", label));
    const pair = element("div", "", "compare-pair");
    for (const [record, title] of [[older,"Earlier recorded"], [newer,"Later recorded"]]) {
      const box = element("section", "", "compare-item");
      const original = fieldOf(record,key);
      box.appendChild(element("h5", title));
      if (original) {
        box.appendChild(original.cloneNode(true));
        if (original.dataset.clipped === "true") box.appendChild(element("p", "Truncated in this projection.", "warning small"));
        // The native value displays its explicit "Not recorded" or unavailable fallback.
      } else box.appendChild(element("p", "Field unavailable in this projection.", "small muted"));
      pair.appendChild(box);
    }
    group.appendChild(pair); section.appendChild(group);
  }
  return section;
}
function updateInspector() {
  const row = selected === null ? null : rows[Number(selected)];
  const detail = row ? row.querySelector(".row-detail") : null;
  const target = detail ? detail.querySelector("a[data-revision-target]") : null;
  const older = target ? byId(target.dataset.revisionTarget) : null;
  const signature = [selected,exceptionKey,selected === null ? false : visible.has(selected),
    older ? older.hidden : false].join("|");
  if (signature === lastInspectorSignature) return;
  lastInspectorSignature = signature;
  const title = byId("inspector-title");
  if (row) title.replaceChildren(row.querySelector(".record-entity").cloneNode(true));
  else title.textContent = "No record selected";
  const content = byId("inspector-content");
  content.replaceChildren();
  if (!row) {
    content.textContent = rows.length ? "Select a record to inspect its recorded rationale." : "No projected record to inspect. Missing history is not approval.";
    byId("selected-filter").hidden = true; byId("view-trace").disabled = true; byId("selection-state").textContent = "No selection";
    return;
  }
  const fragment = document.createDocumentFragment();
  if (older) fragment.appendChild(comparisonDetail(older,row,target));
  const skipFields = new Set(["record_id","timestamp",...comparisonFields.map(pair => pair[0])]);
  for (const child of detail.children) {
    const value = child.querySelector("[data-field]");
    if (older && value && skipFields.has(value.dataset.field)) continue;
    fragment.appendChild(child.cloneNode(true));
  }
  content.appendChild(fragment);
  byId("view-trace").disabled = false;
  byId("selection-state").textContent = "Recorded " + row.querySelector(".kind").textContent.trim() +
    " • Not independently verified";
  byId("selected-filter").hidden = visible.has(selected);
}
function syncMatchPosition() {
  const i = matchKeys.indexOf(selected);
  byId("match-position").textContent = (i < 0 ? 0 : i+1) + " of " + matchKeys.length +
    " matches" + (i < 0 && matchKeys.length ? " · no match selected" : "");
  for (const id of ["match-prev","match-next"]) byId(id).disabled = matchKeys.length === 0;
}
function select(key, moveFocus=false) {
  if (!rows[Number(key)] || rows[Number(key)].dataset.record !== key) return;
  const previous = selected === null ? null : rows[Number(selected)];
  if (previous) {
    previous.classList.remove("selected"); previous.querySelector(".record-select").removeAttribute("aria-current");
  }
  selected = key;
  const row = rows[Number(key)];
  row.classList.add("selected"); row.querySelector(".record-select").setAttribute("aria-current","true");
  syncMatchPosition(); updateInspector(); paintGraph();
  if (moveFocus) byId("inspector-title").focus({preventScroll:false});
}
function applyFilter() {
  const query = search.value.trim().toLocaleLowerCase();
  ({baseVisible,matching,matchKeys} = filterRecords(filterRecordsData,query,kind.value,entity.value,hide.checked));
  const result = visibleWithException(baseVisible,exceptionKey);
  visible = result.visible; exceptionKey = result.exception;
  for (const row of rows) {
    const key = row.dataset.record;
    row.hidden = !visible.has(key);
    row.classList.toggle("match", matching.has(key));
    row.classList.toggle("dim", !!query && !matching.has(key));
    row.classList.toggle("exception", key === exceptionKey);
    row.querySelector(".row-exception").hidden = key !== exceptionKey;
  }
  const categoryNames = {all:"All events",negative:"Negative",revision:"Supersession",other:"Other"};
  const entityName = entity.value === "all" ? "All projected entities" : entityNames.get(entity.value);
  byId("applied-filters").textContent = "Category: " + categoryNames[kind.value] +
    " · Entity: " + entityName + " · Search: " + (query ? "“" + search.value.trim() + "” (" +
      (hide.checked ? "Hide nonmatches" : "Highlight only") + ")" : hide.checked ? "None (hide nonmatches on)" : "None");
  status.textContent = baseVisible.size + " of " + rows.length + " projected records match applied filters" +
    (query ? " · " + matching.size + " search matches" : "") +
    (exceptionKey === null ? "." : " · +1 temporary exact-record exception (not a filter match).");
  const exceptionPanel = byId("exception-panel"), exceptionText = byId("exception-record");
  exceptionPanel.hidden = exceptionKey === null;
  exceptionText.replaceChildren();
  if (exceptionKey !== null) {
    const row = rows[Number(exceptionKey)];
    exceptionText.append(fieldOf(row,"record_id").querySelector("bdi").cloneNode(true), " · ",
      row.querySelector(".kind").textContent, " · ", fieldOf(row,"timestamp").querySelector("bdi").cloneNode(true));
  }
  byId("empty-filter").hidden = baseVisible.size > 0 || rows.length === 0;
  for (const button of document.querySelectorAll("button[data-category-filter]"))
    button.setAttribute("aria-pressed", String(button.dataset.categoryFilter === kind.value));
  for (const button of document.querySelectorAll("button[data-entity-filter]"))
    button.setAttribute("aria-pressed", String(button.dataset.entityFilter === entity.value));
  syncMatchPosition(); paintGraph(); updateInspector();
  fitIfNoVisibleCards();
}
function resetFilters() {
  search.value = ""; kind.value = "all"; entity.value = "all"; hide.checked = false; exceptionKey = null;
  focused = false; byId("focus-lineage").setAttribute("aria-pressed", "false"); applyFilter();
}
function navigateMatch(direction) {
  const key = nextMatchKey(matchKeys,selected,direction);
  if (key === null) return;
  select(key,false);
  if (topology) centerNode(key,true);
  else rows[Number(key)].scrollIntoView({block:"nearest"});
}
function switchView(next) {
  topology = next;
  byId("trace-panel").hidden = next; byId("topology-panel").hidden = !next;
  byId("view-trace").textContent = next ? "View in Evidence Trace" : "Back to selected record";
  byId("trace-button").setAttribute("aria-pressed", String(!next));
  byId("topology-button").setAttribute("aria-pressed", String(next));
  if (next) {
    paintGraph();
    if (graph) {
      syncCameraViewport();
      if (selected !== null && visible.has(selected)) centerNode(selected);
      fitIfNoVisibleCards();
    }
  } else if (selected !== null && visible.has(selected)) {
    rows[Number(selected)].scrollIntoView({block:"nearest"});
  }
}
function reveal(target, moveFocus) {
  if (!rows[Number(target)] || rows[Number(target)].dataset.record !== target) return;
  if (!baseVisible.has(target)) { exceptionKey = target; applyFilter(); }
  select(target, false);
  if (topology) {
    paintGraph(); centerNode(target);
    if (moveFocus) nodes[Number(target)].querySelector("a").focus();
  } else {
    const a = rows[Number(target)].querySelector(".record-select");
    if (moveFocus) a.focus();
    rows[Number(target)].scrollIntoView({block:"nearest"});
  }
}
function viewport() {
  if (!graph || !topology) return null;
  const rect = graph.getBoundingClientRect();
  return rect.width > 0 && rect.height > 0 ? [rect.width,rect.height] : null;
}
function setCamera(next,size,isFit=false) {
  view = next;
  fitMode = isFit;
  lastViewport = size;
  graph.setAttribute("viewBox", view.map(n => n.toFixed(6)).join(" "));
  const fitScale = cameraScale(cameraFit(bounds,size,fitContent),size);
  const percent = cameraScale(view,size)/fitScale*100;
  byId("zoom-level").textContent = (percent < 1 ? "<1" : Math.round(percent)) + "% of last fit";
}
function setView(x,y,w,h) {
  const size = viewport();
  if (!size) return;
  const proposed = [x,y,w,h];
  setCamera(cameraAt(bounds,size,cameraCenter(proposed),cameraScale(proposed,size)),size);
}
function fit() {
  const size = viewport();
  if (!size) return;
  drag = null;
  const selectedNodes = nodes.filter(n => !n.hasAttribute("hidden"));
  fitContent = bounds;
  if (selectedNodes.length) {
    const xs = selectedNodes.map(n => Number(n.dataset.x)), ys = selectedNodes.map(n => Number(n.dataset.y));
    const minX = Math.max(0,Math.min(...xs)-40), minY = Math.max(0,Math.min(...ys)-55);
    const maxX = Math.min(bounds[2],Math.max(...xs)+240), maxY = Math.min(bounds[3],Math.max(...ys)+130);
    fitContent = [minX,minY,Math.max(180,maxX-minX),Math.max(100,maxY-minY)];
  }
  setCamera(cameraFit(bounds,size,fitContent),size,true);
}
function fitIfNoVisibleCards() {
  if (!viewport()) return;
  const shown = nodes.filter(n => !n.hasAttribute("hidden"));
  const intersects = n => {
    const x = Number(n.dataset.x), y = Number(n.dataset.y);
    return x < view[0]+view[2] && x+192 > view[0] && y < view[1]+view[3] && y+92 > view[1];
  };
  if (shown.length && !shown.some(intersects)) fit();
}
function syncCameraViewport() {
  const size = viewport();
  if (!size) return;
  if (!lastViewport) { fit(); return; }
  if (size[0] !== lastViewport[0] || size[1] !== lastViewport[1]) {
    if (fitMode) fit();
    else {
      setCamera(cameraAt(bounds,size,cameraCenter(view),cameraScale(view,lastViewport)),size);
      fitIfNoVisibleCards();
    }
    drag = null;
  }
}
function zoom(factor) {
  const size = viewport();
  if (!size) return;
  setCamera(cameraAt(bounds,size,cameraCenter(view),cameraScale(view,size)/factor),size);
}
function centerNode(key,force=false) {
  const size = viewport(), n = nodes[Number(key)];
  if (!size || !n || n.hasAttribute("hidden")) return;
  const card = [Number(n.dataset.x),Number(n.dataset.y),192,92];
  const next = cameraFocus(bounds,size,view,card,force);
  if (next !== view) setCamera(next,size);
}
for (const control of [search, kind, entity, hide]) control.addEventListener(control === search ? "input" : "change", applyFilter);
byId("clear").addEventListener("click", () => {resetFilters(); search.focus();});
byId("dismiss-exception").addEventListener("click", () => {exceptionKey = null; applyFilter(); search.focus();});
byId("match-prev").addEventListener("click", () => navigateMatch(-1));
byId("match-next").addEventListener("click", () => navigateMatch(1));
search.addEventListener("keydown", event => {
  if (event.key !== "Enter" || event.isComposing) return;
  event.preventDefault(); navigateMatch(event.shiftKey ? -1 : 1);
});
byId("trace-button").addEventListener("click", () => switchView(false));
byId("topology-button").addEventListener("click", () => switchView(true));
byId("view-trace").addEventListener("click", () => {
  switchView(false);
  if (selected !== null && visible.has(selected)) rows[Number(selected)].querySelector(".record-select").focus();
  else search.focus();
});
for (const button of document.querySelectorAll("button[data-pan]")) button.addEventListener("click", () => {
  if (!graph) return;
  const direction = button.dataset.pan;
  const dx = direction === "left" ? -.25 : direction === "right" ? .25 : 0;
  const dy = direction === "up" ? -.25 : direction === "down" ? .25 : 0;
  setView(view[0]+view[2]*dx,view[1]+view[3]*dy,view[2],view[3]);
});
byId("zoom-in").addEventListener("click", () => zoom(.8));
byId("zoom-out").addEventListener("click", () => zoom(1.25));
byId("fit").addEventListener("click", fit);
byId("center-selected").addEventListener("click", () => {
  if (selected !== null && visible.has(selected)) centerNode(selected, true);
});
byId("focus-lineage").addEventListener("click", () => {
  if (selected === null) return;
  focused = !focused; byId("focus-lineage").setAttribute("aria-pressed", String(focused));
  paintGraph(); fit();
});
byId("reveal-selected").addEventListener("click", () => reveal(selected, true));
for (const button of document.querySelectorAll("button[data-category-filter]")) button.addEventListener("click", () => {
  kind.value = button.dataset.categoryFilter; applyFilter();
});
for (const button of document.querySelectorAll("button[data-entity-filter]")) button.addEventListener("click", () => {
  entity.value = button.dataset.entityFilter; applyFilter();
});
document.addEventListener("click", event => {
  if (!(event.target instanceof Element)) return;
  const link = event.target.closest("a[data-row],a[data-select-record],a[data-revision-target],a[data-backlink-target]");
  if (!link) return;
  const target = link.dataset.revisionTarget || link.dataset.backlinkTarget;
  if (target) {event.preventDefault(); reveal(target.replace("record-", ""), true); return;}
  const key = link.dataset.selectRecord !== undefined ? link.dataset.selectRecord : link.dataset.row.replace("record-", "");
  event.preventDefault(); select(key, true);
});
if (graph) {
  window.addEventListener("resize", syncCameraViewport);
  for (const n of nodes) n.querySelector("a").addEventListener("focus", () => centerNode(n.dataset.record));
  graph.addEventListener("pointerdown", e => {
    if (drag || !e.isPrimary || e.button !== 0 || !(e.target instanceof Element) || e.target.closest("a")) return;
    try {graph.setPointerCapture(e.pointerId);} catch (_) {return;}
    drag = {id:e.pointerId,x:e.clientX,y:e.clientY,view:[...view]};
  });
  graph.addEventListener("pointermove", e => {
    if (!drag || drag.id !== e.pointerId) return;
    const rect = graph.getBoundingClientRect();
    const scale = 1/cameraScale(drag.view,[Math.max(1,rect.width),Math.max(1,rect.height)]);
    setView(drag.view[0]-(e.clientX-drag.x)*scale,drag.view[1]-(e.clientY-drag.y)*scale,drag.view[2],drag.view[3]);
  });
  for (const type of ["pointerup","pointercancel","lostpointercapture"]) graph.addEventListener(type, e => {
    if (drag && drag.id === e.pointerId) drag=null;
  });
  graph.addEventListener("wheel", e => {
    if (!e.ctrlKey && !e.metaKey) return;
    e.preventDefault(); zoom(e.deltaY>0 ? 1.25 : .8);
  }, {passive:false});
  canvas.addEventListener("keydown", e => {
    if (e.target !== canvas || e.ctrlKey || e.metaKey || e.altKey) return;
    const dx = e.key==="ArrowLeft" ? -.12 : e.key==="ArrowRight" ? .12 : 0;
    const dy = e.key==="ArrowUp" ? -.12 : e.key==="ArrowDown" ? .12 : 0;
    if (dx || dy) {e.preventDefault();setView(view[0]+view[2]*dx,view[1]+view[3]*dy,view[2],view[3]);}
    else if (e.key==="+" || e.key==="=") {e.preventDefault();zoom(.8);}
    else if (e.key==="-") {e.preventDefault();zoom(1.25);}
    else if (e.key==="Home") {e.preventDefault();fit();}
  });
}
document.body.classList.add("enhanced");
byId("sidebar").hidden = false; byId("controls").hidden = false; byId("view-switch").hidden = false;
byId("inspector").hidden = false;
if (!graph) {byId("topology-button").disabled = true; byId("focus-lineage").disabled = true;}
applyFilter();
if (rows.length) {
  const linked = rows.find(r => r.dataset.category === "revision" && seams.some(e => e.dataset.source === r.dataset.record));
  select((linked || rows[0]).dataset.record);
} else updateInspector();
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
    previous: tuple[str, str] | None = None
    for row in events:
        if not isinstance(row, dict) or set(row) != _ROW_KEYS:
            _fail()
        ident = _text(row["id"], MAX_ID_BYTES, nonempty=True)
        entity = _text(row["entity_path"], MAX_ENTITY_BYTES, nonempty=True)
        timestamp = _canonical_time(row["timestamp"])
        order = (timestamp, ident)
        if previous is not None and order >= previous:
            _fail()
        previous = order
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


def _entities(events: list[dict]) -> dict[str, int]:
    return {path: i for i, path in enumerate(dict.fromkeys(row["entity_path"] for row in events))}


def _graph(events: list[dict], links: list[dict], indices: dict[str, int], entities: dict[str, int]) -> str:
    if not events:
        return '<p class="empty">No projected nodes to display.</p>'
    # Each lane is an entity; left-to-right order is chronology within that
    # lane, not a common time scale or a relationship. No implicit edges.
    counters = dict.fromkeys(entities, 0)
    positions: dict[int, tuple[int, int]] = {}
    for i in reversed(range(len(events))):
        row = events[i]
        entity = row["entity_path"]
        positions[i] = (38 + 300 * counters[entity], 82 + 166 * entities[entity])
        counters[entity] += 1
    width = max(580, 300 * max(counters.values()) + 40)
    height = max(330, 166 * len(entities) + 40)
    parts = [
        f'<svg id="graph" viewBox="0 0 {width} {height}" role="group" '
        'aria-labelledby="topology-title topology-description">'
        '<title id="topology-title">Decision Topology</title>'
        '<desc id="topology-description">Recorded events ordered within entity lanes. '
        'Only explicit supersession links appear. Use the Evidence Trace table as an alternative.</desc>'
        '<defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" '
        'orient="auto"><path d="M0 0 L8 4 L0 8 Z" fill="#adb2ff"/></marker></defs>'
    ]
    for path, entity_idx in entities.items():
        cut = path[:76] + ("…" if len(path) > 76 else "")
        parts.append(f'<text class="lane-label" data-entity="{entity_idx}" x="38" '
                     f'y="{56 + 166 * entity_idx}"><title>{_display(path)}</title>{_display(cut)}</text>')
    for edge in links:
        newer, older = indices[edge["from"]], indices[edge["to"]]
        nx, ny = positions[newer]
        ox, oy = positions[older]
        # Arrow is old -> new; source/target attributes retain the actual
        # recorded newer -> older relation for the shared visibility logic.
        sy, ty = oy + 46, ny + 46
        if nx - ox == 300:
            line = f"M{ox + 192} {sy} H{nx}"
            lx, ly = (ox + 192 + nx) // 2, sy - 8
        else:
            route = oy - 9
            line = f"M{ox + 192} {sy} H{ox + 206} V{route} H{nx - 14} V{ty} H{nx}"
            lx, ly = (ox + nx) // 2, route - 4
        parts.append(f'<path class="seam" data-source="{newer}" data-target="{older}" '
                     f'd="{line}" marker-end="url(#arrow)"/>')
        parts.append(f'<text class="edge-label" data-source="{newer}" data-target="{older}" '
                     f'x="{lx}" y="{ly}" text-anchor="middle">superseded by</text>')
    for i, row in enumerate(events):
        x, y = positions[i]
        category = _category(row)
        title = _display(row["entity_path"])
        label = _display(row["entity_path"][:23] + ("…" if len(row["entity_path"]) > 23 else ""))
        kind = _display(row["change_type"])
        parts.append(
            f'<g class="node {category}" data-record="{i}" data-entity="{entities[row["entity_path"]]}" '
            f'data-x="{x}" data-y="{y}">'
            f'<a href="#record-{i}" data-row="record-{i}" aria-label="Inspect record {i + 1}: {title}">'
            f'<title>{title} · {kind}</title><rect x="{x}" y="{y}" width="192" height="92" rx="6"/>'
            f'<text class="node-meta" x="{x + 13}" y="{y + 24}">{_display(row["timestamp"][:10])}</text>'
            f'<text class="node-kind" x="{x + 13}" y="{y + 47}">{kind}</text>'
            f'<text x="{x + 13}" y="{y + 70}" direction="ltr">{label}</text></a></g>'
        )
    parts.append("</svg>")
    return "".join(parts)


def _field(label: str, key: str, value: str, *, clipped: bool = False) -> str:
    reason = ' class="reason"' if key == "reasoning" else ""
    search = ' data-search-value="true"' if value else ""
    fallback = ("Value unavailable in this projection." if clipped else
                "No reason recorded." if key == "reasoning" else "Not recorded")
    return (
        f'<section class="field"><h3>{label}</h3><p{reason} data-field="{key}"'
        f' data-missing="{"false" if value else "true"}" data-clipped="{"true" if clipped else "false"}"'
        f'{search}>{_bdi(value or fallback)}</p></section>'
    )


def _target_label(row: dict) -> str:
    """Only label exact in-projection relationships; never show unavailable IDs."""
    return f'{_display(row["change_type"])} · {_display(row["timestamp"])} · ID {_bdi(row["id"])}'


def _table(events: list[dict], links: list[dict], indices: dict[str, int], entities: dict[str, int]) -> str:
    revisions = {edge["from"]: indices[edge["to"]] for edge in links}
    successors: dict[int, list[int]] = {}
    for edge in links:
        successors.setdefault(indices[edge["to"]], []).append(indices[edge["from"]])
    parts = [
        '<div class="table-wrap" tabindex="0" role="region" aria-label="Decision records table">'
        '<table><caption>Recorded decisions in this projection · newest first</caption><thead><tr>'
        '<th scope="col">Date</th><th scope="col">Kind</th><th scope="col">Record</th>'
        '</tr></thead><tbody>'
    ]
    for i, row in enumerate(events):
        category = _category(row)
        clipped = row["truncated_fields"]
        detail = [
            _field("Record ID", "record_id", row["id"]),
            _field("Entity", "entity_path", row["entity_path"]),
            _field("Recorded at", "timestamp", row["timestamp"]),
            _field("Recorded actor", "agent", row["agent"], clipped="agent" in clipped),
            _field("Recorded rationale", "reasoning", row["reasoning"], clipped="reasoning" in clipped),
        ]
        for field, label in (("constraint", "Constraint"), ("stale_when", "Review condition"),
                             ("expires_when", "Expiry condition"), ("revisit_after", "Revisit after")):
            detail.append(_field(label, field, row[field], clipped=field in clipped))
        if clipped:
            detail.append(f'<p class="warning">Truncated fields: {_display(", ".join(clipped))}.</p>')
        target = revisions.get(row["id"])
        relationships = []
        if target is not None:
            relationships.append(f'<li><a href="#record-{target}" data-revision-target="record-{target}">'
                                 f'Recorded supersession: supersedes record {target + 1} · '
                                 f'{_target_label(events[target])}</a></li>')
        elif row["revision_reference"] == "unresolved":
            relationships.append('<li>Unresolved reference: target unavailable in this projection.</li>')
        else:
            relationships.append('<li>No explicit selected revision.</li>')
        for successor in successors.get(i, []):
            relationships.append(f'<li><a href="#record-{successor}" data-backlink-target="record-{successor}">'
                                 f'Superseded by record {successor + 1} (recorded link) · '
                                 f'{_target_label(events[successor])}</a></li>')
        detail.append('<section class="field"><h3>Explicit relationships</h3><ul>'
                      + "".join(relationships) + '</ul></section>')
        evidence = "Present" if row["recorded_evidence"] else "Not recorded"
        detail.append(f'<section class="field"><h3>Recorded evidence marker</h3><p>{evidence}. '
                      'Evidence content unavailable here; marker is not verification. '
                      'Decision chain not checked.</p></section>')
        preview = row["reasoning"][:150] + ("…" if len(row["reasoning"]) > 150 else "")
        timestamp = _display(row["timestamp"])
        parts.append(
            f'<tr id="record-{i}" tabindex="-1" data-record="{i}" data-category="{category}" '
            f'data-entity="{entities[row["entity_path"]]}" '
            f'data-reason-truncated="{"true" if "reasoning" in clipped else "false"}">'
            f'<td class="date-cell"><time>{timestamp[:10]}</time>'
            f'<span class="full-date">{timestamp[10:]}</span></td>'
            f'<td><span class="kind {category}" data-search-value="true">{_display(row["change_type"])}</span></td>'
            f'<th scope="row"><a class="record-select" href="#record-{i}" data-select-record="{i}">'
            f'<span class="record-entity">{_bdi(row["entity_path"])}</span></a>'
            '<span class="row-exception" hidden>Temporary exact-record exception</span>'
            f'<p class="record-preview">{_bdi(preview or "No reason recorded.")}</p>'
            f'<div class="row-detail">{"".join(detail)}</div></th></tr>'
        )
    parts.append('</tbody></table></div>')
    return "".join(parts)


def _sidebar(events: list[dict], entities: dict[str, int]) -> str:
    counts = dict.fromkeys(entities, 0)
    categories = {"all": len(events), "negative": 0, "revision": 0, "other": 0}
    for row in events:
        counts[row["entity_path"]] += 1
        categories[_category(row)] += 1
    parts = ['<nav id="sidebar" class="sidebar" aria-label="Record filters" hidden>'
             '<h2>Records</h2><div class="sidebar-filters">']
    for category, label in (("all", "All records"), ("other", "Other events"),
                            ("negative", "Negative events"), ("revision", "Supersessions")):
        parts.append(f'<button class="sidebar-item" type="button" data-category-filter="{category}" '
                     f'aria-pressed="{"true" if category == "all" else "false"}"><span>{label}</span>'
                     f'<span class="sidebar-count">{categories[category]}</span></button>')
    parts.append('</div><hr><h2>Projected entities</h2><div class="entity-list">'
                 '<button class="sidebar-item" type="button" data-entity-filter="all" aria-pressed="true">'
                 '<span>All entities</span></button>')
    for path, index in entities.items():
        parts.append(f'<button class="sidebar-item" type="button" data-entity-filter="{index}" '
                     f'aria-pressed="false"><span>{_bdi(path)}</span>'
                     f'<span class="sidebar-count">{counts[path]}</span></button>')
    parts.append('</div><hr><p class="small muted">Only records selected in this snapshot. '
                 'No live store connection.</p></nav>')
    return "".join(parts)


def render_explorer_html(projection: dict) -> bytes:
    """Return one bounded, deterministic offline HTML document; never write it."""
    try:
        events, links = _validate(projection)
    except (TypeError, KeyError, ValueError, OverflowError):
        raise ExplorerRenderError("Invalid, unsupported, or oversized Explorer projection.") from None
    indices = {row["id"]: i for i, row in enumerate(events)}
    entities = _entities(events)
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
    options = "".join(f'<option value="{index}">{_display(path)}</option>' for path, index in entities.items())
    document = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta http-equiv="Content-Security-Policy" content="{html.escape(csp, quote=True)}">'
        '<title>Selvedge · Decision Explorer</title>'
        f'<style>{_STYLE}</style></head><body><a class="skip" href="#records">Skip to records</a>'
        '<header class="topbar"><div class="brand"><span class="brand-mark" aria-hidden="true">///</span>'
        'selvedge</div><span class="bar-divider" aria-hidden="true"></span><h1>Decision Explorer</h1>'
        '<span class="bar-divider" aria-hidden="true"></span><div class="top-project">'
        f'Project / {project}</div><span class="status-badge">Detached snapshot · Read only</span></header>'
        '<main class="workspace">'
        f'{_sidebar(events, entities)}'
        '<section class="center" id="records" aria-label="Projected decision records">'
        '<div class="section-heading"><div><p class="eyebrow">Experimental explorer</p>'
        '<h2>Evidence Trace</h2><p class="muted small">Recorded events and their explicit relationships.</p></div>'
        '<div id="view-switch" class="view-switch" aria-label="View" hidden>'
        '<button id="trace-button" type="button" aria-pressed="true">Evidence Trace</button>'
        '<button id="topology-button" type="button" aria-pressed="false">Topology</button></div></div>'
        '<section id="controls" class="controls" aria-label="Filter projected records" hidden>'
        '<div class="search-control"><label for="search">Find in records</label>'
        '<input id="search" type="search" maxlength="256" placeholder="Reason, entity, ID…" '
        'aria-describedby="search-help" aria-controls="trace-panel topology-panel">'
        '<p id="search-help" class="small muted">Search recorded ID, entity, kind, actor, time, rationale and conditions.</p>'
        '<div class="match-nav" aria-label="Search match navigation">'
        '<button id="match-prev" type="button" aria-label="Previous search match" disabled>Prev</button>'
        '<button id="match-next" type="button" aria-label="Next search match" disabled>Next</button>'
        '<span id="match-position" class="small" role="status" aria-live="polite">0 of 0 matches</span></div></div>'
        '<div><label for="kind">Event category</label><select id="kind">'
        '<option value="all">All events</option><option value="negative">Negative</option>'
        '<option value="revision">Supersession</option><option value="other">Other</option></select></div>'
        f'<div><label for="entity">Entity</label><select id="entity"><option value="all">All</option>{options}</select></div>'
        '<label class="check-control"><input id="hide-nonmatches" type="checkbox">Hide nonmatches</label>'
        '<button id="clear" type="button">Clear</button></section>'
        '<p id="applied-filters" class="small muted"></p>'
        '<div class="results-summary">'
        f'<p id="filter-status" role="status" aria-live="polite">{len(events)} projected records.</p>'
        f'<p>{projection["shown"]} shown / {projection["total_matching"]} matching · '
        f'{projection["omitted"]} omitted</p></div>'
        f'<p class="small muted">{state_text} · Capture time unknown · Verification not run.</p>'
        '<div id="exception-panel" class="exception-panel" hidden>'
        '<strong>Temporary exact-record exception</strong>'
        '<p id="exception-record"></p><p class="small">Applied filters unchanged. '
        'Only this projected record is temporarily revealed.</p>'
        '<button id="dismiss-exception" type="button">Dismiss exception</button></div>'
        '<p class="empty" id="empty-filter" hidden>No matching record under applied filters. '
        'Missing history is not approval.</p>'
        '<noscript><p class="warning">Interactive views are unavailable without JavaScript. '
        'All projected records and explicit native links remain available below.</p></noscript>'
        '<div id="trace-panel" aria-label="Evidence Trace">'
        f'{_table(events, links, indices, entities)}</div>'
        '<section id="topology-panel" aria-label="Decision Topology" hidden>'
        '<h2>Decision Topology</h2><p class="muted small">Chronological within each entity lane. '
        'Placement is not an inferred edge or a shared time scale.</p>'
        '<div class="topology-controls">'
        '<button id="zoom-in" type="button" aria-label="Zoom in">+</button>'
        '<button id="zoom-out" type="button" aria-label="Zoom out">−</button>'
        '<button id="fit" type="button">Fit</button>'
        '<button id="center-selected" type="button">Center selected</button>'
        '<button type="button" data-pan="left" aria-label="Pan left">←</button>'
        '<button type="button" data-pan="right" aria-label="Pan right">→</button>'
        '<button type="button" data-pan="up" aria-label="Pan up">↑</button>'
        '<button type="button" data-pan="down" aria-label="Pan down">↓</button>'
        '<button id="focus-lineage" type="button" aria-pressed="false">Focus lineage</button>'
        '<span class="zoom-label" id="zoom-level">100% of last fit</span></div>'
        '<p id="graph-status" class="small muted" role="status" aria-live="polite"></p>'
        '<div class="canvas" id="canvas" tabindex="0" role="region" '
        'aria-label="Interactive topology, arrow keys pan, plus and minus zoom, Home fits">'
        f'{_graph(events, links, indices, entities)}</div>'
        '<p class="legend"><span><i class="swatch" aria-hidden="true"></i>Recorded event</span>'
        '<span><i class="swatch negative-swatch" aria-hidden="true"></i>Negative event</span>'
        '<span><i class="swatch revision-swatch" aria-hidden="true"></i>Supersession</span>'
        '<span>→ Explicit recorded relationship only</span></p>'
        '<p class="muted small">Pan with arrows or drag empty space; use +/− to zoom. '
        'Evidence Trace is the native table alternative; view selection and filters are shared.</p></section>'
        '<details class="scope-info"><summary>Scope and evidence limitations</summary>'
        f'<p>Project: {project}; entity filter: {paths}.</p>'
        f'<p>Observed: {_display(projection["observed_at"])} · snapshot capture time unknown.</p>'
        f'<p>{projection["shown"]} shown / {projection["total_matching"]} matching; '
        f'{projection["omitted_by_limit"]} omitted by row limit, {projection["omitted_by_budget"]} by byte budget.</p>'
        f'<p>Recorded evidence markers: {projection["recorded_evidence_shown"]} shown, '
        f'{projection["recorded_evidence_omitted"]} omitted. Markers do not verify decisions.</p>'
        '<p>Trusted detached snapshot only. Repository provenance, current applicability, correctness and decision-chain '
        'integrity are unverified. SQLite bounded quick check does not establish index/table agreement or uniqueness.</p>'
        '<ul><li>Recorded reasons, actor labels and links are assertions, not verified facts.</li>'
        '<li>Revisit conditions are recorded text, not evaluated. Missing history is not approval.</li>'
        '<li>Unresolved, unselected and foreign references remain unresolved; raw target identifiers are not displayed.</li>'
        '<li>Projection and field omissions are labeled. Search only covers this bounded projection.</li></ul></details>'
        '</section><aside id="inspector" class="inspector" aria-label="Selected record inspector" hidden>'
        '<div class="inspector-head"><div><p class="eyebrow">Record inspector</p>'
        '<h2 id="inspector-title" tabindex="-1">No record selected</h2>'
        '<p id="selection-state" class="inspector-status">No selection</p></div></div>'
        '<button id="view-trace" type="button">Back to selected record</button>'
        '<div id="selected-filter" class="warning" hidden>Selected record hidden by a filter in this projection. '
        '<button id="reveal-selected" type="button">Temporarily reveal record</button></div>'
        '<div id="inspector-content"></div><p class="scope-info">Recorded data only · '
        'Verification not run · Repository provenance unverified</p></aside>'
        f'</main><script>{_SCRIPT}</script></body></html>'
    )
    encoded = document.encode("utf-8")
    if len(encoded) > MAX_HTML_BYTES:
        raise ExplorerRenderError("Explorer HTML exceeds the render byte budget.")
    return encoded
