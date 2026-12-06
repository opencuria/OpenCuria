"""Error answers of the voice endpoints."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from django.test import Client

from apps.accounts.models import APIKey, APIKeyPermission
from apps.runners.models.workspaces import Workspace
from common.utils import hash_token

TOKEN = "voice-errors-key"


def _get_settings_config(workspace: Workspace) -> object:
    APIKey.objects.create(
        user=workspace.created_by,
        name="voice-errors",
        key_hash=hash_token(TOKEN),
        key_prefix=TOKEN[:12],
        permissions=[APIKeyPermission.HARNESS_RUN.value],
    )
    return Client().get(
        "/api/v1/voice/config/",
        HTTP_X_API_KEY=TOKEN,
        HTTP_X_ORGANIZATION_ID=str(workspace.runner.organization_id),
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("error", "status"),
    [(ValueError("bad"), 400), (TimeoutError("slow"), 502), (RuntimeError("x"), 502)],
)
def test_runner_and_validation_failures_are_answered(
    harness_workspace, monkeypatch, error, status
):
    service = SimpleNamespace(config=AsyncMock(side_effect=error))
    monkeypatch.setattr("apps.harness.api.voice.VoiceService", lambda: service)
    assert _get_settings_config(harness_workspace).status_code == status


@pytest.mark.django_db(transaction=True)
def test_unexpected_errors_are_server_errors_not_relayed(
    harness_workspace, monkeypatch
):
    """A bug surfaces as a server error instead of a 502 echoing its text."""
    service = SimpleNamespace(config=AsyncMock(side_effect=KeyError("internal")))
    monkeypatch.setattr("apps.harness.api.voice.VoiceService", lambda: service)
    with pytest.raises(KeyError, match="internal"):
        _get_settings_config(harness_workspace)
