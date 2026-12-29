"""Explicit supersession should never become implicit on import."""

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner

from selvedge import ChangeEvent, SelvedgeStorage
from selvedge.cli import cli
from selvedge.exporters.agent_trace import (
    SELVEDGE_NS,
    events_to_trace_records,
    trace_record_to_events,
    trace_records_to_events,
)


class TestTraceSupersession(unittest.TestCase):
    entity = "export.py::format"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.src = SelvedgeStorage(self.root / "source.db")
        for ct, date, rationale, target in [
            ("reject", "2026-11-01", "first rejected", ""),
            ("reject", "2026-11-03", "second rejected", ""),
            ("supersede", "2026-11-05", "only first reopened", None),
        ]:
            if target is None:
                target = self.first.id
            ev = self.src.log_event(
                ChangeEvent(
                    entity_type="function",
                    entity_path=self.entity,
                    change_type=ct,
                    timestamp=date + "T00:00:00Z",
                    reasoning=rationale,
                    session_id="same",
                    supersedes=target,
                    expires_when="date:2026-11-06" if ct == "reject" else "",
                )
            )
            if rationale == "first rejected":
                self.first = ev
        self.rows = self.src.get_history(limit=10)

    def assert_state(self, storage):
        self.assertEqual(
            {
                r["reasoning"]: r["outcome"]
                for r in storage.get_prior_attempts(entity_path=self.entity)
            },
            {"first rejected": "reopened", "second rejected": "rejected"},
        )
        self.assertEqual(
            [r["reasoning"] for r in storage.get_stale_decisions(now="2026-12-01T00:00:00Z")],
            ["second rejected"],
        )
        rows = {r["reasoning"]: r for r in storage.get_history(limit=10)}
        self.assertEqual(rows["only first reopened"]["supersedes"], rows["first rejected"]["id"])
        self.assertEqual(
            {r["reasoning"]: r["timestamp"] for r in storage.get_history(limit=10)},
            {r["reasoning"]: r["timestamp"] for r in self.rows},
        )

    def test_roundtrip_and_order(self):
        self.assert_state(self.src)
        for collapsed in (False, True):
            records = events_to_trace_records(self.rows, collapse_by_session=collapsed)
            for order in (records, list(reversed(records))):
                events = trace_records_to_events(order)
                with tempfile.TemporaryDirectory() as d:
                    dst = SelvedgeStorage(Path(d) / "receiver.db")
                    dst.log_event_batch(ChangeEvent(**e) for e in events)
                    self.assert_state(dst)

    def test_cross_session(self):
        rows = copy.deepcopy(self.rows)
        rows[-1]["session_id"] = "other"
        events = trace_records_to_events(events_to_trace_records(rows, collapse_by_session=True))
        dst = SelvedgeStorage(self.root / "cross.db")
        dst.log_event_batch(ChangeEvent(**e) for e in events)
        self.assert_state(dst)

    def test_malformed_unknown_duplicate_and_wrong_target(self):
        records = events_to_trace_records(self.rows)

        def meta(r):
            return r["metadata"][SELVEDGE_NS]

        linked = next(r for r in records if meta(r)["change_type"] == "supersede")
        target = next(r for r in records if meta(r)["event_id"] == self.first.id)
        other = next(r for r in records if meta(r)["reasoning"] == "second rejected")
        for reason, mutation in [
            (
                "missing",
                lambda rs: rs.remove(next(r for r in rs if meta(r)["event_id"] == self.first.id)),
            ),
            (
                "malformed",
                lambda rs: meta(
                    next(r for r in rs if meta(r)["change_type"] == "supersede")
                ).update(supersedes=[]),
            ),
            ("duplicate", lambda rs: rs.append(copy.deepcopy(target))),
            (
                "wrong_entity",
                lambda rs: meta(next(r for r in rs if meta(r)["event_id"] == self.first.id)).update(
                    entity="other.py::format"
                ),
            ),
            (
                "wrong_type",
                lambda rs: meta(next(r for r in rs if meta(r)["event_id"] == self.first.id)).update(
                    change_type="bad-verb"
                ),
            ),
            (
                "future",
                lambda rs: next(r for r in rs if meta(r)["event_id"] == self.first.id).update(
                    timestamp="2026-12-31T00:00:00Z"
                ),
            ),
            (
                "inconsistent",
                lambda rs: meta(next(r for r in rs if meta(r)["event_id"] == self.first.id)).update(
                    event_id=meta(other)["event_id"]
                ),
            ),
        ]:
            with self.subTest(reason=reason):
                clone = copy.deepcopy(records)
                mutation(clone)
                with self.assertRaises(ValueError):
                    trace_records_to_events(clone)
        with self.assertRaises(ValueError):
            trace_record_to_events(linked)

    def test_equal_timestamp_explicit_link_and_legacy(self):
        rows = copy.deepcopy(self.rows)
        for row in rows:
            row["timestamp"] = "2026-11-01T00:00:00.000000Z"
        for collapsed in (False, True):
            records = events_to_trace_records(rows, collapse_by_session=collapsed)
            for order in (records, list(reversed(records))):
                with self.assertRaisesRegex(ValueError, "equal timestamps"):
                    trace_records_to_events(order)
            # Legacy records lacking explicit provenance still decode as before.
            for record in records:
                meta = record["metadata"][SELVEDGE_NS]
                entries = meta.get("events", [meta])
                for entry in entries:
                    for field in ("event_id", "supersedes", "event_timestamp"):
                        entry.pop(field, None)
            self.assertEqual(len(trace_records_to_events(records)), 3)

    def test_explicit_collapsed_missing_timestamp_and_cross_record_collision(self):
        records = events_to_trace_records(self.rows, collapse_by_session=True)
        broken = copy.deepcopy(records)
        broken[0]["metadata"][SELVEDGE_NS]["events"][0].pop("event_timestamp")
        with self.assertRaises(ValueError):
            trace_records_to_events(broken)
        # A duplicate destination record cannot redirect an explicit link.
        with self.assertRaises(ValueError):
            trace_records_to_events(records + records)

    def test_native_prefix_and_non_removal_links(self):
        source = SelvedgeStorage(self.root / "prefix-source.db")
        target = source.log_event(
            ChangeEvent(
                entity_path="users.email", change_type="modify", timestamp="2026-11-01T00:00:00Z"
            )
        )
        supersede = source.log_supersede(
            "users", supersedes=target.id, reasoning="explicit earlier edit override"
        )
        for collapsed in (False, True):
            events = trace_records_to_events(
                events_to_trace_records(source.get_history(limit=10), collapse_by_session=collapsed)
            )
            by_type = {e["change_type"]: e for e in events}
            self.assertEqual(by_type["supersede"]["supersedes"], by_type["modify"]["id"])
            self.assertEqual(supersede.supersedes, target.id)

    def test_cli_malformed_markers_no_writes(self):
        runner = CliRunner()
        dest = self.root / "malformed.db"
        db = SelvedgeStorage(dest)
        db.log_event(
            ChangeEvent(entity_path="unrelated", change_type="create", reasoning="sentinel")
        )
        target = self.root / "malformed-function.json"
        singles = events_to_trace_records(self.rows)
        explicit_index = next(
            i for i, r in enumerate(singles) if r["metadata"][SELVEDGE_NS].get("supersedes")
        )
        for bad_entity in (None, "", [], 123):
            records = copy.deepcopy(singles)
            marker = records[explicit_index]["metadata"][SELVEDGE_NS]
            if bad_entity is None:
                marker.pop("entity")
            else:
                marker["entity"] = bad_entity
            target.write_text(json.dumps(records))
            with patch.dict("os.environ", {"SELVEDGE_DB": str(dest), "SELVEDGE_TELEMETRY": "0"}):
                result = runner.invoke(cli, ["import", str(target), "--format", "agent-trace"])
                self.assertEqual(result.exit_code, 2, result.output)
            self.assertEqual(len(db.get_history(limit=10)), 1)
        records = copy.deepcopy(singles)
        records[explicit_index]["metadata"][SELVEDGE_NS].pop("supersedes")
        target.write_text(json.dumps(records))
        with patch.dict("os.environ", {"SELVEDGE_DB": str(dest), "SELVEDGE_TELEMETRY": "0"}):
            result = runner.invoke(cli, ["import", str(target), "--format", "agent-trace"])
            self.assertEqual(result.exit_code, 2, result.output)
        self.assertEqual(len(db.get_history(limit=10)), 1)
        for bad in ("malformed-list", "malformed-marker", "missing-entity", "bad-entry"):
            records = events_to_trace_records(self.rows, collapse_by_session=True)
            marker = records[0]["metadata"][SELVEDGE_NS]
            if bad == "malformed-list":
                marker["events"] = {"supersedes": self.first.id}
            elif bad == "malformed-marker":
                marker["collapsed"] = "true"
            elif bad == "missing-entity":
                next(e for e in marker["events"] if "supersedes" in e).pop("entity")
            else:
                marker["events"].append("bad")
            target.write_text(json.dumps(records))
            with patch.dict("os.environ", {"SELVEDGE_DB": str(dest), "SELVEDGE_TELEMETRY": "0"}):
                result = runner.invoke(cli, ["import", str(target), "--format", "agent-trace"])
                self.assertEqual(result.exit_code, 2, result.output)
            self.assertEqual(len(db.get_history(limit=10)), 1)
        tied = copy.deepcopy(self.rows)
        for row in tied:
            row["timestamp"] = "2026-11-01T00:00:00Z"
        target.write_text(json.dumps(events_to_trace_records(tied)))
        with patch.dict("os.environ", {"SELVEDGE_DB": str(dest), "SELVEDGE_TELEMETRY": "0"}):
            result = runner.invoke(cli, ["import", str(target), "--format", "agent-trace"])
            self.assertEqual(result.exit_code, 2, result.output)
        self.assertEqual(len(db.get_history(limit=10)), 1)

    def test_native_sibling_invalid_verb_atomic_and_legacy_fallback(self):
        runner = CliRunner()
        target = self.root / "native-verb.json"
        for collapsed in (False, True):
            records = events_to_trace_records(self.rows, collapse_by_session=collapsed)
            entries = [
                entry
                for record in records
                for entry in record["metadata"][SELVEDGE_NS].get(
                    "events", [record["metadata"][SELVEDGE_NS]]
                )
            ]
            sibling = next(e for e in entries if e["reasoning"] == "second rejected")
            # Valid native batch must preserve all observable decision state.
            target.write_text(json.dumps(records))
            valid = self.root / f"valid-verb-{collapsed}.db"
            with patch.dict("os.environ", {"SELVEDGE_DB": str(valid), "SELVEDGE_TELEMETRY": "0"}):
                result = runner.invoke(cli, ["import", str(target), "--format", "agent-trace"])
                self.assertEqual(result.exit_code, 0, result.output)
            valid_store = SelvedgeStorage(valid)
            self.assert_state(valid_store)
            self.assertEqual(
                valid_store.get_decision_status(self.entity)["status"],
                self.src.get_decision_status(self.entity)["status"],
            )
            rejected = self.root / f"invalid-verb-{collapsed}.db"
            db = SelvedgeStorage(rejected)
            db.log_event(ChangeEvent(
                entity_path="sentinel.py", change_type="reject", reasoning="sentinel",
                timestamp="2026-11-01T00:00:00Z", expires_when="date:2026-11-06",
            ))
            before = db.get_history(limit=10)
            prior = db.get_prior_attempts(entity_path="sentinel.py")
            status = db.get_decision_status("sentinel.py")
            stale = db.get_stale_decisions(now="2026-12-01T00:00:00Z")
            sibling["change_type"] = "bad-verb"
            target.write_text(json.dumps(records))
            with patch.dict("os.environ", {"SELVEDGE_DB": str(rejected), "SELVEDGE_TELEMETRY": "0"}):
                result = runner.invoke(cli, ["import", str(target), "--format", "agent-trace"])
                self.assertEqual(result.exit_code, 2, result.output)
                self.assertIn("invalid or unresolved Agent Trace supersession", result.output)
            self.assertEqual(db.get_history(limit=10), before)
            self.assertEqual(db.get_prior_attempts(entity_path="sentinel.py"), prior)
            self.assertEqual(db.get_decision_status("sentinel.py"), status)
            self.assertEqual(db.get_stale_decisions(now="2026-12-01T00:00:00Z"), stale)
            self.assertEqual(db.get_decision_status(self.entity)["status"], "no_history")
            self.assertEqual(db.get_prior_attempts(entity_path=self.entity), [])
            # All genuinely markerless legacy records still coerce unknown verbs.
            for entry in entries:
                for field in ("event_id", "supersedes", "event_timestamp"):
                    entry.pop(field, None)
            events = trace_records_to_events(records)
            self.assertEqual(
                next(e for e in events if e["reasoning"] == "second rejected")["change_type"],
                "modify",
            )

    def test_native_invalid_verb_without_explicit_link(self):
        for collapsed in (False, True):
            records = events_to_trace_records(
                [r for r in self.rows if r["change_type"] != "supersede"],
                collapse_by_session=collapsed,
            )
            meta = records[0]["metadata"][SELVEDGE_NS]
            entry = meta.get("events", [meta])[0]
            entry["change_type"] = "bad-verb"
            with self.assertRaisesRegex(ValueError, "invalid Agent Trace native event verb"):
                trace_records_to_events(records)

    def test_native_malformed_fields_are_atomic(self):
        runner = CliRunner()
        target = self.root / "native-bad-fields.json"
        for collapsed in (False, True):
            original = events_to_trace_records(self.rows, collapse_by_session=collapsed)
            for field, bad in (
                ("entity_type", ["function"]), ("entity_type", "unknown"),
                ("entity_type", None), ("reasoning", 42), ("agent", {}),
                ("session_id", []), ("project", False), ("changeset_id", None),
                ("constraint", ["rule"]), ("stale_when", {"changed": True}),
                ("revisit_after", 90), ("expires_when", "not-a-valid-predicate"),
                ("expires_when", {"date": "2026-11-06"}),
                ("timestamp" if not collapsed else "event_timestamp", "bad-date"),
                ("vcs", []), ("vcs", {"revision": ["not-a-sha"]}),
            ):
                with self.subTest(collapsed=collapsed, field=field, value=bad):
                    records = copy.deepcopy(original)
                    for record in records:
                        meta = record["metadata"][SELVEDGE_NS]
                        entries = meta.get("events", [meta])
                        sibling = next((e for e in entries if e["reasoning"] == "second rejected"), None)
                        if sibling is not None:
                            if field in ("vcs", "timestamp"):
                                record[field] = bad
                            else:
                                sibling[field] = bad
                            break
                    target.write_text(json.dumps(records))
                    with tempfile.TemporaryDirectory() as d:
                        dest = Path(d) / "receiver.db"
                        db = SelvedgeStorage(dest)
                        db.log_event(ChangeEvent(
                            entity_path="sentinel.py", change_type="reject", reasoning="sentinel",
                            timestamp="2026-11-01T00:00:00Z", expires_when="date:2026-11-06",
                        ))
                        before = db.get_history(limit=10)
                        prior = db.get_prior_attempts(entity_path="sentinel.py")
                        status = db.get_decision_status("sentinel.py")
                        stale = db.get_stale_decisions(now="2026-12-01T00:00:00Z")
                        with patch.dict("os.environ", {"SELVEDGE_DB": str(dest), "SELVEDGE_TELEMETRY": "0"}):
                            result = runner.invoke(cli, ["import", str(target), "--format", "agent-trace"])
                        self.assertEqual(result.exit_code, 2, result.output)
                        self.assertEqual(db.get_history(limit=10), before)
                        self.assertEqual(db.get_prior_attempts(entity_path="sentinel.py"), prior)
                        self.assertEqual(db.get_decision_status("sentinel.py"), status)
                        self.assertEqual(db.get_stale_decisions(now="2026-12-01T00:00:00Z"), stale)
                        self.assertEqual(db.get_decision_status(self.entity)["status"], "no_history")

    def test_native_missing_decode_and_collapsed_incomplete(self):
        from selvedge.exporters import agent_trace

        for collapsed in (False, True):
            original = events_to_trace_records(self.rows, collapse_by_session=collapsed)
            decode = agent_trace._decode_trace_record

            def omit_sibling(record, decode=decode):
                return [e for e in decode(record) if e["reasoning"] != "second rejected"]

            with patch.object(agent_trace, "_decode_trace_record", side_effect=omit_sibling):
                with self.assertRaisesRegex(ValueError, "missing decoded Agent Trace native event"):
                    trace_records_to_events(original)
            if collapsed:
                for partial in ("drop", "remove-markers", "bad-count", "bad-session"):
                    records = copy.deepcopy(original)
                    meta = records[0]["metadata"][SELVEDGE_NS]
                    sibling = next(e for e in meta["events"] if e["reasoning"] == "second rejected")
                    if partial == "drop":
                        meta["events"].remove(sibling)
                    elif partial == "remove-markers":
                        sibling.pop("event_id")
                        sibling.pop("event_timestamp")
                    elif partial == "bad-count":
                        meta["event_count"] = True
                    else:
                        sibling["session_id"] = ""
                    with self.assertRaisesRegex(ValueError, "incomplete or inconsistent"):
                        trace_records_to_events(records)

    def test_markerless_sibling_in_explicit_ordinary_trail_refused(self):
        records = events_to_trace_records(self.rows)
        sibling = next(r for r in records if r["metadata"][SELVEDGE_NS]["reasoning"] == "second rejected")
        sibling["metadata"][SELVEDGE_NS].pop("event_id")
        dest = self.root / "markerless-sibling.db"
        db = SelvedgeStorage(dest)
        db.log_event(ChangeEvent(entity_path="sentinel.py", change_type="reject", reasoning="sentinel"))
        original = db.get_history(limit=10)
        target = self.root / "markerless-sibling.json"
        target.write_text(json.dumps(records))
        with patch.dict("os.environ", {"SELVEDGE_DB": str(dest), "SELVEDGE_TELEMETRY": "0"}):
            r = CliRunner().invoke(cli, ["import", str(target), "--format", "agent-trace"])
        self.assertEqual(r.exit_code, 2, r.output)
        self.assertEqual(db.get_history(limit=10), original)
        self.assertEqual(db.get_decision_status(self.entity)["status"], "no_history")
        # Unrelated legacy rows still import normally alongside an explicit trail.
        sibling["metadata"][SELVEDGE_NS]["entity"] = "other.py"
        events = trace_records_to_events(records)
        self.assertEqual(len(events), 3)

    def test_sqlite_prefix_predicate_and_case_controls(self):
        import sqlite3

        from selvedge.storage import _escape_like, matches_dotted_entity_query

        with sqlite3.connect(":memory:") as conn:
            for query, path in (
                ("Users", "Users"), ("Users", "users"), ("Users", "users.email"),
                ("Users", "UsersX.email"), ("Ä", "ä.email"), ("Ä", "Ä.email"),
                ("A_%", "a_%.x"), ("A_%", "aXYZ.x"), ("A\\B", "a\\b.c"),
                ("A\\B", "ab.c"), ("a\0b", "a\0c"), ("a\0b", "a"),
                ("a", "a.\0b"), ("a", "a\0.b"),
            ):
                with self.subTest(query=query, path=path):
                    expected = conn.execute(
                        "SELECT ? = ? OR ? LIKE ? ESCAPE '\\'",
                        (path, query, path, _escape_like(query) + ".%"),
                    ).fetchone()[0]
                    self.assertEqual(matches_dotted_entity_query(path, query), bool(expected))

    def test_case_folded_dotted_linked_trail_atomic(self):
        source = SelvedgeStorage(self.root / "mixed-case-source.db")
        first = source.log_event(ChangeEvent(
            entity_path="Users", entity_type="table", change_type="reject",
            timestamp="2026-10-01T00:00:00Z", reasoning="original", session_id="linked",
        ))
        source.log_event(ChangeEvent(
            entity_path="Users", entity_type="table", change_type="supersede",
            timestamp="2026-10-03T00:00:00Z", reasoning="reconsider", session_id="linked",
            supersedes=first.id,
        ))
        self.assertEqual(source.get_decision_status("Users")["status"], "reopened")
        lower = ChangeEvent(
            entity_path="users.email", entity_type="column", change_type="reject",
            timestamp="2026-10-04T00:00:00Z", reasoning="lower sibling", session_id="other",
            expires_when="date:2026-10-05",
        )
        for collapsed in (False, True):
            records = events_to_trace_records(source.get_history(limit=20), collapse_by_session=collapsed)
            markerless = events_to_trace_records([lower.to_dict()])
            markerless[0]["metadata"][SELVEDGE_NS].pop("event_id")
            tied = lower.to_dict()
            tied["timestamp"] = "2026-10-03T00:00:00Z"
            for name, batch, seed in (
                ("seeded", records, lower),
                ("markerless", records + markerless, None),
                ("tied", records + events_to_trace_records([tied]), None),
            ):
                with self.subTest(collapsed=collapsed, case=name):
                    dest = self.root / f"case-{collapsed}-{name}.db"
                    db = SelvedgeStorage(dest)
                    db.log_event(ChangeEvent(entity_path="sentinel", change_type="create"))
                    if seed:
                        db.log_event(seed)
                    before = db.get_history(limit=10)
                    status = db.get_decision_status("Users")
                    stale = db.get_stale_decisions(now="2026-12-01T00:00:00Z")
                    target = self.root / "case.json"
                    target.write_text(json.dumps(batch))
                    with patch.dict("os.environ", {"SELVEDGE_DB": str(dest), "SELVEDGE_TELEMETRY": "0"}):
                        result = CliRunner().invoke(cli, ["import", str(target), "--format", "agent-trace"])
                    self.assertEqual(result.exit_code, 2, result.output)
                    self.assertEqual(db.get_history(limit=10), before)
                    self.assertEqual(db.get_decision_status("Users"), status)
                    self.assertEqual(db.get_stale_decisions(now="2026-12-01T00:00:00Z"), stale)
            # Exact case variants are distinct, and a non-descendant does not conflict.
            dest = self.root / f"case-{collapsed}-nonoverlap.db"
            db = SelvedgeStorage(dest)
            for name in ("users", "usersX.email"):
                db.log_event(ChangeEvent(entity_path=name, change_type="reject"))
            target = self.root / "case.json"
            target.write_text(json.dumps(records))
            with patch.dict("os.environ", {"SELVEDGE_DB": str(dest), "SELVEDGE_TELEMETRY": "0"}):
                result = CliRunner().invoke(cli, ["import", str(target), "--format", "agent-trace"])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertEqual(db.get_decision_status("Users")["status"], "reopened")

    def test_native_duplicate_not_silently_deduped_without_link(self):
        records = events_to_trace_records([r for r in self.rows if r["change_type"] != "supersede"])
        with self.assertRaisesRegex(ValueError, "duplicate Agent Trace native event identity"):
            trace_records_to_events(records + [copy.deepcopy(records[0])])

    def test_missing_new_link_marker_and_intentional_idless(self):
        records = events_to_trace_records(self.rows)
        marker = next(
            r["metadata"][SELVEDGE_NS]
            for r in records
            if r["metadata"][SELVEDGE_NS]["change_type"] == "supersede"
        )
        marker.pop("supersedes")
        with self.assertRaisesRegex(ValueError, "missing.*marker"):
            trace_records_to_events(records)
        # Native id-less supersede is explicitly encoded as null, not as
        # absent field. The legacy implicit decoder remains available.
        rows = copy.deepcopy(self.rows)
        next(row for row in rows if row["change_type"] == "supersede")["supersedes"] = ""
        records = events_to_trace_records(rows)
        marker = next(
            r["metadata"][SELVEDGE_NS]
            for r in records
            if r["metadata"][SELVEDGE_NS]["change_type"] == "supersede"
        )
        self.assertIn("supersedes", marker)
        self.assertIsNone(marker["supersedes"])
        self.assertEqual(len(trace_records_to_events(records)), 3)

    def test_canonical_alias_conflict_and_disjoint_paths(self):
        runner = CliRunner()
        records = events_to_trace_records(self.rows)
        target = self.root / "alias.json"
        marker = next(
            r["metadata"][SELVEDGE_NS]
            for r in records
            if r["metadata"][SELVEDGE_NS]["change_type"] == "supersede"
        )
        marker["entity"] = "  ./export.py::format  "
        target.write_text(json.dumps(records))
        dest = self.root / "alias-ok.db"
        with patch.dict("os.environ", {"SELVEDGE_DB": str(dest), "SELVEDGE_TELEMETRY": "0"}):
            self.assertEqual(
                runner.invoke(cli, ["import", str(target), "--format", "agent-trace"]).exit_code, 0
            )
        self.assert_state(SelvedgeStorage(dest))
        first = next(
            r for r in records if r["metadata"][SELVEDGE_NS]["reasoning"] == "first rejected"
        )
        second = next(
            r for r in records if r["metadata"][SELVEDGE_NS]["reasoning"] == "second rejected"
        )
        second["metadata"][SELVEDGE_NS]["entity"] = "./export.py::format"
        second["timestamp"] = first["timestamp"]
        target.write_text(json.dumps(records))
        rejected = self.root / "alias-tie.db"
        sentinel = SelvedgeStorage(rejected)
        sentinel.log_event(ChangeEvent(entity_path="genuine-other.py", change_type="reject"))
        with patch.dict("os.environ", {"SELVEDGE_DB": str(rejected), "SELVEDGE_TELEMETRY": "0"}):
            self.assertEqual(
                runner.invoke(cli, ["import", str(target), "--format", "agent-trace"]).exit_code, 2
            )
        self.assertEqual(len(sentinel.get_history(limit=10)), 1)
        # Distinct path at the same timestamp is not a linked trail conflict.
        second["metadata"][SELVEDGE_NS]["entity"] = "different.py::format"
        target.write_text(json.dumps(records))
        with patch.dict("os.environ", {"SELVEDGE_DB": str(rejected), "SELVEDGE_TELEMETRY": "0"}):
            self.assertEqual(
                runner.invoke(cli, ["import", str(target), "--format", "agent-trace"]).exit_code, 0
            )
        self.assertEqual(len(sentinel.get_history(limit=10)), 4)
        # Existing overlapping path with a NEW ID remains an atomic refusal.
        overlap = self.root / "overlap.db"
        db = SelvedgeStorage(overlap)
        db.log_event(
            ChangeEvent(
                entity_path=" ./export.py::format ",
                change_type="reject",
                timestamp=first["timestamp"],
                reasoning="existing path",
            )
        )
        target.write_text(json.dumps(events_to_trace_records(self.rows)))
        with patch.dict("os.environ", {"SELVEDGE_DB": str(overlap), "SELVEDGE_TELEMETRY": "0"}):
            self.assertEqual(
                runner.invoke(cli, ["import", str(target), "--format", "agent-trace"]).exit_code, 2
            )
        self.assertEqual([e["reasoning"] for e in db.get_history(limit=10)], ["existing path"])

    def test_cli_link_diagnostics_are_specific_safe_and_atomic(self):
        runner = CliRunner()
        path = self.root / "broken.json"
        dest = self.root / "diagnostics.db"
        db = SelvedgeStorage(dest)
        db.log_event(ChangeEvent(entity_path="sentinel.py", change_type="reject", reasoning="sentinel"))
        before = db.get_history(limit=10)
        for collapsed in (False, True):
            original = events_to_trace_records(self.rows, collapse_by_session=collapsed)
            missing = copy.deepcopy(original)
            if collapsed:
                meta = missing[0]["metadata"][SELVEDGE_NS]
                meta["events"] = [e for e in meta["events"] if e["event_id"] != self.first.id]
                meta["event_count"] = len(meta["events"])
            else:
                missing = [r for r in missing if r["metadata"][SELVEDGE_NS]["event_id"] != self.first.id]
            for bad_id in (self.first.id, '[red]:warning:"' + chr(27) + chr(10) + chr(0x202e),
                           "x" * 10000 + "NEVER_PRINT_THIS"):
                records = copy.deepcopy(missing)
                entries = [
                    e for r in records for e in r["metadata"][SELVEDGE_NS].get(
                        "events", [r["metadata"][SELVEDGE_NS]]
                    )
                ]
                link = next(e for e in entries if e.get("supersedes"))
                link["supersedes"] = bad_id
                path.write_text(json.dumps(records))
                with patch.dict("os.environ", {"SELVEDGE_DB": str(dest), "SELVEDGE_TELEMETRY": "0"}):
                    result = runner.invoke(cli, ["import", str(path), "--format", "agent-trace"])
                self.assertEqual(result.exit_code, 2, result.output)
                self.assertIn("missing Agent Trace supersedes target ID ", result.output)
                self.assertIn(json.dumps(bad_id[:48], ensure_ascii=True), result.output)
                self.assertNotIn(chr(27), result.output)
                self.assertNotIn(chr(0x202e), result.output)
                self.assertNotIn("NEVER_PRINT_THIS", result.output)
                self.assertLess(len(result.output), 768)
                if len(bad_id) > 48:
                    self.assertIn("(truncated)", result.output)
                self.assertEqual(db.get_history(limit=10), before)
            path.write_text(json.dumps(original + copy.deepcopy(original)))
            with patch.dict("os.environ", {"SELVEDGE_DB": str(dest), "SELVEDGE_TELEMETRY": "0"}):
                result = runner.invoke(cli, ["import", str(path), "--format", "agent-trace"])
            self.assertEqual(result.exit_code, 2, result.output)
            self.assertIn("duplicate Agent Trace native event identity", result.output)
            self.assertNotIn("missing Agent Trace supersedes target ID", result.output)
            self.assertEqual(db.get_history(limit=10), before)

    def test_cli_overlapping_native_trails_refused_in_both_import_orders(self):
        other = SelvedgeStorage(self.root / "other-source.db")
        rejected = other.log_event(ChangeEvent(
            entity_path=self.entity, entity_type="function", change_type="reject",
            reasoning="other agent rejection", timestamp="2026-11-02T00:00:00Z",
            session_id="other-tool", agent="other-tool",
        ))
        other.log_event(ChangeEvent(
            entity_path=self.entity, entity_type="function", change_type="supersede",
            reasoning="other agent reconsidered", timestamp="2026-11-04T00:00:00Z",
            session_id="other-tool", agent="other-tool", supersedes=rejected.id,
        ))
        runner = CliRunner()
        for collapsed in (False, True):
            batches = [
                events_to_trace_records(rows, collapse_by_session=collapsed)
                for rows in (self.rows, other.get_history(limit=10))
            ]
            for order in ((0, 1), (1, 0)):
                dest = self.root / f"order-{collapsed}-{order[0]}.db"
                path = self.root / "order.json"
                path.write_text(json.dumps(batches[order[0]]))
                with patch.dict("os.environ", {"SELVEDGE_DB": str(dest), "SELVEDGE_TELEMETRY": "0"}):
                    result = runner.invoke(cli, ["import", str(path), "--format", "agent-trace"])
                    self.assertEqual(result.exit_code, 0, result.output)
                    db = SelvedgeStorage(dest)
                    before = db.get_history(limit=10)
                    prior = db.get_prior_attempts(entity_path=self.entity)
                    status = db.get_decision_status(self.entity)
                    stale = db.get_stale_decisions(now="2026-12-01T00:00:00Z")
                    path.write_text(json.dumps(batches[order[1]]))
                    result = runner.invoke(cli, ["import", str(path), "--format", "agent-trace"])
                    self.assertEqual(result.exit_code, 2, result.output)
                    self.assertIn("receiver has overlapping explicit decision history", result.output)
                self.assertEqual(db.get_history(limit=10), before)
                self.assertEqual(db.get_prior_attempts(entity_path=self.entity), prior)
                self.assertEqual(db.get_decision_status(self.entity), status)
                self.assertEqual(db.get_stale_decisions(now="2026-12-01T00:00:00Z"), stale)

    def test_cli_collision_is_atomic_and_missing_fails_closed(self):
        records = events_to_trace_records(self.rows)
        target = self.root / "trace.json"
        target.write_text(json.dumps(records))
        runner = CliRunner()
        for collapsed in (False, True):
            dest = self.root / f"cli-{collapsed}.db"
            with patch.dict(
                "os.environ",
                {"SELVEDGE_DB": str(self.root / "source.db"), "SELVEDGE_TELEMETRY": "0"},
            ):
                args = ["export", "--format", "agent-trace", "-o", str(target)]
                if collapsed:
                    args.append("--collapse-by-session")
                self.assertEqual(runner.invoke(cli, args).exit_code, 0)
            with patch.dict("os.environ", {"SELVEDGE_DB": str(dest), "SELVEDGE_TELEMETRY": "0"}):
                result = runner.invoke(cli, ["import", str(target), "--format", "agent-trace"])
                self.assertEqual(result.exit_code, 0, result.output)
                self.assert_state(SelvedgeStorage(dest))
        colliding = self.root / "collision.db"
        db = SelvedgeStorage(colliding)
        db.log_event(
            ChangeEvent(
                id=self.first.id,
                entity_path=self.entity,
                change_type="reject",
                reasoning="unrelated existing rejection",
            )
        )
        target.write_text(json.dumps(records))
        with patch.dict("os.environ", {"SELVEDGE_DB": str(colliding), "SELVEDGE_TELEMETRY": "0"}):
            result = runner.invoke(cli, ["import", str(target), "--format", "agent-trace"])
            self.assertNotEqual(result.exit_code, 0)
        self.assertEqual(
            [r["reasoning"] for r in db.get_history(limit=10)], ["unrelated existing rejection"]
        )
        partial = [r for r in records if r["metadata"][SELVEDGE_NS]["event_id"] != self.first.id]
        target.write_text(json.dumps(partial))
        with patch.dict("os.environ", {"SELVEDGE_DB": str(colliding), "SELVEDGE_TELEMETRY": "0"}):
            result = runner.invoke(cli, ["import", str(target), "--format", "agent-trace"])
            self.assertEqual(result.exit_code, 2, result.output)
        self.assertEqual(len(db.get_history(limit=10)), 1)
