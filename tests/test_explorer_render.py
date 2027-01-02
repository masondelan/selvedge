"""Renderer-only controls also exercise this path on the Python floor.

The detached snapshot CLI has its own integration suite. This synthetic
projection tests presentation semantics without SQLite deserialize or file I/O.
"""
from __future__ import annotations

from copy import deepcopy
from html.parser import HTMLParser
from shutil import which
from subprocess import run

import pytest

from selvedge import explorer_render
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


def test_search_control_responsive_flex_rule_is_rendered():
    """Guard the responsive rule; measured layout belongs to browser QA."""
    document = render_explorer_html(_projection([_row(1)], []))
    assert b".controls>.search-control{flex:1 1 240px;min-width:min(100%,240px)}" in document
    assert b".search-control{flex:1;min-width:150px}" not in document


def test_sticky_table_header_scroll_padding_is_rendered():
    """Guard the focus-scroll clearance rule; native behavior belongs to browser QA."""
    document = render_explorer_html(_projection([_row(1)], []))
    assert b".enhanced .table-wrap{max-height:64vh;overflow:auto;scroll-padding-block-start:4rem}" in document
    assert b".enhanced .table-wrap thead{position:sticky;top:0;z-index:1}" in document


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


class SearchValues(HTMLParser):
    """Extract the actual marked DOM values used by the browser search index."""

    def __init__(self):
        super().__init__()
        self.record = None
        self.active = None
        self.buffer = []
        self.values = {}

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "tr" and "data-record" in attrs:
            self.record = attrs["data-record"]
            self.values[self.record] = []
        if self.record is not None and "data-search-value" in attrs:
            assert self.active is None
            self.active = tag
            self.buffer = []

    def handle_data(self, data):
        if self.active is not None:
            self.buffer.append(data)

    def handle_endtag(self, tag):
        if self.active == tag:
            self.values[self.record].append("".join(self.buffer))
            self.active = None
        if tag == "tr":
            self.record = None


def test_search_index_is_actual_recorded_values_only():
    rows = [_row(3), _row(2), _row(1)]
    rows[1]["reasoning"] = "Evidence content unavailable here"
    rows[0]["reasoning"] = "split"
    rows[0]["constraint"] = "phrase"
    document = render_explorer_html(_projection(rows, []))
    parser = SearchValues()
    parser.feed(document.decode())
    assert list(parser.values) == ["0", "1", "2"]
    query = "evidence content unavailable here"
    assert [key for key, values in parser.values.items()
            if any(query in value.lower() for value in values)] == ["1"]
    assert all("Decision chain not checked." not in value for values in parser.values.values() for value in values)
    assert all("Not recorded" not in value for values in parser.values.values() for value in values)
    assert all("split phrase" not in value for value in parser.values["0"])
    assert any(value == "event-3" for value in parser.values["0"])
    assert any(value == "modify" for value in parser.values["0"])
    assert any(value == "synthetic agent" for value in parser.values["0"])
    assert any(value == "2027-01-01" for value in parser.values["0"])
    # With no recorded match, the same caveat can still be visible as UI text
    # without becoming part of the actual search-value index.
    rows[1]["reasoning"] = "Other recorded reason"
    clean_parser = SearchValues()
    clean_parser.feed(render_explorer_html(_projection(rows, [])).decode())
    assert not any(query in value.lower() for values in clean_parser.values.values() for value in values)


def test_comparison_fields_labels_and_exact_exception_markup():
    older = _row(1, "reject")
    older["reasoning"] = "Original recorded reason"
    older["truncated_fields"] = ["reasoning", "constraint"]
    newer = _row(2, "supersede", revision="selected_explicit")
    newer["reasoning"] = "Later recorded reason"
    newer["stale_when"] = ""
    projection = _projection([newer, older], [
        {"from": "event-2", "to": "event-1", "kind": "recorded_supersession"},
    ])
    document = render_explorer_html(projection)
    tags = _parse(document)
    ids = {a["id"]: a for _, a in tags if "id" in a}
    assert "hidden" in ids["exception-panel"]
    assert ids["dismiss-exception"]["type"] == "button"
    assert "disabled" in ids["match-prev"] and "disabled" in ids["match-next"]
    assert ids["match-position"]["role"] == "status"
    assert ids["applied-filters"]["id"] == "applied-filters"
    assert b"Applied filters unchanged" in document
    assert b"reject \xc2\xb7 2026-12-26T01:01:00.000000Z \xc2\xb7 ID" in document
    assert b"supersede \xc2\xb7 2026-12-26T01:02:00.000000Z \xc2\xb7 ID" in document
    fields = [attrs for tag, attrs in tags if tag == "p" and "data-field" in attrs]
    by_key = {key: [a for a in fields if a["data-field"] == key] for key in
              ("reasoning", "constraint", "stale_when", "expires_when", "revisit_after", "record_id", "timestamp")}
    assert all(len(items) == 2 for items in by_key.values())
    assert [a["data-clipped"] for a in by_key["reasoning"]] == ["false", "true"]
    assert [a["data-clipped"] for a in by_key["constraint"]] == ["false", "true"]
    assert [a["data-missing"] for a in by_key["stale_when"]] == ["true", "false"]
    assert all(a["data-missing"] == "true" and "data-search-value" not in a for a in by_key["expires_when"])


def test_exact_javascript_search_navigation_and_exception_policy():
    """Run actual pure browser policy in Node when the dev runtime is present.

    This is not a browser, DOM, keyboard, or accessibility acceptance test.
    The product HTML requires no Node installation or runtime dependency.
    """
    node = which("node")
    if node is None:
        pytest.skip("optional JavaScript dev runtime not installed")
    policy = explorer_render._SCRIPT.split("// BEGIN pure search and exception policy", 1)[1].split(
        "// END pure search and exception policy", 1
    )[0]
    controls = r"""
const assert = require("node:assert/strict");
const records = [
 {key:"0",category:"revision",entity:"0",values:["tsv accepted","split","phrase"]},
 {key:"1",category:"negative",entity:"0",values:["csv default","evidence content unavailable here"]},
 {key:"2",category:"other",entity:"1",values:["tsv supported"]},
 {key:"3",category:"negative",entity:"0",values:["tsv rejected"]}
];
const filters = {query:"tsv",category:"negative",entity:"0",hide:true};
const state = filterRecords(records,filters.query,filters.category,filters.entity,filters.hide);
assert.deepEqual([...state.baseVisible],["3"]);
assert.deepEqual(state.matchKeys,["3"]);
assert.deepEqual([...state.matching],["3"]);
const reveal = visibleWithException(state.baseVisible,"1");
assert.deepEqual([...reveal.visible],["3","1"]);
assert.equal(reveal.exception,"1");
assert.deepEqual([...state.baseVisible],["3"]);
assert.deepEqual(state.matchKeys,["3"]); // exception is not a match
const replace = visibleWithException(state.baseVisible,"0");
assert.deepEqual([...replace.visible],["3","0"]); // one exact exception, not cumulative
assert.deepEqual([...visibleWithException(state.baseVisible,null).visible],["3"]); // dismiss
assert.equal(visibleWithException(state.baseVisible,"3").exception,null); // no longer necessary
assert.deepEqual(filters,{query:"tsv",category:"negative",entity:"0",hide:true});
assert.deepEqual(filterRecords(records,"evidence content unavailable here","all","all",false).matchKeys,["1"]);
assert.deepEqual(filterRecords(records.slice(0,1),"evidence content unavailable here","all","all",false).matchKeys,[]);
assert.deepEqual(filterRecords(records,"split phrase","all","all",false).matchKeys,[]);
assert.deepEqual(filterRecords(records,"","all","all",true).matchKeys,[]);
assert.deepEqual([...filterRecords(records,"tsv","all","all",false).baseVisible],["0","1","2","3"]);
assert.deepEqual([...filterRecords(records,"tsv","all","all",true).baseVisible],["0","2","3"]);
assert.equal(nextMatchKey([],null,1),null);
assert.equal(nextMatchKey([],null,-1),null);
assert.equal(nextMatchKey(["3"],null,1),"3");
assert.equal(nextMatchKey(["3"],"3",-1),"3");
assert.equal(nextMatchKey(["0","2","3"],null,1),"0");
assert.equal(nextMatchKey(["0","2","3"],null,-1),"3");
assert.equal(nextMatchKey(["0","2","3"],"3",1),"0");
assert.equal(nextMatchKey(["0","2","3"],"0",-1),"3");
assert.equal(nextMatchKey(["0","2","3"],"2",1),"3");
assert.equal(nextMatchKey(["0","2","3"],"2",-1),"0");
"""
    result = run([node, "-e", policy + controls], capture_output=True, text=True, timeout=15, check=False)
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_exact_javascript_topology_camera_policy():
    """Exercise actual camera and switch source; synthetic geometry, not a browser."""
    node = which("node")
    if node is None:
        pytest.skip("optional JavaScript dev runtime not installed")
    script = explorer_render._SCRIPT
    policy = script.split("// BEGIN pure topology camera policy", 1)[1].split(
        "// END pure topology camera policy", 1
    )[0]
    methods = "function viewport() {" + script.split("function viewport() {", 1)[1].split(
        "for (const control of [search, kind, entity, hide])", 1
    )[0]
    switch = "function switchView(next) {" + script.split("function switchView(next) {", 1)[1].split(
        "function reveal(", 1
    )[0]
    controls = r"""
const assert = require("node:assert/strict");
const near = (a,b) => assert.ok(Math.abs(a-b) < 1e-6, a+" vs "+b);
const aspect = (v,s) => near(v[2]/v[3],s[0]/s[1]);
const inside = (v,c) => c[0] >= v[0]-1e-6 && c[1] >= v[1]-1e-6 &&
    c[0]+c[2] <= v[0]+v[2]+1e-6 && c[1]+c[3] <= v[1]+v[3]+1e-6;
const layouts = [
  {world:[0,0,580,166040],card:[38,82+166*999,192,92]},
  {world:[0,0,300040,330],card:[38+300*999,82,192,92]},
  {world:[0,0,580,330],card:[38,82,192,92]}
];
for (const size of [[364,340],[440,480],[620,550]]) {
  for (const {world,card} of layouts) {
    const fit = cameraFit(world,size,world);
    aspect(fit,size); assert.ok(inside(fit,world));
    const focused = cameraFocus(world,size,fit,card);
    aspect(focused,size); assert.ok(inside(focused,card));
    assert.ok(cameraScale(focused,size) >= 1-1e-6);
    const force = cameraFocus(world,size,fit,card,true);
    assert.ok(inside(force,card));
    const out = cameraAt(world,size,cameraCenter(focused),cameraScale(focused,size)*.8);
    const back = cameraAt(world,size,cameraCenter(out),cameraScale(out,size)/.8);
    near(cameraScale(back,size),cameraScale(focused,size));
    aspect(out,size); aspect(back,size);
  }
}
const wide = [0,0,300040,330], size = [364,340], middleCard = [1200,82,192,92];
const clipped = cameraAt(wide,size,[1410,128],2);
assert.ok(!inside(clipped,middleCard));
assert.ok(inside(cameraFocus(wide,size,clipped,middleCard),middleCard));
const centered = cameraAt(wide,size,[2000,165],1);
const moved = cameraAt(wide,size,[2048,165],1);
near(moved[0]-centered[0],48); near(cameraScale(moved,size),1);
const tiny = [80,50], smallCard = [38,82,192,92];
const tinyFocus = cameraFocus(layouts[2].world,tiny,cameraFit(layouts[2].world,tiny,layouts[2].world),smallCard,true);
assert.ok(inside(tinyFocus,smallCard)); aspect(tinyFocus,tiny);

// Actual camera and switch functions from the rendered script, with synthetic geometry only.
let bounds = layouts[0].world, view = [...bounds], fitContent = bounds, lastViewport = null,
    fitMode = false, drag = null, topology = false;
let selected = "0", visible = new Set(["0"]), hidden = false, otherHidden = false, graphSize = [364,340];
const controls = new Map();
const byId = id => {
  if (!controls.has(id)) controls.set(id,{hidden:false,textContent:"",setAttribute(){}});
  return controls.get(id);
};
const nodes = [{dataset:{x:"38",y:String(82+166*999)},hasAttribute:()=>hidden},
    {dataset:{x:"38",y:"82"},hasAttribute:()=>otherHidden}];
const rows = [{scrollIntoView(){}}];
const graph = {getBoundingClientRect:()=>({width:graphSize[0],height:graphSize[1]}),
  setAttribute(name,value){assert.equal(name,"viewBox"); assert.ok(value.split(" ").every(x=>Number.isFinite(Number(x))));}};
function paintGraph(){}
switchView(true); assert.ok(inside(view,layouts[0].card)); near(cameraScale(view,graphSize),1);
assert.match(byId("zoom-level").textContent,/% of last fit$/);
fit(); assert.ok(cameraScale(view,graphSize)<.01); assert.equal(fitMode,true);
graphSize = [440,480]; syncCameraViewport(); assert.equal(fitMode,true);
assert.ok(inside(view,layouts[0].card)); assert.ok(cameraScale(view,graphSize)<.01);
hidden = true; const before = [...view]; centerNode("0",true); assert.deepEqual(view,before);
hidden = false; centerNode("0",true); assert.ok(inside(view,layouts[0].card));
near(cameraScale(view,graphSize),1); assert.equal(fitMode,false);
graphSize = [620,550]; syncCameraViewport(); near(cameraScale(view,graphSize),1); aspect(view,graphSize);
switchView(false); assert.equal(viewport(),null);
hidden = true; visible = new Set(["1"]); switchView(true);
assert.ok(inside(view,[38,82,192,92])); assert.equal(fitMode,true);
assert.ok(!inside(view,layouts[0].card));
// Direct filter recovery: an existing offscreen camera must fit the surviving card.
hidden = false; centerNode("0",true); hidden = true;
fitIfNoVisibleCards(); assert.ok(inside(view,[38,82,192,92]));
// Do not reset an intentional pan when a surviving card still intersects.
const beforePan = [...view]; fitIfNoVisibleCards(); assert.deepEqual(view,beforePan);
// A narrow resize can remove the last visible card even with an unchanged
// center and scale. Recover the shown subset, never reveal the hidden selection.
bounds = wide; nodes[0].dataset.x = "299738"; nodes[0].dataset.y = "82";
const shownCard = [38,82,192,92];
const overlaps = (v,c) => c[0] < v[0]+v[2] && c[0]+c[2] > v[0] &&
    c[1] < v[1]+v[3] && c[1]+c[3] > v[1];
graphSize = [620,550]; setCamera(cameraAt(bounds,graphSize,[515,165],1),graphSize);
assert.deepEqual(view,[205,-110,620,550]); assert.ok(overlaps(view,shownCard));
const selectedBeforeResize = selected, visibleBeforeResize = [...visible];
graphSize = [364,340]; syncCameraViewport();
assert.ok(inside(view,shownCard)); assert.equal(fitMode,true);
assert.equal(selected,selectedBeforeResize); assert.deepEqual([...visible],visibleBeforeResize);
assert.equal(nodes[0].hasAttribute("hidden"),true); assert.equal(nodes[1].hasAttribute("hidden"),false);
// Widening after recovery retains the shown subset's fit.
graphSize = [620,550]; syncCameraViewport();
assert.ok(inside(view,shownCard)); assert.equal(fitMode,true);
// A resize that preserves positive overlap must retain center, scale and pan.
setCamera(cameraAt(bounds,graphSize,[340,165],1),graphSize);
graphSize = [364,340]; syncCameraViewport();
assert.deepEqual(view,[158,-5,364,340]); assert.ok(overlaps(view,shownCard)); assert.equal(fitMode,false);
graphSize = [620,550]; syncCameraViewport();
assert.deepEqual(view,[30,-110,620,550]); assert.equal(fitMode,false);
// With nothing shown, do not fit a hidden card or alter filters/selection.
otherHidden = true; visible = new Set();
setCamera(cameraAt(bounds,graphSize,[515,165],1),graphSize);
graphSize = [364,340]; syncCameraViewport();
assert.deepEqual(view,[333,-5,364,340]); assert.equal(fitMode,false);
graphSize = [620,550]; syncCameraViewport();
assert.deepEqual(view,[205,-110,620,550]); assert.equal(fitMode,false);
assert.equal(selected,selectedBeforeResize); assert.deepEqual([...visible],[]);
assert.equal(nodes[0].hasAttribute("hidden"),true); assert.equal(nodes[1].hasAttribute("hidden"),true);
"""
    result = run([node, "-e", policy + methods + switch + controls], capture_output=True, text=True,
                 timeout=15, check=False)
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_exact_javascript_canvas_keyboard_modifier_passthrough():
    """Exercise the actual listener; browser shortcut semantics remain external."""
    node = which("node")
    if node is None:
        pytest.skip("optional JavaScript dev runtime not installed")
    script = explorer_render._SCRIPT
    listener = 'canvas.addEventListener("keydown", e => {' + script.split(
        'canvas.addEventListener("keydown", e => {', 1
    )[1].split("\n  });", 1)[0] + "\n});"
    controls = r"""
const assert = require("node:assert/strict");
let handler, calls = [], view = [10,20,200,100];
const original = [...view];
const canvas = {addEventListener(type,fn){assert.equal(type,"keydown");handler=fn;}};
function setView(...next){calls.push(["pan",...next]);view=next;}
function zoom(factor){calls.push(["zoom",factor]);view=[view[0],view[1],view[2]*factor,view[3]*factor];}
function fit(){calls.push(["fit"]);view=[0,0,1000,600];}
function key(name,options={}) {
  let prevented = 0, stopped = 0, immediate = 0;
  calls = []; view = [...original];
  handler({key:name,target:canvas,ctrlKey:false,metaKey:false,altKey:false,shiftKey:false,
    preventDefault(){prevented++;},stopPropagation(){stopped++;},
    stopImmediatePropagation(){immediate++;},...options});
  return {prevented,stopped,immediate,calls,view};
}
function untouched(name,options={}) {
  const result = key(name,options);
  assert.deepEqual(result,{prevented:0,stopped:0,immediate:0,calls:[],view:original});
}
function handled(name,call,options={}) {
  const result = key(name,options);
  assert.equal(result.prevented,1); assert.equal(result.stopped,0); assert.equal(result.immediate,0);
  assert.deepEqual(result.calls,[call]); assert.notDeepEqual(result.view,original);
}
"""
    assertions = r"""
for (const modifier of ["ctrlKey","metaKey","altKey"]) {
  for (const name of ["=","+","-","ArrowLeft","ArrowRight","ArrowUp","ArrowDown","Home"])
    untouched(name,{[modifier]:true});
}
untouched("+",{ctrlKey:true,metaKey:true,shiftKey:true});
untouched("=",{target:{}}); untouched("Tab"); untouched("0",{metaKey:true});
handled("=",["zoom",.8]);
handled("+",["zoom",.8],{shiftKey:true});
handled("-",["zoom",1.25]);
handled("ArrowLeft",["pan",-14,20,200,100]);
handled("ArrowRight",["pan",34,20,200,100]);
handled("ArrowUp",["pan",10,8,200,100]);
handled("ArrowDown",["pan",10,32,200,100]);
handled("Home",["fit"]);
"""
    result = run([node, "-e", controls + listener + assertions], capture_output=True, text=True,
                 timeout=15, check=False)
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_exact_javascript_pointer_drag_ownership():
    """Actual pointer listener source with deterministic stubs, not a browser."""
    node = which("node")
    if node is None:
        pytest.skip("Node is not installed")
    script = explorer_render._SCRIPT
    listener = 'graph.addEventListener("pointerdown", e => {' + script.split(
        'graph.addEventListener("pointerdown", e => {', 1
    )[1].split('graph.addEventListener("wheel"', 1)[0]
    controls = r"""
const assert = require("node:assert/strict");
const handlers = new Map(), captured = [], moves = [];
class Element {
  constructor(link=false) {this.link=link;}
  closest(selector) {assert.equal(selector, "a"); return this.link ? this : null;}
}
let drag=null, view=[0,0,620,550], failCapture=false;
const graph = {
  addEventListener(type, fn) {handlers.set(type,fn);},
  setPointerCapture(id) {if (failCapture) throw new Error("not active"); captured.push(id);},
  getBoundingClientRect() {return {width:620,height:550};}
};
function cameraScale() {return 1;}
function setView(...next) {moves.push(next); view=next;}
function emit(type,id,options={}) {
  handlers.get(type)({pointerId:id,isPrimary:true,pointerType:"mouse",button:0,
    target:new Element(),clientX:10,clientY:20,...options});
}
function owner(id) {assert.equal(drag?.id ?? null,id);}
"""
    assertions = r"""
// Only an uncaptured primary press can begin a drag. A secondary finger
// or a second device's primary pointer cannot take over an active owner.
emit("pointerdown",1,{pointerType:"touch"});
owner(1); assert.deepEqual(captured,[1]);
emit("pointermove",1,{clientX:30,clientY:40}); assert.equal(moves.length,1);
emit("pointerdown",2,{pointerType:"touch",isPrimary:false});
emit("pointerdown",3,{pointerType:"pen"});
owner(1); assert.deepEqual(captured,[1]);
emit("pointermove",2,{clientX:99}); emit("pointermove",3,{clientX:99});
assert.equal(moves.length,1);
for (const type of ["pointerup","pointercancel","lostpointercapture"]) {
  emit(type,2); owner(1);
}
emit("pointermove",1,{clientX:50,clientY:60}); assert.equal(moves.length,2);
assert.deepEqual(moves[1],[-40,-40,620,550]);
emit("pointerup",1); owner(null);
emit("pointermove",1,{clientX:80}); assert.equal(moves.length,2);

// Secondary touch alone, right-click, link and non-element never acquire.
for (const o of [{isPrimary:false,pointerType:"touch"},{button:2},
                 {target:new Element(true)},{target:null}]) {
  emit("pointerdown",4,o); owner(null);
}
assert.deepEqual(captured,[1]);

// A failed native capture must not leave a stranded owner.
failCapture=true; emit("pointerdown",5); owner(null); failCapture=false;
for (const [id,type,end] of [[6,"mouse","pointerup"],[7,"pen","pointercancel"],
                              [8,"touch","lostpointercapture"]]) {
  emit("pointerdown",id,{pointerType:type}); owner(id);
  emit("pointermove",id,{clientX:50,clientY:60});
  emit(end,id); owner(null);
  const count=moves.length; emit("pointermove",id,{clientX:90});
  assert.equal(moves.length,count);
}
assert.deepEqual(captured,[1,6,7,8]);
"""
    result = run(
        [node, "-e", controls + listener + assertions],
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr


def test_exact_javascript_filtered_graph_accessibility_visibility():
    """Keep native AX graph groups aligned with the visible projection."""
    node = which("node")
    if node is None:
        pytest.skip("optional JavaScript dev runtime not installed")
    script = explorer_render._SCRIPT
    paint = "function paintGraph() {" + script.split("function paintGraph() {", 1)[1].split(
        "const comparisonFields", 1
    )[0]
    controls = r"""
const assert = require("node:assert/strict");
function attrs() {
  return {attrs:new Map(), toggleAttribute(key,flag){
    if (flag) this.attrs.set(key,""); else this.attrs.delete(key);
  },setAttribute(key,value){this.attrs.set(key,value);},removeAttribute(key){this.attrs.delete(key);}};
}
function card(key) {
  const a = attrs(), n = attrs();
  n.dataset = {record:key,entity:key}; n.classList = {toggle(){}};
  n.querySelector = () => a; n.anchor = a; return n;
}
const nodes = ["0","1","2"].map(card);
const seams = [], labels = [], graph = {}, search = {value:"match"}, matching = new Set(["0"]);
let focused = false, selected = "0", visible = new Set(["0"]), baseVisible = new Set(["0"]),
    exceptionKey = null;
const document = {querySelectorAll:()=>[]}, controls = new Map();
const byId = id => { if(!controls.has(id)) controls.set(id,{}); return controls.get(id); };
function lineage(){return new Set([selected]);}
function assertState(expected) {
  for(const n of nodes) {
    const show = expected.includes(n.dataset.record);
    assert.equal(n.attrs.has("hidden"),!show);
    assert.equal(n.attrs.get("aria-hidden"),show ? undefined : "true");
    assert.equal(n.anchor.attrs.get("tabindex"),show ? "0" : "-1");
    assert.equal(n.anchor.attrs.get("aria-current"),n.dataset.record === selected ? "true" : undefined);
  }
}
paintGraph(); assertState(["0"]);
visible = new Set(["0","1"]); exceptionKey = "1"; paintGraph(); assertState(["0","1"]);
selected = "1"; focused = true; paintGraph(); assertState(["1"]);
focused = false; selected = "0"; visible = new Set(["0","1","2"]); exceptionKey = null;
baseVisible = visible; paintGraph(); assertState(["0","1","2"]);
visible = baseVisible = new Set(); paintGraph(); assertState([]);
"""
    result = run([node, "-e", paint + controls], capture_output=True, text=True,
                 timeout=15, check=False)
    assert result.returncode == 0, (result.stdout, result.stderr)
