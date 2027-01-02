"""One rule for which attempt a verdict is about.

Every reader and writer that connects two events uses this module, so they
cannot disagree. The contract is in docs/design/verdict-attribution.md:

1. An explicit verdict (``reject`` / ``revert``) is recorded fact about itself.
   What it says about any other row is an inference, and is labeled as one.
2. Differently named projects never affect each other. When only one side is
   labeled the connection is unknown, and a guess never changes a status.
3. A supersede re-opens the verdict it names and nothing else. One that names
   nothing must come after the verdict by date and by write order.
4. A ``reject`` stands until a supersede names it. Later changes do not clear it.
5. A row dated in the future, or unreadably, is placed by the order it was
   written in.
6. Outside an explicit link, an event affects only its own entity and project.

Pure functions over event dicts: no I/O and no model calls. Rows may carry
``WRITE_SEQ`` (SQLite's rowid); without it, nothing that needs the write order
is inferred.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable, Mapping, Sequence
from itertools import accumulate
from typing import NamedTuple

WRITE_SEQ = "_write_seq"

# Change types that represent the removal/teardown of an entity. ``reject``
# counts because the standing verdict on a rejected path is negative.
REMOVAL_CHANGE_TYPES: frozenset[str] = frozenset(
    {"remove", "delete", "index_remove", "revert", "reject"}
)

# Verdicts someone stated outright, rather than ones inferred from a teardown.
EXPLICIT_VERDICT_CHANGE_TYPES: frozenset[str] = frozenset({"revert", "reject"})

# Removals that can close an earlier attempt. ``reject`` is absent on purpose:
# it records an option that was decided against, often without being written,
# so nothing in the row says which earlier change (if any) it refers to.
CLOSING_CHANGE_TYPES: frozenset[str] = REMOVAL_CHANGE_TYPES - {"reject"}


def project_of(event: Mapping) -> str:
    """The event's project label, or ``""`` when it has none."""
    return event.get("project") or ""


def projects_conflict(a: str, b: str) -> bool:
    """True when both sides are labeled and the labels differ."""
    return bool(a) and bool(b) and a != b


def written_after(later: Mapping, earlier: Mapping) -> bool:
    """True when the write order is known and puts ``later`` second."""
    a, b = later.get(WRITE_SEQ), earlier.get(WRITE_SEQ)
    return a is not None and b is not None and a > b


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


def link_holds(supersede: Mapping, target: Mapping) -> bool:
    """Whether an explicit supersede link is one the contract accepts.

    The supersede must sit on the target's entity or a dotted parent of it. New
    links also need equal labels. Releases up to 0.3.22 stored whatever they
    were given, and history is append-only, so readers still accept a link with
    one label missing and skip links between entities or named projects.
    """
    return (
        supersede["change_type"] == "supersede"
        and bool(target["id"])
        and supersede.get("supersedes") == target["id"]
        and supersede["id"] != target["id"]
        and matches_dotted_entity_query(target["entity_path"], supersede["entity_path"])
        and not projects_conflict(project_of(supersede), project_of(target))
    )


def dotted_parents(entity_path: str) -> list[str]:
    """Every shorter path whose dotted prefix covers ``entity_path``."""
    return [entity_path[:i] for i, c in enumerate(entity_path) if c == "." and i]


def place_undated(dated: Sequence[dict], undated: Iterable[dict]) -> list[dict]:
    """``dated`` events with the ones whose date says nothing slotted in.

    A date in the future, or one nobody can read, came from a wrong clock or a
    bad import. It cannot order the event, so the order it was written in does:
    it goes right after the last event of its own entity written before it. Other
    entities are ignored, so an entity reads the same alone and in its parent.
    """
    own: dict[str, list[dict]] = {}
    for event in dated:
        own.setdefault(event["entity_path"], []).append(event)
    # For each position, the lowest write order from there on. It never falls,
    # so a binary search finds the last event written before a given one.
    lowest = {
        path: list(accumulate((e[WRITE_SEQ] for e in reversed(events)), min))[::-1]
        for path, events in own.items()
    }
    before: dict[int, list[dict]] = {}
    after: dict[int, list[dict]] = {}
    alone: list[dict] = []
    for event in sorted(undated, key=lambda e: e[WRITE_SEQ]):
        path = event["entity_path"]
        if path not in own:
            alone.append(event)
        elif slot := bisect_left(lowest[path], event[WRITE_SEQ]):
            after.setdefault(id(own[path][slot - 1]), []).append(event)
        else:
            before.setdefault(id(own[path][0]), []).append(event)
    return [
        placed for event in dated
        for placed in (*before.get(id(event), ()), event, *after.get(id(event), ()))
    ] + alone


def explicit_reopeners(
    events: Iterable[dict], by_id: Mapping[str, dict]
) -> dict[str, dict]:
    """Map each event named by a valid supersede to the first one naming it.

    First means written first. An id settles the order by itself, so dates are
    not consulted and every reader picks the same supersede.
    """
    first: dict[str, dict] = {}
    for event in events:
        if event["change_type"] == "supersede" and event.get("supersedes"):
            target = by_id.get(event["supersedes"])
            if target is not None and link_holds(event, target):
                known = first.get(target["id"])
                if known is None or (event.get(WRITE_SEQ) or 0) < (known.get(WRITE_SEQ) or 0):
                    first[target["id"]] = event
    return first


def find_reopeners(
    ordered: Sequence[dict], by_id: Mapping[str, dict], links: Iterable[dict] = ()
) -> dict[str, dict]:
    """Map each re-opened event id to the supersede that re-opened it.

    ``links`` are supersedes stored on a parent entity. They count by id only.
    """
    supersedes = [e for e in ordered if e["change_type"] == "supersede"]
    return add_unnamed(ordered, explicit_reopeners([*supersedes, *links], by_id))


def add_unnamed(ordered: Sequence[dict], reopeners: Mapping[str, dict]) -> dict[str, dict]:
    """``reopeners`` plus what supersedes without an id re-open.

    Only imported or hand-written rows lack one. Each re-opens the most recent
    removal on the same path and project that came before it. That takes a known
    write order: without one, nothing is cleared.
    """
    found = dict(reopeners)
    if all(e.get("supersedes") for e in ordered if e["change_type"] == "supersede"):
        return found
    removals: dict[tuple[str, str], list[dict]] = {}
    for event in ordered:
        key = (event["entity_path"], project_of(event))
        if event["change_type"] in REMOVAL_CHANGE_TYPES:
            removals.setdefault(key, []).append(event)
        elif event["change_type"] == "supersede" and not event.get("supersedes"):
            for removal in reversed(removals.get(key, [])):
                if written_after(event, removal):
                    if removal["id"]:
                        found.setdefault(removal["id"], event)
                    break
    return found


def standing_of(
    events: Sequence[dict], reopeners: Mapping[str, dict], by_id: Mapping[str, dict]
) -> tuple[str, dict | None]:
    """The status of one entity in one project, and the event that decides it.

    The most recent verdict still standing wins. A ``reject`` stands until a
    supersede names it: a later change does not say which rejection it overrides,
    so it clears none. A removal or ``revert`` stands until something live
    follows it, because the entity is visibly back.
    """
    live: dict | None = None
    reopened_by: dict | None = None
    for event in reversed(events):
        kind = event["change_type"]
        if kind in REMOVAL_CHANGE_TYPES:
            reopener = reopeners.get(event["id"])
            if reopener is None and (kind == "reject" or live is None):
                return "reverted", event
            if live is None:
                reopened_by = reopened_by or reopener
        elif kind == "supersede":
            named = by_id.get(event.get("supersedes") or "")
            if live is None and (named is None or link_holds(event, named)):
                reopened_by = reopened_by or event
        elif live is None:
            live = event
    if reopened_by is not None:
        return "reopened", reopened_by
    return ("active", live) if live is not None else ("no_history", None)


def closers_of(ordered: Sequence[dict]) -> dict[int, dict]:
    """Map each attempt's index to the next removal that could have closed it.

    One backward pass. ``ordered`` must hold a single path and project.
    """
    closers: dict[int, dict] = {}
    nearest: dict | None = None
    for i in range(len(ordered) - 1, -1, -1):
        kind = ordered[i]["change_type"]
        if kind in CLOSING_CHANGE_TYPES:
            nearest = ordered[i]
        elif nearest is not None and kind not in REMOVAL_CHANGE_TYPES:
            closers[i] = nearest
    return closers


def possible_closers(ordered: Sequence[dict]) -> dict[int, dict]:
    """Like :func:`closers_of`, but between a labeled and an unlabeled event.

    Whether the two share a project is unknown, so callers report the pair at
    the lowest confidence. ``ordered`` must hold a single path.
    """
    closers: dict[int, dict] = {}
    labeled: dict | None = None
    unlabeled: dict | None = None
    for i in range(len(ordered) - 1, -1, -1):
        kind, project = ordered[i]["change_type"], project_of(ordered[i])
        if kind in CLOSING_CHANGE_TYPES:
            labeled, unlabeled = (ordered[i], unlabeled) if project else (labeled, ordered[i])
        elif kind not in REMOVAL_CHANGE_TYPES:
            nearest = unlabeled if project else labeled
            if nearest is not None:
                closers[i] = nearest
    return closers


Stream = tuple[str, str]  # (entity path, project label)


def split_streams(events: Sequence[dict]) -> dict[Stream, list[dict]]:
    """Split events by exact entity and project, keeping their order.

    One stream is the largest set in which an event can affect another without
    naming it. A sibling entity or another project is a different stream.
    """
    keys = {(e["entity_path"], e["project"]) for e in events}
    if len(keys) == 1:  # the common case, worth not copying row by row
        path, project = keys.pop()
        return {(path, project or ""): list(events)}
    streams: dict[Stream, list[dict]] = {}
    for event in events:
        streams.setdefault((event["entity_path"], project_of(event)), []).append(event)
    return streams


def closed_attempt(ordered: Sequence[dict], verdict: Mapping) -> dict | None:
    """The one earlier attempt ``verdict`` can be said to have closed, if any.

    Nothing for a ``reject``, and nothing for a ``revert`` after several attempts.
    """
    if verdict["change_type"] not in CLOSING_CHANGE_TYPES:
        return None
    stream = split_streams(ordered)[verdict["entity_path"], project_of(verdict)]
    closed = [
        stream[i] for i, closer in closers_of(stream).items()
        if closer is verdict and stream[i]["change_type"] != "supersede"
    ]
    if not closed or (verdict["change_type"] == "revert" and len(closed) > 1):
        return None
    return closed[0]


class Standing(NamedTuple):
    """Where an entity stands, and the event and project that decide it."""

    status: str
    event: dict | None
    project: str
    shared: bool  # more than one project label on record, so say which


def entity_standing(
    entity_path: str,
    ordered: Sequence[dict],
    reopeners: Mapping[str, dict],
    by_id: Mapping[str, dict],
) -> Standing:
    """Where ``entity_path`` stands, given its events and its children's.

    The most recent standing verdict speaks for the whole, whichever project or
    child it is in: activity elsewhere cannot clear it. A child's plain removal
    is not such a verdict. Dropping a column is routine and rejects nothing about
    the table. With none standing, the stream with the latest event speaks.
    """
    streams = split_streams(ordered)
    position = {id(e): i for i, e in enumerate(ordered)} if len(streams) > 1 else {}
    shared = len({project for _, project in streams}) > 1
    best = Standing("no_history", None, "", shared)
    best_rank = (False, -1)
    for (path, project), events in streams.items():
        status, event = standing_of(events, reopeners, by_id)
        stands = (
            status == "reverted"
            and event is not None
            and (path == entity_path or event["change_type"] in EXPLICIT_VERDICT_CHANGE_TYPES)
        )
        rank = (stands, position.get(id(event if stands else events[-1]), 0))
        if rank > best_rank:
            best, best_rank = Standing(status, event, project, shared), rank
    return best
