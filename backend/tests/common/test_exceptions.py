"""Tests for the service exception hierarchy the adapters map to answers."""

from __future__ import annotations

import pytest

from common.exceptions import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    ServiceError,
    ServiceUnavailableError,
    TooManyAttemptsError,
)


def test_service_error_keeps_message_and_code() -> None:
    """The message is the exception text; the code defaults to service_error."""
    error = ServiceError("Something failed")

    assert error.message == "Something failed"
    assert error.code == "service_error"
    assert str(error) == "Something failed"
    assert ServiceError("x", code="custom").code == "custom"


def test_not_found_echoes_the_identifier_only_when_given() -> None:
    """Omitting the identifier keeps the requested ID out of the message."""
    named = NotFoundError("Workspace", "ws-1")
    anonymous = NotFoundError("Workspace")

    assert named.message == "Workspace 'ws-1' not found"
    assert named.identifier == "ws-1"
    assert anonymous.message == "Workspace not found"
    assert anonymous.identifier is None
    assert named.resource == anonymous.resource == "Workspace"
    assert named.code == anonymous.code == "not_found"


@pytest.mark.parametrize(
    ("error", "message", "code"),
    [
        (ConflictError("Busy"), "Busy", "conflict"),
        (ConflictError("Busy", code="locked"), "Busy", "locked"),
        (InvalidRequestError("Missing id"), "Missing id", "invalid_request"),
        (AuthenticationError(), "Authentication failed", "authentication_error"),
        (AuthenticationError("Expired"), "Expired", "authentication_error"),
        (
            TooManyAttemptsError(),
            "Too many attempts. Try again later.",
            "too_many_attempts",
        ),
        (ServiceUnavailableError("Down"), "Down", "service_unavailable"),
        (ServiceUnavailableError("Down", code="worker"), "Down", "worker"),
    ],
)
def test_subclasses_set_their_code(
    error: ServiceError, message: str, code: str
) -> None:
    """Each subclass is a ServiceError with its own default code."""
    assert isinstance(error, ServiceError)
    assert error.message == message
    assert error.code == code
    assert str(error) == message
