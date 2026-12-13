"""Render log events the way the runner's own configuration does."""

from __future__ import annotations

import io
from collections.abc import Generator
from contextlib import contextmanager

import structlog
from structlog.typing import EventDict, WrappedLogger


def _both(logger: WrappedLogger, name: str, event: EventDict) -> str:
    """Render *event* as a JSON line and as a console line."""
    json_line = structlog.processors.JSONRenderer()(logger, name, dict(event))
    console = structlog.dev.ConsoleRenderer(
        colors=False, exception_formatter=structlog.dev.plain_traceback
    )(logger, name, dict(event))
    return f"{json_line}\n{console}"


@contextmanager
def rendered_logs() -> Generator[io.StringIO]:
    """Capture what the JSON and console renderers write (``main._configure_logging``)."""
    previous = structlog.get_config()
    output = io.StringIO()
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.format_exc_info,
            _both,
        ],
        logger_factory=structlog.PrintLoggerFactory(file=output),
        cache_logger_on_first_use=False,
    )
    try:
        yield output
    finally:
        structlog.configure(**previous)
