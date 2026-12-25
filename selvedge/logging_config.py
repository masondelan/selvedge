"""
Logging configuration for Selvedge.

Library modules should call ``logging.getLogger(__name__)`` directly and
never add handlers — the entry points (``selvedge`` CLI, ``selvedge-server``
MCP) call :func:`configure_logging` once at startup so user-facing output
goes to stderr at a level the user controls.

Verbosity is controlled by the ``SELVEDGE_LOG_LEVEL`` environment variable.
Accepted values (case-insensitive): ``DEBUG``, ``INFO``, ``WARNING`` (default),
``ERROR``, ``CRITICAL``.
"""

from __future__ import annotations

import logging
import os
import sys

_DEFAULT_LEVEL = "WARNING"
_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S"
LOG_LEVEL_ENV = "SELVEDGE_LOG_LEVEL"

# Marker attribute on handlers we've installed — lets configure_logging
# stay idempotent without clobbering user-installed handlers.
_HANDLER_MARKER = "_selvedge_handler"


def _resolve_level(override: str | None = None) -> int:
    """
    Resolve the effective log level.

    Resolution order: explicit override → ``SELVEDGE_LOG_LEVEL`` env →
    ``WARNING`` default. Unknown level names fall back to ``WARNING`` so a
    typo'd env var never silences logging entirely.
    """
    raw = (override or os.environ.get(LOG_LEVEL_ENV) or _DEFAULT_LEVEL).upper().strip()
    level = getattr(logging, raw, None)
    if not isinstance(level, int):
        return logging.WARNING
    return level


def configure_logging(level: str | None = None) -> None:
    """
    Configure the ``selvedge`` logger hierarchy for an entry point.

    Idempotent — repeated calls swap out the Selvedge-installed handler
    with a fresh one matching the requested level. User-installed handlers
    on the ``selvedge`` logger are left untouched.

    Library code should NOT call this; only CLI and server entry points
    should configure logging for their process.
    """
    root = logging.getLogger("selvedge")

    # Remove any handler we previously installed (idempotency).
    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_MARKER, False):
            root.removeHandler(handler)

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(fmt=_FORMAT, datefmt=_DATE_FORMAT))
    setattr(handler, _HANDLER_MARKER, True)
    root.addHandler(handler)

    root.setLevel(_resolve_level(level))
    # Stop propagation to the root logger — we own our own pipeline.
    root.propagate = False


class _McpRequestValidationFilter(logging.Filter):
    """Redact one known MCP SDK warning before root handlers format it.

    MCP SDK 1.x logs the validation exception using logging.warning() from
    mcp.shared.session._receive_loop. Pydantic's exception includes request
    input values and can span hundreds of lines. Don't change root verbosity,
    handler configuration, or unrelated diagnostics.
    """

    def __init__(self, source: str) -> None:
        super().__init__()
        self._source = os.path.realpath(source)

    def filter(self, record: logging.LogRecord) -> bool:
        if (
            record.name == "root"
            and record.levelno == logging.WARNING
            and record.funcName == "_receive_loop"
            and isinstance(record.msg, str)
            and not record.args
            and record.exc_info is None
            and record.msg.startswith("Failed to validate request: ")
            and os.path.realpath(record.pathname) == self._source
        ):
            record.msg = "Failed to validate request (MCP SDK; details omitted)"
        return True


def configure_mcp_validation_logging() -> None:
    """Install the narrow warning filter for the stdio server entry point only.

    Root-logger filters do not run on descendant records propagated to root.
    The SDK emits the affected record directly on root. Install here rather
    than replacing handlers (including those an SDK configures later).
    Library imports and the CLI do not call this function.
    """
    from mcp.shared import session

    source = getattr(session, "__file__", None)
    if not source:
        return
    root = logging.getLogger()
    if not any(isinstance(f, _McpRequestValidationFilter) for f in root.filters):
        root.addFilter(_McpRequestValidationFilter(source))
