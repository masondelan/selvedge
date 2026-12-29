"""Checks for SDK request-input redaction without changing unrelated logging."""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

import pytest
from mcp.shared import session

from selvedge.logging_config import (
    _McpRequestValidationFilter,
    configure_mcp_validation_logging,
)

SOURCE = str(session.__file__)
PREFIX = "Failed to validate request: "
MARKER = "SYNTHETIC_SECRET"
MESSAGE = PREFIX + MARKER
SAFE = "Failed to validate request (MCP SDK; details omitted)"


@pytest.fixture
def root_state():
    root = logging.getLogger()
    original = (list(root.filters), list(root.handlers), root.level)
    yield root
    root.filters, root.handlers = original[:2]
    root.setLevel(original[2])


def record(name="root", level=logging.WARNING, path=SOURCE,
           message=MESSAGE, args=(), func="_receive_loop", exc_info=None):
    return logging.LogRecord(name, level, path, 123, message, args, exc_info, func)


def test_exact_warning_redacted_before_handlers(root_state):
    emitted = []

    class Capture(logging.Handler):
        def emit(self, rec):
            emitted.append(rec.getMessage())

    h1, h2 = Capture(), Capture()
    root_state.handlers = [h1, h2]
    root_state.filters = []
    root_state.setLevel(logging.WARNING)
    configure_mcp_validation_logging()
    root_state.handle(record())
    assert emitted == [SAFE, SAFE]


@pytest.mark.parametrize("kwargs", [
    {"name": "mcp.shared.session"},  # descendant is not the affected root record
    {"level": logging.ERROR},
    {"path": "/other/mcp/shared/session.py"},
    {"func": "other"},
    {"message": "some other warning " + MARKER},
    {"message": "Failed to validate notification: " + MARKER},
    {"message": "Failed to validate request: %s", "args": (MARKER,)},
    {"exc_info": (ValueError, ValueError(MARKER), None)},
])
def test_similar_unrelated_records_untouched(kwargs):
    f = _McpRequestValidationFilter(SOURCE)
    rec = record(**kwargs)
    msg, args, exc_info = rec.msg, rec.args, rec.exc_info
    assert f.filter(rec)
    assert (rec.msg, rec.args, rec.exc_info) == (msg, args, exc_info)


def test_idempotent_install_preserves_root_pipeline(root_state):
    original_filter = logging.Filter()
    original_handler = logging.NullHandler()
    root_state.filters = [original_filter]
    root_state.handlers = [original_handler]
    root_state.setLevel(logging.INFO)
    configure_mcp_validation_logging()
    configure_mcp_validation_logging()
    assert len(root_state.filters) == 2
    assert root_state.filters[0] is original_filter
    assert isinstance(root_state.filters[1], _McpRequestValidationFilter)
    assert root_state.handlers == [original_handler]
    assert root_state.level == logging.INFO


def test_descendant_record_propagation_unchanged(root_state):
    emitted = []

    class Capture(logging.Handler):
        def emit(self, rec):
            emitted.append(rec.getMessage())

    root_state.handlers = [Capture()]
    root_state.filters = []
    configure_mcp_validation_logging()
    child = logging.getLogger("mcp.shared.session.synthetic")
    child.handle(record(name=child.name))
    assert emitted == [MESSAGE]


def test_handler_added_after_install_receives_redacted_warning(root_state):
    emitted = []

    class Capture(logging.Handler):
        def emit(self, rec):
            emitted.append(rec.getMessage())

    root_state.handlers = []
    root_state.filters = []
    configure_mcp_validation_logging()
    root_state.addHandler(Capture())
    root_state.handle(record())
    assert emitted == [SAFE]


def test_import_does_not_install_filter():
    root = Path(__file__).resolve().parents[1]
    script = (
        "import logging; import selvedge.server; "
        "from selvedge.logging_config import _McpRequestValidationFilter as F; "
        "assert not any(isinstance(f, F) for f in logging.getLogger().filters)"
    )
    # cwd points at the candidate source, not the installed editable checkout.
    result = subprocess.run([sys.executable, "-B", "-c", script], cwd=root,
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_server_main_installs_filter(root_state, monkeypatch):
    from selvedge import server, telemetry

    root_state.filters = []
    monkeypatch.setattr(sys, "argv", ["selvedge-server"])
    monkeypatch.setattr(server, "configure_logging", lambda: None)
    monkeypatch.setattr(telemetry, "ping_async", lambda _: None)

    def run():
        assert any(isinstance(f, _McpRequestValidationFilter) for f in root_state.filters)

    monkeypatch.setattr(server.mcp, "run", run)
    server.main()
