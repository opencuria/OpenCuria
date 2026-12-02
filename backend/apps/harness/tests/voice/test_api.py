"""Voice REST API: body limits, permissions, ownership and saved settings."""

from __future__ import annotations

import base64
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from django.test import Client

from apps.accounts.models import APIKey, APIKeyPermission
from apps.harness.voice.provider import VoiceAccount
from apps.harness.voice.schemas import (
    MAX_AUDIO_BYTES,
    MAX_DURATION_MS,
    VoiceConfig,
    VoiceTranscribeIn,
    VoiceTranscript,
)
from apps.harness.voice.service import VoiceService
from common.utils import hash_token


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("endpoint", ["transcribe", "recordings"])
def test_full_length_requests_pass_http_body_limits(
    harness_workspace, monkeypatch, ten_minute_recording, endpoint
) -> None:
    """Exercise Django's actual JSON body reader, not just direct schema parsing."""
    service = SimpleNamespace(
        transcribe=AsyncMock(
            return_value=VoiceTranscript(
                text="hello", segments=[], timing="approximate"
            )
        ),
        save_recording=AsyncMock(return_value="/workspace/test.json"),
    )
    monkeypatch.setattr("apps.harness.api.voice.VoiceService", lambda: service)
    token = "voice-long-recording-key"
    APIKey.objects.create(
        user=harness_workspace.created_by,
        name="voice",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=[
            APIKeyPermission.HARNESS_RUN.value,
            APIKeyPermission.TERMINAL_ACCESS.value,
        ],
    )
    body = (
        ten_minute_recording
        if endpoint == "recordings"
        else {
            "audio_base64": base64.b64encode(b"a" * MAX_AUDIO_BYTES).decode(),
            "mime_type": "audio/webm;codecs=opus",
            "duration_ms": MAX_DURATION_MS,
        }
    )
    response = Client().post(
        f"/api/v1/workspaces/{harness_workspace.id}/voice/{endpoint}/",
        data=json.dumps(body),
        content_type="application/json",
        HTTP_X_API_KEY=token,
        HTTP_X_ORGANIZATION_ID=str(harness_workspace.runner.organization_id),
    )
    assert response.status_code == 200, response.content
    assert service.transcribe.await_count + service.save_recording.await_count == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("permission", "endpoint", "status"),
    [
        ([], "transcribe", 403),
        ([APIKeyPermission.HARNESS_RUN.value], "transcribe", 200),
        ([APIKeyPermission.HARNESS_RUN.value], "recordings", 403),
        (
            [
                APIKeyPermission.HARNESS_RUN.value,
                APIKeyPermission.TERMINAL_ACCESS.value,
            ],
            "recordings",
            200,
        ),
    ],
)
def test_voice_api_permission_boundaries(
    harness_workspace, monkeypatch, recording, permission, endpoint, status
) -> None:
    """Persisting artifacts needs workspace-write authority beyond dictation."""
    service = SimpleNamespace(
        transcribe=AsyncMock(
            return_value=VoiceTranscript(
                text="hello", segments=[], timing="approximate"
            )
        ),
        save_recording=AsyncMock(return_value="/workspace/test.json"),
    )
    monkeypatch.setattr("apps.harness.api.voice.VoiceService", lambda: service)
    token = "voice-test-key"
    APIKey.objects.create(
        user=harness_workspace.created_by,
        name="voice",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=permission,
    )
    body = (
        recording
        if endpoint == "recordings"
        else {
            "audio_base64": "YQ==",
            "mime_type": "audio/webm",
            "model": "test",
            "duration_ms": 1000,
        }
    )
    response = Client().post(
        f"/api/v1/workspaces/{harness_workspace.id}/voice/{endpoint}/",
        data=json.dumps(body),
        content_type="application/json",
        HTTP_X_API_KEY=token,
        HTTP_X_ORGANIZATION_ID=str(harness_workspace.runner.organization_id),
    )
    assert response.status_code == status
    assert service.transcribe.await_count + service.save_recording.await_count == (
        1 if status == 200 else 0
    )


@pytest.mark.parametrize("audio", ["not-base64", ""])
async def test_invalid_audio_is_rejected_before_provider(monkeypatch, audio) -> None:
    """Malformed audio never triggers a billable request."""
    provider = SimpleNamespace(transcribe=AsyncMock())
    with pytest.raises(ValueError):
        await VoiceService(provider).transcribe(
            uuid.uuid4(),
            1,
            VoiceTranscribeIn(
                audio_base64=audio, mime_type="audio/webm", model="test", duration_ms=1
            ),
        )
    provider.transcribe.assert_not_awaited()


@pytest.mark.django_db(transaction=True)
def test_voice_api_rejects_other_owners(harness_workspace, monkeypatch) -> None:
    """Even an org member with run permission cannot read another owner's config."""
    from django.contrib.auth import get_user_model

    from apps.organizations.models import Membership, MembershipRole

    other = get_user_model().objects.create_user(email="other-voice@example.com")
    Membership.objects.create(
        user=other,
        organization=harness_workspace.runner.organization,
        role=MembershipRole.MEMBER,
    )
    token = "other-voice-key"
    APIKey.objects.create(
        user=other,
        name="voice",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=[APIKeyPermission.HARNESS_RUN.value],
    )
    service = SimpleNamespace(config=AsyncMock())
    monkeypatch.setattr("apps.harness.api.voice.VoiceService", lambda: service)
    response = Client().get(
        f"/api/v1/workspaces/{harness_workspace.id}/voice/config/",
        HTTP_X_API_KEY=token,
        HTTP_X_ORGANIZATION_ID=str(harness_workspace.runner.organization_id),
    )
    assert response.status_code == 404
    service.config.assert_not_awaited()


async def test_saved_speech_model_is_authoritative(monkeypatch) -> None:
    """A stale composer cannot override the model configured in Settings."""
    provider = SimpleNamespace(transcribe=AsyncMock(return_value={"text": "hello"}))
    service = VoiceService(provider)
    monkeypatch.setattr(
        service,
        "_accounts",
        lambda *args: {"openrouter": VoiceAccount("openrouter", "secret")},
    )
    monkeypatch.setattr(
        service, "_speech_model", lambda *args: "openrouter/saved-speech"
    )
    monkeypatch.setattr(service, "_cleanup_model", lambda *args: ("cleanup", ""))
    monkeypatch.setattr(service, "_clean", AsyncMock(return_value="hello"))
    result = await service.transcribe(
        uuid.uuid4(),
        1,
        VoiceTranscribeIn(
            audio_base64="YXVkaW8=",
            mime_type="audio/webm",
            duration_ms=1000,
            model="openrouter/stale-composer",
        ),
    )
    assert provider.transcribe.await_args.args[1] == "saved-speech"
    assert result.speech_model == "openrouter/saved-speech"
    assert result.raw_text == "hello"
    assert not result.cleanup_warning


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("permissions", "status"), [([], 403), ([APIKeyPermission.HARNESS_RUN.value], 200)]
)
def test_voice_settings_config_permission_boundary(
    harness_workspace, monkeypatch, permissions, status
) -> None:
    """Org-level Settings discovery does not require or bypass workspace access."""

    service = SimpleNamespace(
        config=AsyncMock(return_value=VoiceConfig(available=True))
    )
    monkeypatch.setattr("apps.harness.api.voice.VoiceService", lambda: service)
    token = "voice-settings-key"
    APIKey.objects.create(
        user=harness_workspace.created_by,
        name="voice-settings",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=permissions,
    )
    response = Client().get(
        "/api/v1/voice/config/",
        HTTP_X_API_KEY=token,
        HTTP_X_ORGANIZATION_ID=str(harness_workspace.runner.organization_id),
    )
    assert response.status_code == status
    assert service.config.await_count == (1 if status == 200 else 0)
