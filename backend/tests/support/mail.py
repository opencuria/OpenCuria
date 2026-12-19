"""Turn email on for a test and send background mail at once.

Tests run with Django's in-memory email backend (``mail.outbox``).
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from typing import TypeVar

import pytest
from pytest_django.fixtures import Settings

from common import mail

T = TypeVar("T")

#: The sender tests configure.
TEST_SENDER = "OpenCuria <noreply@test.local>"


class InlineExecutor:
    """An executor that runs each task in the caller's thread."""

    def submit(self, fn: Callable[..., T], /, *args: object) -> Future[T]:
        """Run *fn* now and return its settled future."""
        future: Future[T] = Future()
        try:
            future.set_result(fn(*args))
        except Exception as exc:  # noqa: BLE001 -- a future carries any failure
            future.set_exception(exc)
        return future


def enable_email(settings: Settings) -> None:
    """Configure an SMTP host so the instance sends email."""
    settings.SMTP_HOST = "smtp.test.local"
    settings.DEFAULT_FROM_EMAIL = TEST_SENDER


def send_inline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make ``send_email_later`` deliver before it returns."""
    monkeypatch.setattr(mail, "_background", InlineExecutor())
