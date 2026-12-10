"""Capture log lines as the configured logging pipeline renders them.

``structlog.testing.capture_logs`` replaces every processor, so it cannot show
what reaches a log line. :func:`rendered_logs` adds handlers with the
production JSON formatter and the development console formatter to the root
logger instead: the events run through the real processors (including the
``secret_safe`` one) and both renderers.
"""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field

from config.settings.logging_setup import LogFormat, processor_formatter

#: Stands for a provider answer, user input or a credential in an exception.
SECRET = "sk-secret-0f3a9c"


@dataclass
class RenderedLogs:
    """What the JSON and console handlers wrote while the capture was open."""

    json_lines: io.StringIO = field(default_factory=io.StringIO)
    console_lines: io.StringIO = field(default_factory=io.StringIO)

    @property
    def text(self) -> str:
        """Return both renderings, JSON first."""
        return self.json_lines.getvalue() + self.console_lines.getvalue()

    def events(self, name: str) -> list[dict[str, object]]:
        """Return the JSON records of the event *name*."""
        records = [json.loads(line) for line in self.json_lines.getvalue().splitlines()]
        return [record for record in records if record.get("event") == name]

    def event(self, name: str) -> dict[str, object]:
        """Return the only JSON record of the event *name*."""
        (record,) = self.events(name)
        return record

    def assert_type_only(
        self, name: str, error: str = "RuntimeError", key: str = "error_type"
    ) -> dict[str, object]:
        """Assert *name* was logged with *error*'s type name but never ``SECRET``."""
        record = self.events(name)[-1]
        assert record.get(key) == error, record
        assert name in self.console_lines.getvalue()
        assert SECRET not in self.text
        return record

    def assert_secret_safe(self, name: str, error: str = "RuntimeError") -> None:
        """Assert *name* was logged with *error*'s frames but never ``SECRET``."""
        record = self.events(name)[-1]
        exception = str(record.get("exception", ""))
        assert exception.startswith("Traceback (most recent call last)"), record
        assert error in exception, exception
        assert "secret_safe" not in record
        assert name in self.console_lines.getvalue()
        assert SECRET not in self.text


@contextmanager
def rendered_logs() -> Generator[RenderedLogs]:
    """Render every record from DEBUG on as JSON and as console lines."""
    captured = RenderedLogs()
    handlers: list[logging.Handler] = []
    formats: tuple[tuple[io.StringIO, LogFormat], ...] = (
        (captured.json_lines, "json"),
        (captured.console_lines, "console"),
    )
    for stream, log_format in formats:
        handler = logging.StreamHandler(stream)
        handler.setFormatter(processor_formatter(log_format))
        handlers.append(handler)
    root = logging.getLogger()
    previous = root.level
    root.setLevel(logging.DEBUG)
    for handler in handlers:
        root.addHandler(handler)
    try:
        yield captured
    finally:
        for handler in handlers:
            root.removeHandler(handler)
        root.setLevel(previous)
