"""Check decision state through the real Agent Trace and SQLite paths."""

import json
import tempfile
import unittest
from pathlib import Path

from selvedge import ChangeEvent, SelvedgeStorage
from selvedge.exporters.agent_trace import (
    events_to_trace_records,
    load_trace_records,
    trace_record_to_events,
)


class TestAgentTraceDecisionState(unittest.TestCase):
    def test_expiry_review_survives_both_export_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = SelvedgeStorage(root / "source.db")
            entity = "export.py::validate"
            source.log_event(
                ChangeEvent(
                    entity_path=entity,
                    entity_type="function",
                    change_type="reject",
                    timestamp="2026-12-01T00:00:00Z",
                    session_id="portable",
                    reasoning="Keep validation until the downstream importer switches.",
                    constraint="CSV must remain the default.",
                    stale_when="The importer supports TSV.",
                    revisit_after="2027-01-01",
                    expires_when="date:2027-01-02",
                    metadata='{"fixture":"portable"}',
                )
            )
            now = "2027-02-01T00:00:00Z"
            rows = source.get_history(limit=20)
            self.assertEqual(
                [r["entity_path"] for r in source.get_stale_decisions(now=now)], [entity]
            )
            for collapsed in (False, True):
                with self.subTest(collapsed=collapsed):
                    wire = json.dumps(
                        {"records": events_to_trace_records(rows, collapse_by_session=collapsed)}
                    )
                    receiver = SelvedgeStorage(root / f"receive-{collapsed}.db")
                    receiver.log_event_batch(
                        ChangeEvent(**event)
                        for record in load_trace_records(wire)
                        for event in trace_record_to_events(record)
                    )
                    [received] = receiver.get_history(limit=20)
                    for key in (
                        "revisit_after", "expires_when", "constraint", "stale_when", "metadata"
                    ):
                        self.assertEqual(received[key], rows[0][key])
                    self.assertEqual(
                        [r["entity_path"] for r in receiver.get_stale_decisions(now=now)], [entity]
                    )
