"""Every screen must give the same answer about the same history.

Recall, status, blame, diff, stale, the session digest, the edit hook, the
ledger and the Markdown export each used to decide for themselves which events
were connected. Checking them one by one missed the ones that disagreed. This
builds random histories and holds all of them to one brute-force oracle, which
shares no code with selvedge.attribution. Where a screen prints sentences, the
sentences are checked, not only the data behind them.
"""

from __future__ import annotations

import random
import re
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from click.testing import CliRunner

from selvedge import chain
from selvedge import storage as storage_module
from selvedge.cli import cli
from selvedge.exporters.markdown import render_markdown
from selvedge.hooks import pretooluse
from selvedge.hooks.sessionstart import build_digest
from selvedge.ledger import read_ledger, render_ledger, render_review_context
from selvedge.models import ChangeEvent
from selvedge.presenters import blame_payload
from selvedge.storage import SelvedgeStorage, standing_by_path

NOW = datetime.now(timezone.utc).replace(microsecond=0)
# Parents, children and siblings, some differing only in case.
PATHS = ("users", "USERS", "users.email", "USERS.email", "users.email.domain", "users.name")
TEARDOWN = ("remove", "delete", "index_remove", "revert")
LIVE = ("add", "modify")
UNREADABLE = ("!bad", "zzz", "", "2026-13-45T00:00Z", "2026-99-99T00:00:00.000000Z",
              "2026-02-30T00:00:00.000000Z", "2026-01-01T25:61:00.000000Z")
HEADINGS = {"Tried and reverted": "reverted", "Considered and rejected": "rejected",
            "Re-opened": "reopened", "Active decisions": "active"}


@pytest.fixture
def storage(tmp_path, monkeypatch):
    db = tmp_path / "repo" / ".selvedge" / "selvedge.db"
    db.parent.mkdir(parents=True)
    monkeypatch.setenv("SELVEDGE_DB", str(db))
    return SelvedgeStorage(db)


def _stamp(minutes, seconds=0):
    return (NOW + timedelta(minutes=minutes, seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.000000Z")


def _history(rng, projects, *, unreadable=False, tidy=False):
    """Rows in write order. Links are often wrong on purpose, as old stores have them."""
    rows = []
    for i in range(rng.randint(3, 14)):
        kind = rng.choice(["reject", "reject", "revert", "remove", "add", "modify", "supersede", "supersede"])
        minutes = rng.choice([-i, -5, -rng.randint(1, 40), rng.randint(1, 40) if rng.random() < 0.2 else -i])
        when = _stamp(minutes, rng.choice([0, 0, 7]))
        if unreadable and rng.random() < 0.3:
            when = rng.choice(UNREADABLE)
        if tidy:
            when = _stamp(i - 60)
        target = ""
        if kind == "supersede" and rows:
            target = rng.choice([rng.choice(rows)["id"], rng.choice(rows)["id"], "", "pruned", f"e{i}"])
        rows.append({
            "id": f"e{i}", "path": rng.choice(PATHS), "kind": kind, "project": rng.choice(projects),
            "at": when, "target": target, "seq": i,
        })
    return rows


def _store(storage, rows):
    """Insert around the validated writer, with a real chain."""
    with storage._session(immediate=True) as conn:
        for r in rows:
            event = ChangeEvent(
                id=r["id"], entity_path=r["path"], change_type=r["kind"], project=r["project"],
                reasoning=f"why-{r['id']}.", timestamp=r["at"], supersedes=r["target"],
                expires_when="date:2026-01-01" if r["kind"] in ("reject", *TEARDOWN) else "",
            )
            event.timestamp = r["at"]  # the constructor replaces a date it cannot read
            conn.execute(storage._INSERT_SQL, storage._event_row(event))
            chain.append_event_records(conn, [event])


def _covers(parent, child):
    return parent == child or child.lower().startswith(parent.lower() + ".")


class Oracle:
    """The contract, read literally."""

    def __init__(self, rows):
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        self.rows = rows
        self.dated = {r["id"] for r in rows if r["at"] not in UNREADABLE and r["at"] <= now}
        self.by_id = {r["id"]: r for r in rows}
        self.line = []  # each entity's events in order, entity by entity
        for path in PATHS:
            own = [r for r in rows if r["path"] == path]
            line = sorted((r for r in own if r["id"] in self.dated), key=lambda r: (r["at"], r["seq"]))
            for undated in (r for r in own if r["id"] not in self.dated):  # already in write order
                before = [i for i, r in enumerate(line) if r["seq"] < undated["seq"]]
                line.insert(before[-1] + 1 if before else 0, undated)
            self.line += line
        self.named = {}  # verdict id -> the first supersede that validly names it
        self.void = set()
        for s in rows:
            if s["kind"] != "supersede" or not s["target"]:
                continue
            t = self.by_id.get(s["target"])
            if t is None:
                continue
            clash = s["project"] and t["project"] and s["project"] != t["project"]
            if t is s or not _covers(s["path"], t["path"]) or clash:
                self.void.add(s["id"])
            else:
                self.named.setdefault(t["id"], s["id"])
        self.reopened = dict(self.named)
        for at, s in enumerate(self.line):
            if s["kind"] == "supersede" and not s["target"]:
                earlier = [
                    r for r in self.line[:at]
                    if r["kind"] in ("reject", *TEARDOWN) and r["seq"] < s["seq"]
                    and (r["path"], r["project"]) == (s["path"], s["project"])
                ]
                if earlier:
                    self.reopened.setdefault(earlier[-1]["id"], s["id"])

    def status(self, path, project):
        """One entity in one project: its status, and the verdict behind it."""
        own = [r for r in self.line if (r["path"], r["project"]) == (path, project)]
        last_live = max((i for i, r in enumerate(own) if r["kind"] in LIVE), default=-1)
        standing = [
            r for i, r in enumerate(own)
            if r["id"] not in self.reopened
            and (r["kind"] == "reject" or (r["kind"] in TEARDOWN and i > last_live))
        ]
        if standing:
            return "reverted", standing[-1]["id"]
        cleared = [r for r in own[last_live + 1:] if r["id"] not in self.void]
        if cleared:
            return "reopened", ""
        return ("active", "") if last_live >= 0 else ("no_history", "")

    def overall(self, path, rows):
        """What may be said of ``path`` across ``rows``: (statuses, deciding verdicts).

        Dates settle which one. Without dates on all of them, any may come first.
        """
        groups = {(r["path"], r["project"]) for r in rows}
        single = {g: self.status(*g) for g in groups}
        standing = [
            d for (p, _), (s, d) in single.items()
            if s == "reverted" and (p == path or self.by_id[d]["kind"] in ("reject", "revert"))
        ]
        latest = lambda ids: max(ids, key=lambda i: (self.by_id[i]["at"], self.by_id[i]["seq"]))  # noqa: E731
        if standing:
            return {"reverted"}, {latest(standing)} if self.dated >= set(standing) else set(standing)
        if all(r["id"] in self.dated for r in rows):
            last = self.by_id[latest([r["id"] for r in rows])]
            single = {(last["path"], last["project"]): single[last["path"], last["project"]]}
        return {s for s, _ in single.values()}, {d for _, d in single.values()}


def _standing(storage, rows, project=""):
    with storage._session() as conn:
        return standing_by_path(conn, {r["entity_path"] for r in rows}, project)


def _sections(text):
    """{entity: (category, its section's text)} from a rendered Markdown export."""
    found, category = {}, ""
    for block in re.split(r"^(?=##)", text, flags=re.M):
        if block.startswith("## "):
            category = HEADINGS[block[3:].splitlines()[0]]
        elif block.startswith("### "):
            found[block.split("`")[1]] = (category, block)
    return found


CASES = [
    pytest.param(seed, projects, unreadable, id=f"{seed}-{'_'.join(projects)}-{unreadable}")
    for projects in [("",), ("alpha",), ("alpha", "beta"), ("", "alpha", "beta")]
    for unreadable in (False, True)
    for seed in range(100)
]


@pytest.mark.parametrize("seed,projects,unreadable", CASES)
def test_every_surface_agrees_with_the_contract(storage, seed, projects, unreadable):
    rows = _history(random.Random(f"{seed}{projects}"), projects, unreadable=unreadable)
    _store(storage, rows)
    want = Oracle(rows)
    groups = {(r["path"], r["project"]) for r in rows}
    statuses = {g: want.status(*g) for g in groups}
    verdicts = {r["id"]: r for r in rows if r["kind"] in ("reject", "revert")}
    torn = {r["id"] for r in rows if r["kind"] in ("reject", *TEARDOWN)}

    # Recall by path, from a parent, and by text: every verdict is its own exact row.
    by_text = storage.get_prior_attempts(query="why-", limit=1000)
    for asked in PATHS:
        by_path = storage.get_prior_attempts(entity_path=asked, limit=1000)
        under = [v for v in verdicts.values() if _covers(asked, v["path"])]
        for found in (by_path, [r for r in by_text if _covers(asked, r["entity_path"])]):
            mine = {r["id"]: r for r in found if r["id"] in verdicts}
            assert mine.keys() == {v["id"] for v in under}
            for v in under:
                row, word = mine[v["id"]], "rejected" if v["kind"] == "reject" else "reverted"
                assert row["outcome"] == ("reopened" if v["id"] in want.reopened else word)
                assert row["confidence"] == "exact"
                assert row["superseded_by"] == want.reopened.get(v["id"], "")
                assert row["current_status"] == statuses[v["path"], v["project"]][0]

    # Status of one entity in one project.
    for (path, project), (status, decider) in statuses.items():
        got = storage.get_decision_status(path, project=project, exact=True)
        assert got["status"] == status
        if status == "reverted":
            assert got["event_id"] == decider
            assert got["status_line"].endswith(f"why-{decider}.")

    # Status of an entity with its children, across projects. The edit hook
    # blocks on the same answer, and never pairs a reject with an attempt.
    for asked in PATHS:
        family = [r for r in rows if _covers(asked, r["path"])]
        got = storage.get_decision_status(asked)
        allowed, deciders = want.overall(asked, family) if family else ({"no_history"}, {""})
        assert got["status"] in allowed
        if got["status"] != "reverted":
            deciders = set()
        else:
            assert got["event_id"] in deciders
        if asked not in ("users.email", "users.name"):
            continue  # the hook reads lowercase table.column names out of an edit
        decision = pretooluse.evaluate({
            "session_id": "fresh", "cwd": str(storage.db_path.parent.parent),
            "tool_name": "Edit",
            "tool_input": {"file_path": "migrations/1.sql", "old_string": "",
                           "new_string": f"ALTER TABLE t ADD {asked};"},
        })
        block = decision.reason.split(f"entity: {asked}\n")[-1].split("entity:")[0]
        assert (asked in decision.blocked_entities) == (got["status"] == "reverted")
        if got["status"] == "reverted":
            assert f"why-{got['event_id']}." in block
            if want.by_id[got["event_id"]]["kind"] == "reject":
                assert "tried:" not in block and "    rejected" in block

    # The digest lists each entity's deciding verdict once.
    digest = storage.get_reverted_entities(limit=1000)
    assert sorted(r["id"] for r in digest) == sorted(d for s, d in statuses.values() if s == "reverted")
    text = build_digest(storage.db_path, 100_000)
    for r in digest[:5]:
        label = f" (project {r['project']})" if r["project"] else ""
        assert re.search(rf"- {re.escape(r['entity_path'] + label)}( \[.*\])?: why-{r['id']}\.", text)

    # Stale: every verdict here has expired, so exactly the re-opened ones are missing.
    stale = {r["id"] for r in storage.get_stale_decisions(limit=1000)}
    assert stale == torn - want.reopened.keys()

    # Diff and the status trail show valid named links only.
    for path in PATHS:
        for listed in (
            storage.get_entity_history(path, 1000), storage.get_decision_status(path)["trail"],
        ):
            assert {r["id"]: r["superseded_by"] for r in listed if r["superseded_by"]} == {
                t: s for t, s in want.named.items() if t in {r["id"] for r in listed}
            }

    # So does the ledger, and its two printed forms say what each link amounts to.
    report = read_ledger(storage.db_path, [], 1000)
    assert {e["id"]: e["superseded_by"][0] for e in report["events"] if e["superseded_by"]} == want.named
    links = [r for r in rows if r["target"]]
    missing = sum(r["target"] not in want.by_id for r in links)
    for printed in (
        render_ledger(report, max_chars=10**6), render_review_context(report, budget=10**6),
    ):
        assert printed.count("Link ignored") == len(want.void)
        assert printed.count("which is not in this store") == missing
        assert printed.count("Explicitly supersedes event") == len(links) - missing - len(want.void)

    # Blame's status belongs to the row it is printed beside.
    for path in {r["path"] for r in rows}:
        row = blame_payload(storage, path)
        assert row["id"] == [r for r in want.line if r["path"] == path][-1]["id"]
        assert row["status"] == statuses[path, row["project"]][0]

    # A filtered export still files each entity by its whole history, and shows
    # the verdict that decides it with its project.
    for project in {"", *projects}:
        for limit in (1, 3, 1000):
            shown = storage.get_history(project=project, limit=limit)
            exported = _sections(render_markdown(shown, standing=_standing(storage, shown, project)))
            assert exported.keys() == {e["entity_path"] for e in shown}
            for path, (category, section) in exported.items():
                own = [r for r in rows if r["path"] == path and project in ("", r["project"])]
                allowed, deciders = want.overall(path, own)
                kinds = {"rejected" if want.by_id[d]["kind"] == "reject" else "reverted"
                         for d in deciders if d}
                if "no_history" in allowed:  # only a link that re-opened nothing
                    allowed = allowed | {"active"}
                assert category in (kinds if "reverted" in allowed else allowed)
                if "reverted" in allowed:
                    assert any(f"why-{d}." in section for d in deciders)
                    if len({r["project"] for r in own}) > 1:
                        assert "project " in section


@pytest.mark.parametrize("seed", range(60))
def test_an_export_without_the_store_agrees_when_dates_are_sound(storage, seed):
    projects = [("",), ("alpha", "beta")][seed % 2]
    _store(storage, _history(random.Random(seed), projects, tidy=True))
    history = storage.get_history(limit=1000)
    assert render_markdown(history) == render_markdown(
        history, standing=_standing(storage, history)
    )


@pytest.mark.parametrize("seed", range(150))
def test_accepted_links_are_true_and_never_close_a_loop(storage, seed):
    """Old rows hold dangling links. What is written next can complete them."""
    rng = random.Random(seed)
    ids = [f"n{i}" for i in range(7)]
    old = [
        {"id": i, "path": rng.choice(PATHS[:3]), "kind": "supersede", "project": "", "at": _stamp(-9),
         "target": rng.choice(ids), "seq": n}
        for n, i in enumerate(rng.sample(ids, 3))
    ]
    _store(storage, old)
    known = {r["id"]: (r["path"], r["target"]) for r in old}
    for new in [i for i in ids if i not in known]:
        path, target = rng.choice(PATHS[:3]), rng.choice(ids)
        walk, step = [], target
        while step in known and step not in walk:
            walk.append(step)
            step = known[step][1]
        sound = target in known and _covers(path, known[target][0]) and step != new
        event = ChangeEvent(id=new, entity_path=path, change_type="supersede", supersedes=target)
        if sound:
            storage.log_event(event)
            known[new] = (path, target)
        else:
            with pytest.raises(ValueError):
                storage.log_event(event)
    assert storage.count() == len(known)


READERS = {
    "status": lambda s: s.get_decision_status("users.email"),
    "parent status": lambda s: s.get_decision_status("users"),
    "recall": lambda s: s.get_prior_attempts(entity_path="users.email", limit=99),
    "text recall": lambda s: s.get_prior_attempts(query="why", limit=99),
    "blame": lambda s: blame_payload(s, "users.email"),
    "diff": lambda s: s.get_entity_history("users.email"),
    "digest rows": lambda s: s.get_reverted_entities(),
    "stale": lambda s: s.get_stale_decisions(now="2028-01-01T00:00:00Z"),
    "hook": lambda s: pretooluse.evaluate({
        "session_id": "fresh", "cwd": str(s.db_path.parent.parent), "tool_name": "Edit",
        "tool_input": {"file_path": "migrations/1.sql", "old_string": "",
                       "new_string": "ALTER TABLE users ADD COLUMN email TEXT;"}}).reason,
    "digest": lambda s: build_digest(s.db_path, 9999),
    "ledger": lambda s: render_ledger(read_ledger(s.db_path, [])),
    "diff screen": lambda s: CliRunner().invoke(cli, ["diff", "users.email"]).output,
    "recall screen": lambda s: CliRunner().invoke(cli, ["prior-attempts", "users.email"]).output,
    "export": lambda s: CliRunner().invoke(cli, ["export", "--format", "markdown"]).output,
    "export check": lambda s: CliRunner().invoke(
        cli, ["export", "--format", "markdown", "--check", "-o", str(s.db_path) + ".md"]).output,
}


@pytest.mark.parametrize("marker_on,next_on", [
    ("users", "users.email"), ("users.email", "users.email"), ("users", "users.name"),
])
@pytest.mark.parametrize("reader", READERS)
def test_one_answer_comes_from_one_state(tmp_path, monkeypatch, reader, marker_on, next_on):
    """One rejection is swapped for another, in one write, while someone reads.

    Every answer must be true of the store before the swap or after it, never of
    a mix. The swap lands before each query of the read in turn.
    """
    monkeypatch.setenv("SELVEDGE_NO_UPDATE_CHECK", "1")
    opened = storage_module._open_connection
    for turn in range(1, 100):
        db = tmp_path / str(turn) / ".selvedge" / "selvedge.db"
        db.parent.mkdir(parents=True)
        monkeypatch.setenv("SELVEDGE_DB", str(db))
        store = SelvedgeStorage(db)

        def event(event_id, kind, path, minute, target="", store=store):
            return ChangeEvent(
                id=event_id, entity_path=path, change_type=kind, project="alpha",
                timestamp=_stamp(minute), reasoning=f"why-{event_id}", supersedes=target,
                expires_when="date:2026-01-01",
            )

        store.log_event(event("r1", "reject", "users.email", -9))
        before = READERS[reader](store)
        seen = []

        def swap(sql, seen=seen, turn=turn, store=store, event=event):
            if sql.lstrip().upper().startswith(("SELECT", "WITH")):
                seen.append(sql)
                if len(seen) == turn:
                    monkeypatch.setattr(storage_module, "_open_connection", opened)
                    store.log_event_batch([
                        event("m", "supersede", marker_on, -8, "r1"),
                        event("r2", "reject", next_on, -7),
                    ])

        def watched(path, swap=swap):
            conn = opened(path)
            conn.set_trace_callback(swap)
            return conn

        connect = sqlite3.connect

        def watched_read_only(*args, connect=connect, swap=swap, **kwargs):
            conn = connect(*args, **kwargs)
            if kwargs.get("uri"):  # how the export check opens the store
                conn.set_trace_callback(swap)
            return conn

        monkeypatch.setattr(storage_module, "_open_connection", watched)
        monkeypatch.setattr(sqlite3, "connect", watched_read_only)
        during = READERS[reader](store)
        monkeypatch.setattr(storage_module, "_open_connection", opened)
        monkeypatch.setattr(sqlite3, "connect", connect)
        if len(seen) < turn:
            assert turn > 1, "the read was never watched"
            break
        after = READERS[reader](store)
        assert before != after
        assert during in (before, after), f"swapped in before: {seen[turn - 1]}"
