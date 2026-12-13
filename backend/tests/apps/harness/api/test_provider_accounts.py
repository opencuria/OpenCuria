"""REST contract and authorization tests for named provider accounts and ChatGPT OAuth."""

from __future__ import annotations

import json
import uuid
from unittest.mock import AsyncMock

import pytest

from apps.accounts.models import APIKeyPermission
from apps.harness.api import provider_accounts as provider_accounts_api
from apps.harness.models.provider_accounts import ProviderOAuthFlow
from apps.harness.provider_accounts import catalog as model_catalog_service
from apps.harness.provider_accounts.service import ProviderAccountService
from apps.harness.providers.base import ProviderError
from apps.harness.providers.chatgpt_oauth import (
    DeviceFlowPollResult,
    DeviceFlowStart,
    OAuthError,
    OAuthTokens,
)
from apps.organizations.models import Membership, MembershipRole
from common.exceptions import AuthenticationError, NotFoundError
from tests.apps.accounts.factories import create_user
from tests.apps.harness.support.helpers import api_client

ACCOUNTS = "/api/v1/provider-config/accounts/"

PROVIDERS = [APIKeyPermission.HARNESS_PROVIDERS.value]
READ = [APIKeyPermission.HARNESS_READ.value]
OAUTH = "/api/v1/provider-config/providers/chatgpt/oauth/"


@pytest.fixture
def accounts_setup(organization):
    admin = create_user(email=f"pa-{uuid.uuid4().hex[:8]}@example.com", password="x")
    member = create_user(email=f"pm-{uuid.uuid4().hex[:8]}@example.com", password="x")
    outsider = create_user(email=f"po-{uuid.uuid4().hex[:8]}@example.com", password="x")
    Membership.objects.create(
        user=admin, organization=organization, role=MembershipRole.ADMIN
    )
    Membership.objects.create(
        user=member, organization=organization, role=MembershipRole.MEMBER
    )
    return organization, admin, member, outsider


def _post(client, provider, values):
    return client.post(
        f"{ACCOUNTS}{provider}/",
        data=json.dumps(values),
        content_type="application/json",
    )


def _put(client, provider, account_id, values):
    return client.put(
        f"{ACCOUNTS}{provider}/{account_id}/",
        data=json.dumps(values),
        content_type="application/json",
    )


@pytest.mark.django_db(transaction=True)
def test_account_create_visibility_shared_write_acl_and_secret_masking(accounts_setup):
    org, admin, member, _outsider = accounts_setup
    member_client = api_client(member, org, PROVIDERS)
    admin_client = api_client(admin, org, PROVIDERS)

    personal = _post(
        member_client,
        "openrouter",
        {"label": "Personal", "api_key": "sk-private-1234"},
    )
    assert personal.status_code == 201, personal.content[:500]
    personal_body = personal.json()
    assert personal_body["is_active"] is True
    assert personal_body["scope"] == "personal"
    assert personal_body["api_key_hint"] == "••••1234"
    assert "sk-private-1234" not in personal.content.decode()
    personal_id = personal_body["id"]
    assert admin_client.get(ACCOUNTS).json() == []

    shared = _post(
        admin_client,
        "openrouter",
        {"label": "Org", "shared": True, "api_key": "sk-org-5678"},
    )
    assert shared.status_code == 201, shared.content[:500]
    assert shared.json()["scope"] == "organization"
    assert "sk-org-5678" not in shared.content.decode()
    assert {row["id"] for row in member_client.get(ACCOUNTS).json()} == {
        personal_id,
        shared.json()["id"],
    }

    denied_write = _put(
        member_client,
        "openrouter",
        shared.json()["id"],
        {"api_key": "sk-member-must-not-change"},
    )
    assert denied_write.status_code == 403
    shared_account = ProviderAccountService().get_account(
        org.id, member.id, shared.json()["id"]
    )
    assert (
        ProviderAccountService().get_credentials(shared_account)["api_key"]
        == "sk-org-5678"
    )

    selected = member_client.put(
        "/api/v1/provider-config/selection/openrouter/",
        data=json.dumps({"account_id": shared.json()["id"]}),
        content_type="application/json",
    )
    assert selected.status_code == 204
    none = member_client.put(
        "/api/v1/provider-config/selection/openrouter/",
        data=json.dumps({"account_id": None}),
        content_type="application/json",
    )
    assert none.status_code == 204
    assert not any(row["is_active"] for row in member_client.get(ACCOUNTS).json())


@pytest.mark.django_db(transaction=True)
def test_account_update_preserves_omitted_secrets_and_normalizes_models(accounts_setup):
    org, _admin, member, _outsider = accounts_setup
    client = api_client(member, org, PROVIDERS)
    created = _post(
        client,
        "openai-compatible",
        {
            "label": "Local endpoint",
            "base_url": "https://local.example/v1/",
            "api_key": "sk-initial-secret",
            "models": [" a ", "a", "b"],
        },
    )
    assert created.status_code == 201, created.content[:500]
    account_id = created.json()["id"]
    assert created.json()["base_url"] == "https://local.example/v1"
    assert created.json()["models"] == ["a", "b"]
    assert created.json()["api_key_hint"] == "••••cret"
    assert "sk-initial-secret" not in created.content.decode()

    omitted_models = _put(
        client,
        "openai-compatible",
        account_id,
        {"base_url": "https://local.example/v1", "label": "Renamed"},
    )
    assert omitted_models.status_code == 200, omitted_models.content[:500]
    assert omitted_models.json()["models"] == ["a", "b"]
    assert omitted_models.json()["api_key_hint"] == "••••cret"

    cleared_models = _put(
        client,
        "openai-compatible",
        account_id,
        {"base_url": "https://local.example/v1", "models": [], "api_key": ""},
    )
    assert cleared_models.status_code == 200
    assert cleared_models.json()["models"] == []
    assert cleared_models.json()["api_key_hint"] == "••••cret"
    credentials = ProviderAccountService().get_credentials(
        ProviderAccountService().get_account(org.id, member.id, account_id)
    )
    assert credentials["api_key"] == "sk-initial-secret"

    invalid_models = _put(
        client,
        "openai-compatible",
        account_id,
        {"models": ["valid", "  "]},
    )
    assert invalid_models.status_code == 400


@pytest.mark.django_db(transaction=True)
def test_account_mutation_rejects_foreign_account_and_provider_mismatch(accounts_setup):
    org, admin, member, _outsider = accounts_setup
    member_client = api_client(member, org, PROVIDERS)
    admin_client = api_client(admin, org, PROVIDERS)
    personal = _post(
        member_client,
        "openrouter",
        {"label": "Personal", "api_key": "private-key"},
    )
    assert personal.status_code == 201
    account_id = personal.json()["id"]

    assert (
        _put(admin_client, "openrouter", account_id, {"label": "not mine"}).status_code
        == 404
    )
    assert (
        _put(
            member_client, "chatgpt", account_id, {"label": "wrong provider"}
        ).status_code
        == 404
    )
    deleted = member_client.delete(f"{ACCOUNTS}openrouter/{account_id}/")
    assert deleted.status_code == 204
    assert member_client.get(ACCOUNTS).json() == []


@pytest.mark.django_db(transaction=True)
def test_account_validation_and_bedrock_auth_credentials(accounts_setup):
    org, _admin, member, _outsider = accounts_setup
    client = api_client(member, org, PROVIDERS)

    for base_url in ("https://", "http:///x", "ftp://host.example/v1"):
        bad = _post(
            client,
            "openai-compatible",
            {"label": "Bad endpoint", "base_url": base_url},
        )
        assert bad.status_code == 400

    bad_bedrock = _post(
        client,
        "amazon-bedrock",
        {"label": "AWS", "auth_method": "invalid"},
    )
    assert bad_bedrock.status_code == 400
    missing_bedrock_credentials = _post(
        client,
        "amazon-bedrock",
        {"label": "AWS", "auth_method": "access_keys"},
    )
    assert missing_bedrock_credentials.status_code == 400

    access_keys = _post(
        client,
        "amazon-bedrock",
        {
            "label": "AWS keys",
            "auth_method": "access_keys",
            "region": "eu-central-1",
            "access_key_id": "AKIA123",
            "secret_access_key": "aws-secret-value",
        },
    )
    assert access_keys.status_code == 201, access_keys.content[:500]
    assert access_keys.json()["auth_method"] == "access_keys"
    assert access_keys.json()["region"] == "eu-central-1"
    assert "aws-secret-value" not in access_keys.content.decode()
    access_account = ProviderAccountService().get_account(
        org.id, member.id, access_keys.json()["id"]
    )
    assert (
        ProviderAccountService().get_credentials(access_account)["secret_access_key"]
        == "aws-secret-value"
    )

    bearer = _post(
        client,
        "amazon-bedrock",
        {
            "label": "AWS bearer",
            "auth_method": "bearer",
            "bearer_token": "bearer-secret",
        },
    )
    assert bearer.status_code == 201, bearer.content[:500]
    assert bearer.json()["auth_method"] == "bearer"
    assert bearer.json()["api_key_hint"] == "••••cret"
    bearer_account = ProviderAccountService().get_account(
        org.id, member.id, bearer.json()["id"]
    )
    assert (
        ProviderAccountService().get_credentials(bearer_account)["bearer_token"]
        == "bearer-secret"
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("method", "path"), [("get", ACCOUNTS), ("post", f"{ACCOUNTS}openrouter/")]
)
def test_account_api_requires_provider_permission(accounts_setup, method, path):
    org, _admin, member, outsider = accounts_setup
    denied = api_client(member, org, [APIKeyPermission.HARNESS_READ.value])
    kwargs = (
        {"data": "{}", "content_type": "application/json"} if method == "post" else {}
    )
    assert getattr(denied, method)(path, **kwargs).status_code == 403
    assert (
        getattr(api_client(outsider, org, PROVIDERS), method)(
            path, **kwargs
        ).status_code
        == 404
    )


@pytest.mark.django_db(transaction=True)
def test_account_mutations_invalidate_only_their_organization_catalog(
    accounts_setup, monkeypatch
):
    """Successful writes invalidate catalogs; rejected writes leave them intact."""
    org, _admin, member, _outsider = accounts_setup
    client = api_client(member, org, PROVIDERS)
    cache = model_catalog_service.ModelsCatalogCache()
    monkeypatch.setattr(model_catalog_service, "_catalog_cache", cache)
    key = f"{org.id}:accounts:cached"
    other_key = f"{uuid.uuid4()}:accounts:cached"
    cache.set(other_key, [])
    cache.set(key, [])

    created = _post(client, "openrouter", {"api_key": "private-key"})
    assert created.status_code == 201
    assert cache.get(key) is None
    assert cache.get(other_key) == []
    account_id = created.json()["id"]

    cache.set(key, [])
    wrong_provider = _put(client, "chatgpt", account_id, {"label": "Rejected"})
    assert wrong_provider.status_code == 404
    assert cache.get(key) == []
    wrong_delete = client.delete(f"{ACCOUNTS}chatgpt/{account_id}/")
    assert wrong_delete.status_code == 404
    assert cache.get(key) == []
    assert client.get(ACCOUNTS).json()[0]["id"] == account_id

    updated = _put(client, "openrouter", account_id, {"label": "Renamed"})
    assert updated.status_code == 200
    assert updated.json()["label"] == "Renamed"
    assert cache.get(key) is None
    assert cache.get(other_key) == []

    cache.set(key, [])
    assert client.delete(f"{ACCOUNTS}openrouter/{account_id}/").status_code == 204
    assert cache.get(key) is None
    assert cache.get(other_key) == []


@pytest.mark.django_db
def test_chatgpt_account_creation_requires_oauth(accounts_setup):
    """Direct creation cannot bypass the OAuth connection workflow."""
    org, _admin, member, _outsider = accounts_setup
    client = api_client(member, org, PROVIDERS)
    result = _post(client, "chatgpt", {"label": "ChatGPT"})
    assert result.status_code == 400
    assert result.json() == {
        "detail": "ChatGPT accounts must be connected using OAuth",
        "code": "validation_error",
    }
    assert client.get(ACCOUNTS).json() == []


@pytest.mark.django_db(transaction=True)
def test_chatgpt_oauth_start_status_and_cancel(accounts_setup, monkeypatch):
    """OAuth flow IDs survive polling/cancel, and returned account metadata is safe."""
    org, member = accounts_setup[0], accounts_setup[2]
    client = api_client(user=member, org=org, permissions=PROVIDERS)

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
    start = client.post(f"{OAUTH}start/", data={}, content_type="application/json")
    assert start.status_code == 200, start.content[:500]
    body = start.json()
    assert body["user_code"] == "ABCD-1234"
    assert body["expires_in"] == 600
    flow_id = body["flow_id"]
    assert client.get(f"{OAUTH}status/").status_code == 422
    assert client.get(f"{OAUTH}status/?flow_id=invalid").status_code == 422
    for payload in ({}, {"flow_id": None}, {"flow_id": "invalid"}):
        response = client.post(
            f"{OAUTH}cancel/", data=payload, content_type="application/json"
        )
        assert response.status_code == 422

    read_client = api_client(user=member, org=org, permissions=READ)
    assert read_client.get(f"{OAUTH}status/?flow_id={flow_id}").status_code == 403
    denied_cancel = read_client.post(
        f"{OAUTH}cancel/", data={"flow_id": flow_id}, content_type="application/json"
    )
    assert denied_cancel.status_code == 403

    pending = client.get(f"{OAUTH}status/?flow_id={flow_id}")
    assert pending.status_code == 200
    assert pending.json()["status"] == "pending"

    complete = client.get(f"{OAUTH}status/?flow_id={flow_id}")
    assert complete.status_code == 200
    assert complete.json() == {"status": "connected", "account_id": "acc-42"}

    rows = ProviderAccountService().list_accounts(org.id, member.id, "chatgpt")
    assert len(rows) == 1
    assert rows[0]["account_id"] == "acc-42"
    assert "access-token" not in repr(rows)

    cancel_flow_id = client.post(
        f"{OAUTH}start/", data={}, content_type="application/json"
    ).json()["flow_id"]
    cancelled = client.post(
        f"{OAUTH}cancel/",
        data=json.dumps({"flow_id": cancel_flow_id}),
        content_type="application/json",
    )
    assert cancelled.status_code == 204
    status = client.get(f"{OAUTH}status/?flow_id={cancel_flow_id}")
    assert status.json()["status"] == "cancelled"


#: Endpoints with the status that refuses a caller outside the organization:
#: account routes answer 404 (organization not found), OAuth flows 403
#: (active membership required).
_OTHER_ENDPOINTS = [
    ("put", f"{ACCOUNTS}openrouter/{uuid.UUID(int=1)}/", {"label": "x"}, 404),
    ("delete", f"{ACCOUNTS}openrouter/{uuid.UUID(int=1)}/", None, 404),
    ("put", "/api/v1/provider-config/selection/openrouter/", {"account_id": None}, 404),
    ("post", f"{OAUTH}start/", {}, 403),
    ("get", f"{OAUTH}status/?flow_id={uuid.UUID(int=1)}", None, 403),
    ("post", f"{OAUTH}cancel/", {"flow_id": str(uuid.UUID(int=1))}, 403),
]


def _call(client, method, path, body):
    if body is None:
        return getattr(client, method)(path)
    return getattr(client, method)(
        path, data=json.dumps(body), content_type="application/json"
    )


def _device_flow(monkeypatch, *polls):
    """Answer device flow starts with one code and polls with *polls* in order."""
    monkeypatch.setattr(
        "apps.harness.providers.chatgpt_oauth.start_device_flow",
        AsyncMock(
            return_value=DeviceFlowStart(
                "auth-2", "WXYZ-9876", "https://auth.openai.com/codex/device", 5
            )
        ),
    )
    poll = AsyncMock(side_effect=list(polls))
    monkeypatch.setattr(
        "apps.harness.providers.chatgpt_oauth.poll_device_flow_once", poll
    )
    return poll


def _start(client, **payload):
    return client.post(
        f"{OAUTH}start/", data=json.dumps(payload), content_type="application/json"
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("method", "path", "body", "outsider_status"), _OTHER_ENDPOINTS
)
def test_every_other_endpoint_needs_the_permission_and_a_membership(
    accounts_setup, method, path, body, outsider_status
):
    org, _admin, member, outsider = accounts_setup
    denied = _call(api_client(member, org, READ), method, path, body)
    assert denied.status_code == 403
    assert denied.json() == {
        "detail": "API key lacks permission: harness:providers",
        "code": "permission_denied",
    }
    stranger = _call(api_client(outsider, org, PROVIDERS), method, path, body)
    assert stranger.status_code == outsider_status
    expected_code = {404: "not_found", 403: "authentication_error"}[outsider_status]
    assert stranger.json()["code"] == expected_code


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (TypeError("models must be a list"), 400, "validation_error"),
        (KeyError("api_key"), 400, "validation_error"),
        (ValueError("label must not be empty"), 400, "validation_error"),
        (
            AuthenticationError("Admins only"),
            403,
            "authentication_error",
        ),
        (NotFoundError("ProviderAccount"), 404, "not_found"),
    ],
)
def test_account_changes_answer_refusals_by_their_type(
    accounts_setup, monkeypatch, error, status, code
):
    org, _admin, member, _outsider = accounts_setup

    class _Refusing:
        def create_account(self, **_fields):
            raise error

        def update_account(self, **_fields):
            raise error

    monkeypatch.setattr(
        provider_accounts_api, "ProviderAccountManagementService", _Refusing
    )
    client = api_client(member, org, PROVIDERS)
    for answer in (
        _post(client, "openrouter", {"label": "x"}),
        _put(client, "openrouter", uuid.uuid4(), {"label": "x"}),
    ):
        assert answer.status_code == status
        assert answer.json()["code"] == code


@pytest.mark.django_db(transaction=True)
def test_deleting_and_selecting_need_a_visible_account_of_the_provider(accounts_setup):
    org, admin, member, _outsider = accounts_setup
    member_client = api_client(member, org, PROVIDERS)
    personal = _post(member_client, "openrouter", {"label": "Mine", "api_key": "k-1"})
    account_id = personal.json()["id"]
    admin_client = api_client(admin, org, PROVIDERS)
    selection = "/api/v1/provider-config/selection/"

    assert admin_client.delete(f"{ACCOUNTS}openrouter/{account_id}/").status_code == 404
    refused = _call(
        admin_client, "put", f"{selection}openrouter/", {"account_id": account_id}
    )
    assert refused.status_code == 404
    wrong_provider = _call(
        member_client, "put", f"{selection}chatgpt/", {"account_id": account_id}
    )
    assert wrong_provider.status_code == 404
    unknown = _call(member_client, "put", f"{selection}nope/", {"account_id": None})
    assert unknown.status_code == 400
    assert unknown.json()["code"] == "validation_error"
    missing = member_client.delete(f"{ACCOUNTS}openrouter/{uuid.uuid4()}/")
    assert missing.status_code == 404
    assert [row["id"] for row in member_client.get(ACCOUNTS).json()] == [account_id]


@pytest.mark.django_db(transaction=True)
def test_oauth_start_refusals(accounts_setup, monkeypatch):
    org, admin, member, _outsider = accounts_setup
    _device_flow(monkeypatch)
    client = api_client(member, org, PROVIDERS)
    shared = _start(client, shared=True)
    assert (shared.status_code, shared.json()["code"]) == (403, "authentication_error")
    assert _start(api_client(admin, org, PROVIDERS), shared=True).status_code == 200
    for label, detail in (
        ("   ", "label must not be empty"),
        ("x" * 256, "label must be at most 255 characters"),
    ):
        refused = _start(client, label=label)
        assert refused.status_code == 400
        assert refused.json() == {"detail": detail, "code": "validation_error"}
    other = _post(client, "openrouter", {"label": "Router", "api_key": "k-1"})
    wrong_target = _start(client, account_id=other.json()["id"])
    assert wrong_target.status_code == 404


@pytest.mark.django_db(transaction=True)
def test_oauth_provider_failures_answer_502_without_their_details(
    accounts_setup, monkeypatch
):
    org, member = accounts_setup[0], accounts_setup[2]
    client = api_client(member, org, PROVIDERS)
    monkeypatch.setattr(
        "apps.harness.providers.chatgpt_oauth.start_device_flow",
        AsyncMock(side_effect=ProviderError("upstream echoed sk-start-secret")),
    )
    failed_start = _start(client)
    assert failed_start.status_code == 502
    assert failed_start.json() == {
        "detail": "ChatGPT OAuth provider request failed",
        "code": "provider_error",
    }

    _device_flow(
        monkeypatch,
        OAuthError("device token answer leaked sk-poll-secret"),
        DeviceFlowPollResult(status="pending"),
    )
    flow_id = _start(client).json()["flow_id"]
    failed_poll = client.get(f"{OAUTH}status/?flow_id={flow_id}")
    assert failed_poll.status_code == 502
    assert "sk-poll-secret" not in failed_poll.content.decode()
    # The failed poll released the flow: the next poll asks the provider again.
    assert client.get(f"{OAUTH}status/?flow_id={flow_id}").json()["status"] == "pending"


@pytest.mark.django_db(transaction=True)
def test_oauth_status_answers_missing_expired_and_denied_flows(
    accounts_setup, monkeypatch
):
    org, admin, member, _outsider = accounts_setup
    client = api_client(member, org, PROVIDERS)
    poll = _device_flow(
        monkeypatch,
        DeviceFlowPollResult(status="expired"),
        DeviceFlowPollResult(status="denied"),
    )
    no_flow = {
        "status": "no_flow",
        "detail": "No pending ChatGPT OAuth flow",
        "code": "no_flow",
    }
    unknown = client.get(f"{OAUTH}status/?flow_id={uuid.uuid4()}")
    assert (unknown.status_code, unknown.json()) == (404, no_flow)

    expiring = _start(client).json()["flow_id"]
    # Flow ids are private to their creator, even for an admin.
    foreign = api_client(admin, org, PROVIDERS).get(
        f"{OAUTH}status/?flow_id={expiring}"
    )
    assert (foreign.status_code, foreign.json()) == (404, no_flow)
    for _ in range(2):
        expired = client.get(f"{OAUTH}status/?flow_id={expiring}")
        assert (expired.status_code, expired.json()) == (410, {"status": "expired"})
    assert poll.await_count == 1

    denying = _start(client).json()["flow_id"]
    denied = client.get(f"{OAUTH}status/?flow_id={denying}")
    assert (denied.status_code, denied.json()) == (
        200,
        {"status": "denied", "account_id": ""},
    )
    assert ProviderOAuthFlow.objects.get(id=denying).status == "denied"


@pytest.mark.django_db(transaction=True)
def test_oauth_cancel_answers_404_without_a_pending_flow_of_the_caller(
    accounts_setup, monkeypatch
):
    org, admin, member, _outsider = accounts_setup
    _device_flow(monkeypatch)
    client = api_client(member, org, PROVIDERS)
    flow_id = _start(client).json()["flow_id"]
    no_flow = {"detail": "No pending OAuth flow", "code": "no_flow"}
    for caller, target in ((admin, flow_id), (member, str(uuid.uuid4()))):
        answer = _call(
            api_client(caller, org, PROVIDERS),
            "post",
            f"{OAUTH}cancel/",
            {"flow_id": target},
        )
        assert (answer.status_code, answer.json()) == (404, no_flow)
    assert (
        _call(client, "post", f"{OAUTH}cancel/", {"flow_id": flow_id}).status_code
        == 204
    )
    again = _call(client, "post", f"{OAUTH}cancel/", {"flow_id": flow_id})
    assert (again.status_code, again.json()) == (404, no_flow)
