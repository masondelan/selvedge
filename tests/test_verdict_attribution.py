"""One rule decides which attempt a verdict is about.

See docs/design/verdict-attribution.md. Each class below is one clause of the
contract. Cases marked "control" passed before the rule existed and must keep
passing; the rest failed on v0.3.22.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from selvedge.chain import verify_chain
from selvedge.models import ChangeEvent
from selvedge.storage import SelvedgeStorage

NOW = datetime.now(timezone.utc).replace(microsecond=0)


@pytest.fixture
def storage(tmp_path):
    return SelvedgeStorage(tmp_path / "selvedge.db")


def at(**delta) -> str:
    return (NOW + timedelta(**delta)).isoformat()


def log(storage, path, kind, when, why, project="", **extra):
    return storage.log_event(
        ChangeEvent(
            entity_path=path, change_type=kind, timestamp=when,
            reasoning=why, project=project, **extra,
        )
    )


def raw(storage, event_id, path, kind, when, why, project="", supersedes=""):
    """Insert around the validated writer, as an older release could have."""
    with storage._session() as conn:
        conn.execute(
            "INSERT INTO events (id, timestamp, entity_path, change_type, "
            "reasoning, project, supersedes) VALUES (?,?,?,?,?,?,?)",
            (event_id, when, path, kind, why, project, supersedes),
        )


def recall(storage, path, low=False):
    rows = storage.get_prior_attempts(
        entity_path=path, min_confidence="proximity_low" if low else "proximity_high"
    )
    return {r["reasoning"]: (r["outcome"], r["confidence"]) for r in rows}


class TestVerdictIsNotAnAttempt:
    """`exact` is for what was recorded, never for a guess about another row."""

    def test_rejecting_one_option_leaves_the_chosen_one_alone(self, storage):
        log(storage, "cache", "add", at(hours=-3), "use redis")
        log(storage, "cache", "modify", at(hours=-2), "set ttl")
        log(storage, "cache", "reject", at(hours=-1), "rejected memcached")
        assert recall(storage, "cache") == {"rejected memcached": ("rejected", "exact")}
        low = recall(storage, "cache", low=True)
        assert low["use redis"] == low["set ttl"] == ("active", "proximity_low")

    def test_revert_after_several_attempts_does_not_pick_one(self, storage):
        log(storage, "cache", "add", at(hours=-3), "use redis")
        log(storage, "cache", "modify", at(hours=-2), "set ttl")
        log(storage, "cache", "revert", at(hours=-1), "backed out ttl")
        assert recall(storage, "cache") == {"backed out ttl": ("reverted", "exact")}
        assert recall(storage, "cache", low=True)["use redis"] == ("reverted", "proximity_low")

    @pytest.mark.parametrize("attempts,shown", [(1, "attempt 0"), (2, "")])
    def test_status_names_a_reverted_attempt_only_when_there_is_one(self, storage, attempts, shown):
        for i in range(attempts):
            log(storage, "route", "modify", at(hours=i - 9), f"attempt {i}")
        log(storage, "route", "revert", at(hours=-1), "backed out")
        decision = storage.get_decision_status("route")
        named = [e["reasoning"] for e in decision["trail"] if e["id"] == decision["attempt_id"]]
        assert named == ([shown] if shown else [])

    def test_a_closer_dated_before_the_attempt_is_not_nearby(self, storage):
        log(storage, "route", "add", at(days=30), "add, clock ahead")
        log(storage, "route", "revert", at(hours=-1), "reverted")
        assert recall(storage, "route") == {"reverted": ("reverted", "exact")}
        assert recall(storage, "route", low=True)["add, clock ahead"] == ("reverted", "proximity_low")

    def test_revert_of_the_only_attempt_is_inferred_not_exact(self, storage):
        log(storage, "route", "add", at(hours=-2), "ship beta")
        log(storage, "route", "revert", at(hours=-1), "leaked ids")
        assert recall(storage, "route") == {
            "ship beta": ("reverted", "proximity_high"),
            "leaked ids": ("reverted", "exact"),
        }

    def test_control_plain_removal_keeps_the_window_rule(self, storage):
        log(storage, "col", "add", at(hours=-2), "add column")
        log(storage, "col", "remove", at(hours=-1), "drop column")
        assert recall(storage, "col") == {"add column": ("reverted", "proximity_high")}

    @pytest.mark.parametrize("kind", ["add", "modify"])
    def test_a_later_change_does_not_clear_a_rejection(self, storage, kind):
        """A change does not say which rejection it overrides, so it clears none."""
        log(storage, "cache", "reject", at(hours=-2), "rejected memcached")
        log(storage, "cache", kind, at(hours=-1), "set ttl")
        assert storage.get_decision_status("cache")["status"] == "reverted"
        assert [r["reasoning"] for r in storage.get_reverted_entities()] == ["rejected memcached"]
        storage.log_supersede("cache", reasoning="memcached is fine now")
        assert storage.get_decision_status("cache")["status"] == "reopened"
        assert storage.get_reverted_entities() == []

    @pytest.mark.parametrize("kind", ["remove", "delete", "index_remove", "revert"])
    def test_control_a_later_change_does_clear_a_removal(self, storage, kind):
        log(storage, "col", kind, at(hours=-2), "gone")
        log(storage, "col", "add", at(hours=-1), "back again")
        assert storage.get_decision_status("col")["status"] == "active"
        assert storage.get_reverted_entities() == []


class TestProjects:
    """Two differently named projects never affect each other."""

    @pytest.mark.parametrize("kind", ["reject", "revert", "remove", "delete", "index_remove"])
    def test_another_projects_verdict_never_closes_an_attempt(self, storage, kind):
        log(storage, "users.email", "add", at(hours=-2), "alpha adds", "alpha")
        log(storage, "users.email", kind, at(hours=-1), "beta verdict", "beta")
        assert recall(storage, "users.email", low=True)["alpha adds"] == ("active", "proximity_low")

    def test_row_status_belongs_to_the_rows_own_project(self, storage):
        log(storage, "users.email", "add", at(hours=-2), "alpha adds", "alpha")
        log(storage, "users.email", "reject", at(hours=-1), "beta rejects", "beta")
        rows = storage.get_prior_attempts(entity_path="users.email", min_confidence="proximity_low")
        assert {r["project"]: r["current_status"] for r in rows} == {
            "alpha": "active", "beta": "reverted",
        }

    def test_supersede_picks_its_own_projects_verdict(self, storage):
        mine = log(storage, "x", "reject", at(hours=-2), "alpha rejects", "alpha")
        log(storage, "x", "reject", at(hours=-1), "beta rejects", "beta")
        assert storage.log_supersede("x", reasoning="reopen", project="alpha").supersedes == mine.id
        got = recall(storage, "x")
        assert got["alpha rejects"] == ("reopened", "exact")
        assert got["beta rejects"] == ("rejected", "exact")

    @pytest.mark.parametrize("explicit", [False, True])
    def test_supersede_refuses_another_projects_verdict(self, storage, explicit):
        theirs = log(storage, "x", "reject", at(hours=-1), "beta rejects", "beta")
        with pytest.raises(ValueError, match="project 'beta'"):
            storage.log_supersede(
                "x", reasoning="reopen", project="alpha",
                supersedes=theirs.id if explicit else "",
            )
        assert recall(storage, "x") == {"beta rejects": ("rejected", "exact")}

    def test_omitted_project_is_inherited_when_there_is_only_one(self, storage):
        theirs = log(storage, "x", "reject", at(hours=-1), "beta rejects", "beta")
        stored = storage.log_supersede("x", reasoning="reopen")
        assert (stored.supersedes, stored.project) == (theirs.id, "beta")

    @pytest.mark.parametrize("other", ["", "alpha"])
    def test_omitted_project_needs_an_id_when_labels_are_mixed(self, storage, other):
        log(storage, "x", "modify", at(hours=-2), "someone else", other)
        theirs = log(storage, "x", "reject", at(hours=-1), "beta rejects", "beta")
        with pytest.raises(ValueError, match=theirs.id):
            storage.log_supersede("x", reasoning="reopen")
        assert storage.log_supersede("x", reasoning="reopen", supersedes=theirs.id).project == "beta"

    @pytest.mark.parametrize("explicit", [False, True])
    def test_labeled_supersede_of_an_unlabeled_verdict_says_what_to_do(self, storage, explicit):
        old = log(storage, "x", "reject", at(hours=-1), "before we used labels")
        with pytest.raises(ValueError, match="leave project empty"):
            storage.log_supersede(
                "x", reasoning="reopen", project="alpha", supersedes=old.id if explicit else ""
            )
        storage.log_supersede("x", reasoning="reopen", supersedes=old.id)
        assert recall(storage, "x") == {"before we used labels": ("reopened", "exact")}

    def test_control_stored_link_with_one_label_missing_still_counts(self, storage):
        raw(storage, "v", "x", "reject", "2026-01-02T00:00:00.000000Z", "old verdict")
        raw(storage, "s", "x", "supersede", "2026-01-03T00:00:00.000000Z", "reopen",
            "alpha", supersedes="v")
        assert recall(storage, "x") == {"old verdict": ("reopened", "exact")}
        assert storage.get_decision_status("x")["status"] == "reopened"

    def test_unlabeled_removal_is_only_a_weak_hint(self, storage):
        log(storage, "x", "add", at(hours=-2), "alpha adds", "alpha")
        log(storage, "x", "remove", at(hours=-1), "someone removed it")
        assert recall(storage, "x") == {}
        assert recall(storage, "x", low=True)["alpha adds"] == ("reverted", "proximity_low")

    def test_another_projects_change_does_not_expire_or_clear_a_decision(self, storage):
        log(storage, "x", "reject", at(hours=-2), "alpha rejects", "alpha",
            expires_when="entity:x:changes")
        log(storage, "x", "add", at(hours=-1), "beta adds", "beta")
        assert storage.get_stale_decisions(project="alpha") == []
        status = storage.get_decision_status("x")
        assert (status["status"], status["project"]) == ("reverted", "alpha")
        assert "project 'alpha'" in status["status_line"]
        assert [r["reasoning"] for r in storage.get_reverted_entities()] == ["alpha rejects"]

    def test_control_own_project_change_expires_a_decision(self, storage):
        log(storage, "x", "add", at(hours=-2), "alpha", "alpha", expires_when="entity:x:changes")
        log(storage, "x", "modify", at(hours=-1), "alpha again", "alpha")
        assert [r["flag"] for r in storage.get_stale_decisions(project="alpha")] == ["expired"]

    @pytest.mark.parametrize("other", ["beta", ""])
    def test_shared_path_receipt_is_not_credited_to_one_project(self, storage, other):
        log(storage, "pay", "add", at(days=-9), "tokens", "alpha", revisit_after="1d")
        storage.record_tool_call("prior_attempts", "pay")
        assert len(storage.get_stale_decisions(project="alpha")) == 1
        log(storage, "elsewhere", "add", at(days=-8), "unrelated path", other)
        assert len(storage.get_stale_decisions(project="alpha")) == 1
        log(storage, "pay.config", "add", at(days=-8), "same path", other)
        assert storage.get_stale_decisions(project="alpha") == []

    @pytest.mark.parametrize("other", ["beta", ""])
    def test_another_projects_text_or_changeset_is_not_evidence(self, storage, other):
        log(storage, "pay", "add", at(days=-9), "tokens", "alpha", changeset_id="c1",
            revisit_after="1d", stale_when="payment provider changed")
        log(storage, "y", "modify", at(hours=-1), "payment provider changed", other,
            changeset_id="c1")
        assert storage.get_stale_decisions(project="alpha") == []

    def test_a_busy_project_cannot_crowd_out_anothers_evidence(self, storage):
        log(storage, "pay", "add", at(days=-9), "tokens", "alpha",
            stale_when="payment provider changed")
        log(storage, "y", "modify", at(days=-8), "payment provider changed", "alpha")
        storage.log_event_batch([
            ChangeEvent(entity_path=f"z{i}", change_type="modify", reasoning="noise",
                        project="beta", timestamp=at(days=-1))
            for i in range(600)
        ])
        assert [r["flag"] for r in storage.get_stale_decisions(project="alpha")] == [
            "review_suggested"
        ]

    def test_cross_project_links_already_stored_are_ignored_on_read(self, storage):
        raw(storage, "v", "x", "reject", "2026-01-02T00:00:00.000000Z", "beta rejects", "beta")
        raw(storage, "s", "x", "supersede", "2026-01-03T00:00:00.000000Z", "alpha reopens",
            "alpha", supersedes="v")
        assert recall(storage, "x") == {"beta rejects": ("rejected", "exact")}
        assert all(r["superseded_by"] == "" for r in storage.get_entity_history("x"))
        assert storage.get_decision_status("x")["status"] == "reverted"


class TestOrder:
    """A wrong date cannot clear a rejection."""

    def test_future_dated_reopen_cannot_clear_a_later_rejection(self, storage):
        log(storage, "x", "reject", at(days=-5), "old reject")
        log(storage, "x", "supersede", at(days=30), "reopen, clock ahead")
        log(storage, "x", "reject", at(seconds=-1), "new reject")
        got = recall(storage, "x")
        assert got["new reject"] == ("rejected", "exact")
        assert got["old reject"] == ("reopened", "exact")
        status = storage.get_decision_status("x")
        assert status["status"] == "reverted" and "new reject" in status["status_line"]
        with storage._session() as conn:
            assert verify_chain(conn)["intact"]

    def test_that_answer_survives_the_future_date_passing(self, storage):
        old = log(storage, "x", "reject", at(days=-5), "old reject")
        log(storage, "x", "supersede", at(hours=-1), "reopen, clock was ahead", supersedes=old.id)
        log(storage, "x", "reject", at(hours=-2), "new reject, written last")
        assert recall(storage, "x")["new reject, written last"] == ("rejected", "exact")
        assert storage.get_decision_status("x")["status"] == "reverted"

    def test_auto_link_refuses_when_a_future_date_hides_which_is_latest(self, storage):
        future = log(storage, "x", "reject", at(days=30), "future reject")
        log(storage, "x", "reject", at(days=-1), "older reject")
        before = storage.count()
        with pytest.raises(ValueError, match=future.id):
            storage.log_supersede("x", reasoning="reopen")
        assert storage.count() == before

    @pytest.mark.parametrize("when", [
        "2099-01-01T00:00:00.000000Z", "invalid-timestamp", "same instant",
        "same instant, other offset", "earlier, but sorts later as text",
        "later, but sorts earlier as text",
    ])
    def test_an_explicit_link_reads_correctly_whatever_the_date_says(self, storage, when):
        """An id can only name a verdict that already exists, so it settles the
        order. Every reader must agree, and a later rejection must still stand."""
        marker = NOW - timedelta(minutes=5)
        stamp = {
            "same instant": marker.strftime("%Y-%m-%dT%H:%M:%S.000000Z"),
            "same instant, other offset": marker.astimezone(
                timezone(timedelta(hours=-5))).isoformat(),
            "earlier, but sorts later as text": (marker - timedelta(minutes=1)).astimezone(
                timezone(timedelta(hours=9))).isoformat(),
            "later, but sorts earlier as text": (marker + timedelta(minutes=1)).astimezone(
                timezone(timedelta(hours=-9))).isoformat(),
        }.get(when, when)
        raw(storage, "v", "x", "reject", stamp, "verdict")
        raw(storage, "s", "x", "supersede", marker.strftime("%Y-%m-%dT%H:%M:%S.000000Z"),
            "marker", supersedes="v")

        assert recall(storage, "x") == {"verdict": ("reopened", "exact")}
        assert storage.get_decision_status("x")["status"] == "reopened"
        assert storage.get_reverted_entities() == []

        log(storage, "x", "reject", at(seconds=-1), "new rejection")
        assert recall(storage, "x")["new rejection"] == ("rejected", "exact")
        assert recall(storage, "x")["verdict"] == ("reopened", "exact")
        status = storage.get_decision_status("x")
        assert status["status"] == "reverted" and "new rejection" in status["status_line"]
        assert [r["reasoning"] for r in storage.get_reverted_entities()] == ["new rejection"]

    @pytest.mark.parametrize("kind", ["revert", "remove", "reject"])
    def test_a_marker_is_never_closed_by_the_verdict_it_reopened(self, storage, kind):
        """The verdict was written first by a fast clock, so its date is later."""
        verdict = log(storage, "x", kind, at(hours=-1), "verdict")
        raw(storage, "marker", "x", "supersede",
            (NOW - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S.000000Z"),
            "marker", supersedes=verdict.id)
        rows = storage.get_prior_attempts(entity_path="x", min_confidence="proximity_low")
        assert not [r for r in rows if r["superseded_by"] == r["id"]]
        assert storage.get_decision_status("x")["status"] == "reopened"

    def test_choosing_and_writing_a_supersede_share_one_write_lock(self, storage, monkeypatch):
        log(storage, "x", "reject", at(hours=-1), "no")
        opened = []
        session = SelvedgeStorage._session

        def watched(self, immediate=False):
            opened.append(immediate)
            return session(self, immediate=immediate)

        monkeypatch.setattr(SelvedgeStorage, "_session", watched)
        storage.log_supersede("x", reasoning="yes")
        assert opened == [True]

    def test_control_backfilled_old_revert_does_not_close_live_work(self, storage):
        log(storage, "x", "add", at(hours=-1), "live add")
        log(storage, "x", "revert", at(days=-400), "imported revert")
        assert recall(storage, "x", low=True)["live add"] == ("active", "proximity_low")
        assert storage.get_decision_status("x")["status"] == "active"

    def test_reopening_one_rejection_does_not_clear_another(self, storage):
        first = log(storage, "x", "reject", at(hours=-3), "rejected memcached")
        log(storage, "x", "reject", at(hours=-2), "rejected sqlite cache")
        storage.log_supersede("x", reasoning="memcached is fine now", supersedes=first.id)
        status = storage.get_decision_status("x")
        assert status["status"] == "reverted" and "sqlite" in status["status_line"]

    def test_control_write_order_survives_backup(self, storage, tmp_path):
        for i, kind in enumerate(["add", "remove", "add", "reject"]):
            log(storage, "x", kind, at(hours=i - 9), f"step {i}")
        copy = tmp_path / "copy.db"
        with storage._session() as conn:
            conn.execute("DELETE FROM events WHERE reasoning = 'step 1'")
        with storage._session() as conn:
            conn.execute("VACUUM INTO ?", (str(copy),))
        assert recall(SelvedgeStorage(copy), "x", low=True) == recall(storage, "x", low=True)


class TestLinksAreCheckedOnEveryWritePath:
    @pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
    @pytest.mark.parametrize("bad", ["missing", "other entity", "itself", "other project", "wrong type"])
    def test_bad_links_are_refused_and_nothing_is_stored(self, storage, batch, bad):
        here = log(storage, "x", "reject", at(hours=-2), "on x", "alpha")
        there = log(storage, "y", "reject", at(hours=-2), "on y", "alpha")
        event = ChangeEvent(entity_path="x", change_type="supersede", reasoning="bad", project="alpha")
        event.supersedes = {
            "missing": "nope", "other entity": there.id, "itself": event.id,
        }.get(bad, here.id)
        if bad == "other project":
            event.project = "beta"
        if bad == "wrong type":
            event.change_type = "modify"
        before = storage.count()
        with pytest.raises(ValueError, match="supersedes"):
            storage.log_event_batch([event]) if batch else storage.log_event(event)
        assert storage.count() == before

    @pytest.mark.parametrize("size", [2, 3])
    def test_supersedes_cannot_form_a_loop(self, storage, size):
        loop = [
            ChangeEvent(id=f"m{i}", entity_path="x", change_type="supersede", reasoning="loop",
                        supersedes=f"m{(i + 1) % size}")
            for i in range(size)
        ]
        with pytest.raises(ValueError, match="leads back"):
            storage.log_event_batch(loop)
        assert storage.count() == 0

    @pytest.mark.parametrize("path,ok", [("CACHE.child", True), ("CACHE", False), ("cachet", False)])
    def test_every_writer_reads_parent_entities_the_same_way(self, storage, path, ok):
        raw(storage, "v", path, "reject", "2026-01-01T00:00:00.000000Z", "no")
        for write in (
            lambda: storage.log_supersede("cache", reasoning="yes", supersedes="v"),
            lambda: storage.log_event(ChangeEvent(
                entity_path="cache", change_type="supersede", reasoning="yes", supersedes="v")),
        ):
            if ok:
                write()
            else:
                with pytest.raises(ValueError):
                    write()

    @pytest.mark.parametrize("linked", [True, False])
    @pytest.mark.parametrize("newest_first", [True, False])
    def test_batches_are_stored_oldest_first(self, storage, newest_first, linked):
        verdict = ChangeEvent(
            entity_path="x", change_type="reject", reasoning="no", timestamp=at(hours=-2)
        )
        reopen = ChangeEvent(
            entity_path="x", change_type="supersede", reasoning="yes", timestamp=at(hours=-1),
            supersedes=verdict.id if linked else "",
        )
        batch = [reopen, verdict] if newest_first else [verdict, reopen]
        assert storage.log_event_batch(batch) == batch
        assert recall(storage, "x")["no"] == ("reopened", "exact")
        with storage._session() as conn:
            assert verify_chain(conn)["intact"]


class TestParentsAndSiblings:
    """An event affects only its own entity, unless a supersede names it."""

    @pytest.mark.parametrize("parent,child,asked", [
        ("cache", "cache.value", "cache"),
        ("CACHE", "cache.value", "cache"),
        ("cache", "CACHE.value", "CACHE"),
        ("CACHE.value", "cache.value.option", "cache.value"),
        ("cache.value", "CACHE.VALUE.option", "CACHE.VALUE"),
    ])
    def test_a_reopening_reads_the_same_from_every_level(self, storage, parent, child, asked):
        """Stored under another case of the parent, it was missed from the parent."""
        bad = log(storage, child, "reject", at(hours=-2), "no")
        log(storage, asked, "add", at(hours=-3), "parent exists")
        assert storage.get_decision_status(asked)["status"] == "reverted"
        fix = storage.log_supersede(parent, supersedes=bad.id, reasoning="yes")
        for path in (asked, child):
            assert storage.get_decision_status(path)["status"] != "reverted"
            [row] = [r for r in storage.get_prior_attempts(entity_path=path) if r["id"] == bad.id]
            assert (row["outcome"], row["superseded_by"]) == ("reopened", fix.id)
        assert storage.get_reverted_entities() == []

    @pytest.mark.parametrize("kind", ["revert", "reject"])
    @pytest.mark.parametrize("busy", ["users.name", "users"])
    def test_activity_elsewhere_does_not_clear_a_childs_verdict(self, storage, kind, busy):
        bad = log(storage, "users.email", kind, at(hours=-2), "leaks addresses")
        log(storage, busy, "add", at(hours=-1), "unrelated")
        decision = storage.get_decision_status("users")
        assert (decision["status"], decision["event_id"]) == ("reverted", bad.id)
        assert "'users.email'" in decision["status_line"]

    def test_control_dropping_a_column_is_not_a_verdict_on_the_table(self, storage):
        log(storage, "users.fax", "remove", at(hours=-2), "unused")
        log(storage, "users.name", "add", at(hours=-1), "needed")
        assert storage.get_decision_status("users")["status"] == "active"
        assert storage.get_decision_status("users.fax")["status"] == "reverted"


# The first three look like stored timestamps, which once got them sorted as text.
NO_SUCH_DATE = (
    "2026-99-99T00:00:00.000000Z", "2026-02-30T00:00:00.000000Z",
    "2026-01-01T99:00:00.000000Z", "0000-01-01T00:00:00.000000Z", "zzz", "!", "",
)
SAYS_NOTHING = (*NO_SUCH_DATE, "2999-01-01T00:00:00.000000Z")  # or still to come


class TestUnreadableDates:
    """A date nobody can read orders nothing. The order of writing does."""

    @pytest.mark.parametrize("when", SAYS_NOTHING)
    def test_an_old_removal_does_not_become_the_latest_event(self, storage, when):
        raw(storage, "old", "cache", "revert", when, "remove old")
        log(storage, "cache", "add", "2026-12-01T00:00:00Z", "actual add")
        assert storage.get_decision_status("cache")["status"] == "active"
        assert storage.get_reverted_entities() == []
        assert recall(storage, "cache", low=True)["actual add"] == ("active", "proximity_low")
        assert storage.get_blame("cache")["reasoning"] == "actual add"

    @pytest.mark.parametrize("when", SAYS_NOTHING)
    def test_a_later_removal_still_counts(self, storage, when):
        log(storage, "cache", "add", at(hours=-1), "tried")
        raw(storage, "new", "cache", "revert", when, "backed out")
        decision = storage.get_decision_status("cache")
        assert (decision["status"], decision["event_id"]) == ("reverted", "new")
        assert [r["id"] for r in storage.get_reverted_entities()] == ["new"]
        assert recall(storage, "cache", low=True)["tried"] == ("reverted", "proximity_low")

    @pytest.mark.parametrize("when", SAYS_NOTHING)
    @pytest.mark.parametrize("written_second", ["decision", "change"])
    @pytest.mark.parametrize("condition", [
        {"stale_when": "payment provider changed"}, {"expires_when": "entity:pay:changes"},
    ], ids=["stale_when", "expires_when"])
    def test_expiry_uses_the_order_of_writing_too(self, storage, when, written_second, condition):
        for what in sorted(["decision", "change"], key=lambda w: w == written_second):
            if what == "decision":
                decision = log(storage, "x", "add", at(hours=-1), "chosen", **condition)
            else:
                raw(storage, "swap", "pay", "modify", when, "new payment provider")
        found = [r["id"] for r in storage.get_stale_decisions()]
        assert found == ([decision.id] if written_second == "change" else [])

    def test_an_entity_reads_the_same_alone_and_inside_its_parent(self, storage):
        """A sibling's dates once decided where an undated child event went."""
        log(storage, "users.name", "add", at(hours=-1), "sibling")
        raw(storage, "undated", "users.email", "revert", "2026-99-99T00:00:00.000000Z", "out")
        log(storage, "users.email", "add", at(hours=-5), "back in")
        assert storage.get_decision_status("users.email")["status"] == "active"
        assert storage.get_decision_status("users")["status"] == "active"

    @pytest.mark.parametrize("day,valid", [
        ("1900-02-29", False),  # century year not divisible by 400
        ("2000-02-29", True),
        ("2024-02-29", True),
        ("2023-02-29", False),
        ("2023-04-30", True),
        ("2023-04-31", False),
    ])
    def test_calendar_days_use_time_only_if_valid(self, storage, day, valid):
        log(storage, "cache", "add", "2025-01-01T00:00:00Z", "chosen", project="alpha")
        raw(storage, "later-write", "cache", "revert",
            f"{day}T00:00:00.000000Z", "backed out", project="alpha")
        # A valid old date comes before the add. An impossible date says nothing
        # about order, so the revert instead comes after the add by write order.
        status = storage.get_decision_status("cache", project="alpha")
        assert status["status"] == ("active" if valid else "reverted")
        assert [row["id"] for row in storage.get_reverted_entities()] == (
            [] if valid else ["later-write"]
        )

    def test_control_offset_dates_still_sort_by_time(self, storage):
        raw(storage, "a", "cache", "revert", "2026-01-01T09:00:00+09:00", "midnight UTC")
        raw(storage, "b", "cache", "add", "2026-01-01T01:00:00.000000Z", "one UTC")
        assert storage.get_decision_status("cache")["status"] == "active"
        assert storage.get_reverted_entities() == []


class TestGuidedSupersede:
    @pytest.mark.parametrize("value", [0, 0.0, False, [], {}, b"", 7, True])
    def test_an_id_that_is_not_text_is_never_read_as_no_id(self, storage, value):
        """``0`` once meant "pick the latest" and re-opened a different rejection."""
        raw(storage, str(value), "cache", "reject", at(hours=-1), "no")
        with pytest.raises(ValueError, match="must be an event id string"):
            storage.log_supersede("cache", supersedes=value)
        with pytest.raises(ValueError, match="must be an event id string"):
            log(storage, "cache", "supersede", at(), "yes", supersedes=value)
        assert storage.count() == 1

    def test_repeating_the_call_does_not_slide_onto_an_older_verdict(self, storage):
        old = log(storage, "cache", "reject", at(hours=-3), "option a")
        new = log(storage, "cache", "reject", at(hours=-2), "option b")
        assert storage.log_supersede("cache").supersedes == new.id
        with pytest.raises(ValueError, match=f"earlier one still stands.*{old.id}"):
            storage.log_supersede("cache")
        assert recall(storage, "cache")["option a"] == ("rejected", "exact")
        storage.log_supersede("cache", supersedes=old.id)
        assert storage.log_supersede("cache").supersedes == new.id  # nothing left to slide onto

    @pytest.mark.parametrize("stored,new,ok", [
        ({"m": "n"}, ("n", "m"), False),
        ({"m": "k", "k": "n"}, ("n", "m"), False),
        ({"m": "gone"}, ("n", "m"), True),
        ({"m": "k", "k": "m"}, ("n", "m"), True),  # an old loop that is not ours
    ])
    def test_a_new_link_cannot_finish_a_stored_loop(self, storage, stored, new, ok):
        for event_id, target in stored.items():
            raw(storage, event_id, "x", "supersede", at(hours=-2), "", supersedes=target)
        event = ChangeEvent(id=new[0], entity_path="x", change_type="supersede", supersedes=new[1])
        if ok:
            storage.log_event(event)
        else:
            with pytest.raises(ValueError, match="leads back to the event itself"):
                storage.log_event(event)
        assert storage.count() == len(stored) + ok


def test_digest_limits_mean_what_they_do_in_sql(storage):
    for i in range(3):
        log(storage, f"e{i}", "reject", at(hours=-i - 1), str(i))
    found = {n: [r["reasoning"] for r in storage.get_reverted_entities(limit=n)] for n in (0, -1, 2, 9)}
    assert found == {0: [], -1: ["0", "1", "2"], 2: ["0", "1"], 9: ["0", "1", "2"]}


class TestWhatPeopleRead:
    """The stored link can be right and the sentence printed from it wrong."""

    def ledger(self, storage):
        from selvedge.ledger import read_ledger, render_ledger, render_review_context

        report = read_ledger(storage.db_path, [])
        return report, (render_ledger(report), render_review_context(report))

    @pytest.mark.parametrize("target,says", [
        ("good", "Explicitly supersedes event"),
        ("elsewhere", "Link ignored"),
        ("pruned", "which is not in this store"),
    ])
    def test_ledger_says_what_a_link_amounts_to(self, storage, target, says):
        raw(storage, "good", "cache", "reject", at(hours=-3), "no")
        raw(storage, "elsewhere", "billing", "reject", at(hours=-3), "no")
        raw(storage, "m", "cache", "supersede", at(hours=-1), "yes", supersedes=target)
        _, texts = self.ledger(storage)
        for text in texts:
            [line] = [x for x in text.splitlines() if "names event" in x.lower() or "supersedes event" in x]
            assert says in line

    def test_ledger_credits_the_supersede_written_first(self, storage):
        bad = log(storage, "cache", "reject", at(hours=-5), "no")
        first = log(storage, "cache", "supersede", at(hours=-1), "yes", supersedes=bad.id)
        log(storage, "cache", "supersede", at(hours=-4), "backdated", supersedes=bad.id)
        report, _ = self.ledger(storage)
        [row] = [e for e in report["events"] if e["id"] == bad.id]
        assert row["superseded_by"][0] == first.id
        assert storage.get_prior_attempts(entity_path="cache")[0]["superseded_by"] == first.id

    def test_export_without_a_store_follows_a_parents_link(self, storage):
        from selvedge.exporters.markdown import render_markdown

        bad = log(storage, "cache.value", "reject", at(hours=-3), "no")
        log(storage, "cache", "supersede", at(hours=-1), "yes", supersedes=bad.id)
        text = render_markdown(storage.get_history())
        assert "Considered and rejected" not in text and "## Re-opened" in text

    def export(self, storage, monkeypatch, *args):
        from click.testing import CliRunner

        from selvedge.cli import cli

        monkeypatch.setenv("SELVEDGE_DB", str(storage.db_path))
        done = CliRunner().invoke(cli, ["export", "--format", "markdown", *args])
        assert done.exit_code == 0, done.output
        return done.output

    def test_filtered_export_names_the_verdict_it_left_out(self, storage, monkeypatch):
        log(storage, "cache", "reject", at(hours=-3), "reject memcached", "alpha")
        log(storage, "cache", "modify", at(hours=-1), "set TTL", "beta")
        text = self.export(storage, monkeypatch, "--limit", "1")
        [decided] = [x for x in text.splitlines() if "not listed here" in x]
        assert "reject" in decided and "project alpha" in decided and "reject memcached" in decided
        [listed] = [x for x in text.splitlines() if x.startswith("- **modify**")]
        assert "project beta" in listed
        assert "reject memcached" not in self.export(storage, monkeypatch, "--project", "beta")

    def test_control_one_project_exports_without_labels(self, storage, monkeypatch):
        """Labels would change every committed digest for nothing."""
        log(storage, "cache", "reject", at(hours=-3), "no", "alpha")
        text = self.export(storage, monkeypatch)
        assert "alpha" not in text and "not listed here" not in text

    def test_screens_say_whose_verdict_it_is(self, storage, monkeypatch):
        from click.testing import CliRunner

        from selvedge.cli import cli
        from selvedge.hooks.sessionstart import build_digest

        log(storage, "cache", "reject", at(hours=-3), "no", "alpha", expires_when="date:2026-01-01")
        log(storage, "cache", "modify", at(hours=-1), "ttl", "beta")
        digest = build_digest(storage.db_path, 10_000)
        assert digest.count("cache (project alpha)") == 2 and "- cache [" not in digest
        monkeypatch.setenv("SELVEDGE_DB", str(storage.db_path))
        for command in (["prior-attempts", "cache"], ["diff", "cache"], ["stale"]):
            output = CliRunner().invoke(cli, command, terminal_width=200).output
            assert "project alpha" in " ".join(output.split()), command

    def test_hook_names_only_an_attempt_recall_would_name(self, storage):
        """A six-year-old change is not what last week's revert undid."""
        log(storage, "cache", "add", at(days=-2000), "ancient")
        log(storage, "cache", "revert", at(hours=-1), "backed out")
        assert recall(storage, "cache", low=True)["ancient"] == ("reverted", "proximity_low")
        assert storage.get_decision_status("cache")["attempt_id"] == ""


def test_write_order_marker_never_leaks(storage):
    log(storage, "x", "add", at(hours=-2), "add")
    log(storage, "x", "reject", at(hours=-1), "reject")
    rows = [
        *storage.get_prior_attempts(entity_path="x", min_confidence="proximity_low"),
        *storage.get_entity_history("x"), *storage.get_decision_status("x")["trail"],
        storage.get_blame("x"), *storage.get_reverted_entities(),
    ]
    assert rows and not any(key.startswith("_") for row in rows for key in row)


def test_every_surface_gives_the_same_answer(storage):
    """Status, digest, export and the edit hook's reason all name alpha's verdict."""
    from selvedge.exporters.markdown import render_markdown

    log(storage, "x", "add", at(hours=-4), "alpha tried it", "alpha")
    log(storage, "x", "reject", at(hours=-3), "alpha rejects", "alpha")
    log(storage, "x", "add", at(hours=-2), "beta adds", "beta")
    decision = storage.get_decision_status("x")
    deciding = next(e for e in decision["trail"] if e["id"] == decision["event_id"])
    assert deciding["reasoning"] == "alpha rejects"
    assert [r["reasoning"] for r in storage.get_reverted_entities()] == ["alpha rejects"]
    assert "## Considered and rejected" in render_markdown(storage.get_history())
