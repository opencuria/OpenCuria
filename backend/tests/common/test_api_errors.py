"""Tests for the HTTP error payloads shared by the REST adapters."""

from __future__ import annotations

from common.api_errors import api_key_permission_denied, error_status
from common.exceptions import ConflictError, NotFoundError, ServiceError
from common.schemas import CredentialGapOut, ErrorOut


class _GapError(ConflictError):
    """A service error that carries missing plugin credentials."""

    def __init__(self, gaps: list[dict[str, str]]) -> None:
        super().__init__(
            "Plugin credentials missing", code="missing_plugin_credentials"
        )
        self.gaps = gaps


def test_api_key_permission_denied_names_the_missing_permission() -> None:
    """A scoped API key without the permission gets 403 permission_denied."""
    answer = api_key_permission_denied("workspaces:write")

    assert answer.status_code == 403
    assert answer.value == {
        "detail": "API key lacks permission: workspaces:write",
        "code": "permission_denied",
    }


def test_error_status_carries_the_service_message_and_code() -> None:
    """The error's message and code become the body with the given status."""
    answer = error_status(404, NotFoundError("Workspace"))

    assert answer.status_code == 404
    assert answer.value == ErrorOut(detail="Workspace not found", code="not_found")
    assert answer.value.gaps is None


def test_error_status_keeps_the_default_service_code() -> None:
    """A plain service error answers with code service_error."""
    answer = error_status(400, ServiceError("Bad input"))

    assert answer.value.code == "service_error"
    assert answer.value.detail == "Bad input"


def test_error_status_includes_credential_gaps_when_the_error_has_them() -> None:
    """Missing plugin credentials are part of the error body."""
    gap = {
        "plugin_id": "p-1",
        "plugin_name": "GitHub",
        "key": "token",
        "service_id": "s-1",
        "service_name": "GitHub token",
        "credential_type": "env",
    }

    answer = error_status(409, _GapError([gap]))

    assert answer.status_code == 409
    assert answer.value.code == "missing_plugin_credentials"
    assert answer.value.gaps == [CredentialGapOut(**gap)]
