"""REST tests for org-wide provider model defaults and ChatGPT OAuth."""

from __future__ import annotations

import json
import uuid
from unittest.mock import AsyncMock

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.accounts.models import APIKeyPermission
from apps.harness.agent_settings.service import ProviderConfigService
from apps.harness.models.provider_accounts import ProviderConfig
from apps.harness.provider_accounts.service import ProviderAccountService
from apps.harness.providers.chatgpt_oauth import (
    DeviceFlowPollResult,
    DeviceFlowStart,
    OAuthTokens,
)
from apps.harness.tests.helpers import api_client
from apps.organizations.models import Membership, MembershipRole, Organization
from common.exceptions import NotFoundError


@pytest.fixture
def provider_setup(db):
    """Create an org member, an org admin and an outsider; no workspace needed."""
    users = get_user_model()
    org = Organization.objects.create(
        name=f"Provider API {uuid.uuid4().hex[:6]}",
        slug=f"provider-api-{uuid.uuid4().hex[:10]}",
    )
    owner = users.objects.create_user(
        email=f"provider-owner-{uuid.uuid4().hex[:8]}@example.com", password="secret"
    )
    admin = users.objects.create_user(
        email=f"provider-admin-{uuid.uuid4().hex[:8]}@example.com", password="secret"
    )
    outsider = users.objects.create_user(
        email=f"provider-outsider-{uuid.uuid4().hex[:8]}@example.com", password="secret"
    )
    Membership.objects.create(user=owner, organization=org, role=MembershipRole.MEMBER)
    Membership.objects.create(user=admin, organization=org, role=MembershipRole.ADMIN)
    return {"org": org, "owner": owner, "admin": admin, "outsider": outsider}


READ = [APIKeyPermission.HARNESS_READ.value]
RUN = [APIKeyPermission.HARNESS_RUN.value]
PROVIDERS = [APIKeyPermission.HARNESS_PROVIDERS.value]
BOTH = READ + RUN
ORG_URL = "/api/v1/provider-config/"
DEFAULT_FIELDS = {
    "small_model",
    "small_effort",
    "speech_model",
    "voice_cleanup_model",
}


@pytest.mark.django_db(transaction=True)
def test_provider_defaults_roundtrip_has_only_model_fields(provider_setup):
    client = api_client(
        user=provider_setup["admin"], org=provider_setup["org"], permissions=BOTH
    )

    missing = client.get(ORG_URL)
    assert missing.status_code == 200
    assert set(missing.json()) == DEFAULT_FIELDS
    assert all(value == "" for value in missing.json().values())

    put = client.put(
        ORG_URL,
        data=json.dumps(
            {
                "small_model": "model-b",
                "small_effort": "low",
            }
        ),
        content_type="application/json",
    )
    assert put.status_code == 200, put.content[:500]
    assert set(put.json()) == DEFAULT_FIELDS
    assert put.json() == {
        "small_model": "model-b",
        "small_effort": "low",
        "speech_model": "",
        "voice_cleanup_model": "",
    }
    assert client.get(ORG_URL).json() == put.json()
    assert ProviderConfig.objects.filter(organization=provider_setup["org"]).exists()


@pytest.mark.django_db(transaction=True)
def test_voice_defaults_roundtrip_and_partial_save_preserves_choices(provider_setup):
    """Org settings persist; a save without voice fields keeps the voice choices."""
    client = api_client(
        user=provider_setup["admin"], org=provider_setup["org"], permissions=BOTH
    )
    saved = client.put(
        ORG_URL,
        data=json.dumps(
            {
                "speech_model": "openrouter/openai/whisper-large-v3",
                "voice_cleanup_model": "openrouter/acme/editor",
            }
        ),
        content_type="application/json",
    )
    assert saved.status_code == 200
    assert saved.json()["speech_model"] == "openrouter/openai/whisper-large-v3"
    partial = client.put(
        ORG_URL,
        data=json.dumps({"small_model": "new-small"}),
        content_type="application/json",
    )
    assert partial.status_code == 200
    assert partial.json()["speech_model"] == saved.json()["speech_model"]
    assert partial.json()["voice_cleanup_model"] == "openrouter/acme/editor"
    cleared = client.put(
        ORG_URL,
        data=json.dumps({"speech_model": "", "voice_cleanup_model": ""}),
        content_type="application/json",
    )
    assert cleared.status_code == 200
    assert cleared.json()["speech_model"] == ""
    assert cleared.json()["voice_cleanup_model"] == ""


def test_provider_config_schema_has_no_connection_fields():
    """Defaults schemas cannot accept or expose provider credentials/status."""
    from apps.harness.schemas import ProviderConfigIn, ProviderConfigOut

    assert set(ProviderConfigIn.model_fields) == DEFAULT_FIELDS
    assert set(ProviderConfigOut.model_fields) == DEFAULT_FIELDS


@pytest.mark.django_db(transaction=True)
def test_saving_defaults_does_not_mutate_or_delete_provider_accounts(provider_setup):
    org, owner = provider_setup["org"], provider_setup["owner"]
    accounts = ProviderAccountService()
    account = accounts.save_account(
        organization_id=org.id,
        user=owner,
        provider="openrouter",
        payload={
            "label": "Personal OpenRouter",
            "api_key": "sk-account-secret",
            "base_url": "https://router.example/v1",
        },
    )
    original_config = dict(account.config)

    client = api_client(user=provider_setup["admin"], org=org, permissions=BOTH)
    response = client.put(
        ORG_URL,
        data=json.dumps(
            {
                "small_model": "small",
                "api_key": "sk-ignored",
                "base_url": "https://ignored.example/v1",
            }
        ),
        content_type="application/json",
    )

    assert response.status_code == 200, response.content[:500]
    account.refresh_from_db()
    assert account.id == accounts.selected_accounts(org.id, owner.id)["openrouter"].id
    assert account.config == original_config
    assert accounts.get_credentials(account)["api_key"] == "sk-account-secret"
    assert ProviderConfig.objects.filter(organization=org).exists()

    assert client.delete(ORG_URL).status_code == 405


@pytest.mark.django_db(transaction=True)
def test_provider_config_permissions_and_membership(provider_setup):
    org, owner, outsider = (
        provider_setup["org"],
        provider_setup["owner"],
        provider_setup["outsider"],
    )
    read_client = api_client(user=owner, org=org, permissions=READ)
    run_client = api_client(user=owner, org=org, permissions=RUN)
    denied_put = read_client.put(
        ORG_URL,
        data=json.dumps({"small_model": "x"}),
        content_type="application/json",
    )
    assert denied_put.status_code == 403
    assert denied_put.json()["code"] == "permission_denied"
    assert run_client.get(ORG_URL).status_code == 403

    # Org-wide defaults apply to everyone: members read them, admins change them.
    member = api_client(user=owner, org=org, permissions=BOTH)
    assert member.get(ORG_URL).status_code == 200
    member_put = member.put(
        ORG_URL,
        data=json.dumps({"small_model": "x"}),
        content_type="application/json",
    )
    assert member_put.status_code == 403
    assert member_put.json()["code"] == "forbidden"
    assert not ProviderConfig.objects.filter(organization=org).exists()
    admin = api_client(user=provider_setup["admin"], org=org, permissions=BOTH)
    assert (
        admin.put(
            ORG_URL,
            data=json.dumps({"small_model": "x"}),
            content_type="application/json",
        ).status_code
        == 200
    )

    outsider_client = api_client(user=outsider, org=org, permissions=BOTH)
    assert outsider_client.get(ORG_URL).status_code == 404
    assert Client().get(ORG_URL).status_code == 401


@pytest.mark.django_db(transaction=True)
def test_provider_models_use_the_callers_selected_account(provider_setup, monkeypatch):
    from apps.harness.providers.models_catalog import ProviderModel

    org, owner = provider_setup["org"], provider_setup["owner"]
    ProviderAccountService().save_account(
        organization_id=org.id,
        user=owner,
        provider="openrouter",
        payload={"label": "Router", "api_key": "sk-models"},
    )

    def fake_list(*, organization_id, **kwargs):  # type: ignore[no-untyped-def]
        assert organization_id == org.id
        assert kwargs["user_id"] == owner.id
        return [
            ProviderModel(
                id="openrouter/acme/fast",
                name="Fast",
                provider="openrouter",
                reasoning_efforts=("high",),
                default_effort="high",
                supports_tools=True,
                context_length=128000,
                max_output_tokens=16384,
            )
        ]

    monkeypatch.setattr(
        "apps.harness.engines.service.list_merged_provider_models", fake_list
    )
    client = api_client(user=owner, org=org, permissions=READ)
    response = client.get("/api/v1/harness/engines/native/models/")
    assert response.status_code == 200, response.content[:500]
    assert response.json()[0]["id"] == "openrouter/acme/fast"
    assert response.json()[0]["provider"] == "openrouter"
    assert response.json()[0]["reasoning_efforts"] == ["high"]
    assert client.get("/api/v1/provider-config/models/").status_code == 404


@pytest.mark.django_db(transaction=True)
def test_chatgpt_oauth_start_status_and_cancel(provider_setup, monkeypatch):
    """OAuth flow IDs survive polling/cancel, and returned account metadata is safe."""
    client = api_client(
        user=provider_setup["owner"], org=provider_setup["org"], permissions=PROVIDERS
    )
    base = "/api/v1/provider-config/providers/chatgpt/oauth/"

    monkeypatch.setattr(
        "apps.harness.providers.chatgpt_oauth.start_device_flow",
        AsyncMock(
            return_value=DeviceFlowStart(
                "auth-1", "ABCD-1234", "https://auth.openai.com/codex/device", 5
            )
        ),
    )
    monkeypatch.setattr(
        "apps.harness.providers.chatgpt_oauth.poll_device_flow_once",
        AsyncMock(
            side_effect=[
                DeviceFlowPollResult(status="pending"),
                DeviceFlowPollResult(
                    status="complete",
                    tokens=OAuthTokens(
                        "access-token", "refresh-token", 9999999999, "acc-42", None
                    ),
                ),
            ]
        ),
    )
    start = client.post(f"{base}start/", data={}, content_type="application/json")
    assert start.status_code == 200, start.content[:500]
    body = start.json()
    assert body["user_code"] == "ABCD-1234"
    assert body["expires_in"] == 600
    flow_id = body["flow_id"]
    assert client.get(f"{base}status/").status_code == 422
    assert client.get(f"{base}status/?flow_id=invalid").status_code == 422
    for payload in ({}, {"flow_id": None}, {"flow_id": "invalid"}):
        response = client.post(
            f"{base}cancel/", data=payload, content_type="application/json"
        )
        assert response.status_code == 422

    read_client = api_client(
        user=provider_setup["owner"], org=provider_setup["org"], permissions=READ
    )
    assert read_client.get(f"{base}status/?flow_id={flow_id}").status_code == 403
    denied_cancel = read_client.post(
        f"{base}cancel/", data={"flow_id": flow_id}, content_type="application/json"
    )
    assert denied_cancel.status_code == 403

    pending = client.get(f"{base}status/?flow_id={flow_id}")
    assert pending.status_code == 200
    assert pending.json()["status"] == "pending"

    complete = client.get(f"{base}status/?flow_id={flow_id}")
    assert complete.status_code == 200
    assert complete.json() == {"status": "connected", "account_id": "acc-42"}

    rows = ProviderAccountService().list_accounts(
        provider_setup["org"].id, provider_setup["owner"].id, "chatgpt"
    )
    assert len(rows) == 1
    assert rows[0]["account_id"] == "acc-42"
    assert "access-token" not in repr(rows)

    cancel_flow_id = client.post(
        f"{base}start/", data={}, content_type="application/json"
    ).json()["flow_id"]
    cancelled = client.post(
        f"{base}cancel/",
        data=json.dumps({"flow_id": cancel_flow_id}),
        content_type="application/json",
    )
    assert cancelled.status_code == 204
    status = client.get(f"{base}status/?flow_id={cancel_flow_id}")
    assert status.json()["status"] == "cancelled"


@pytest.mark.django_db
def test_save_config_upserts_defaults_and_efforts(organization) -> None:
    """Defaults and reasoning efforts are saved on create and updated on upsert."""
    service = ProviderConfigService()
    config = service.save_config(
        organization_id=organization.id,
        small_model="model-b",
        small_effort="low",
    )
    assert config.small_model == "model-b"
    assert config.small_effort == "low"

    updated = service.save_config(
        organization_id=organization.id,
        small_model="model-d",
        small_effort="medium",
    )
    assert updated.id == config.id
    assert updated.small_model == "model-d"
    assert updated.small_effort == "medium"
    assert ProviderConfig.objects.filter(organization_id=organization.id).count() == 1


@pytest.mark.django_db
def test_get_missing_config_raises(organization) -> None:
    """Missing config raises NotFoundError."""
    service = ProviderConfigService()
    with pytest.raises(NotFoundError):
        service.get_config(organization.id)
