"""Website logins over REST: write-only secrets, origins and the usage log."""

from __future__ import annotations

import json
import uuid

import pytest
from django.test import Client

from apps.accounts.models import APIKey, APIKeyPermission
from apps.credentials.api import credentials as credentials_api
from apps.credentials.domain import CredentialUse
from apps.credentials.models import Credential
from apps.credentials.services.catalog import WEBSITE_LOGIN_SERVICE_ID
from apps.credentials.services.service_definitions import (
    OrgCredentialServiceActivationSvc,
)
from apps.credentials.services.website_logins import WebsiteLoginSvc
from apps.organizations.models import MembershipRole
from common.utils import generate_api_token, hash_token
from tests.apps.runners.factories import create_member, create_org, create_user
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(credentials_api)
PERMISSIONS = [
    APIKeyPermission.CREDENTIALS_READ.value,
    APIKeyPermission.CREDENTIALS_WRITE.value,
]


def _client(user, organization) -> Client:
    token = generate_api_token()
    APIKey.objects.create(
        user=user,
        name="k",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=PERMISSIONS,
    )
    return Client(
        headers={"X-API-Key": token, "X-Organization-Id": str(organization.id)}
    )


@pytest.fixture
def team():
    organization = create_org()
    OrgCredentialServiceActivationSvc().activate_global_services(organization.id)
    admin = create_member(organization, create_user("admin"), role=MembershipRole.ADMIN)
    member = create_member(organization, create_user("member"))
    return organization, admin, member


def _post(client: Client, body: dict[str, object]):
    return client.post(
        "/api/v1/credentials/", data=json.dumps(body), content_type="application/json"
    )


def test_creates_a_website_login_and_never_returns_its_secrets(team) -> None:
    organization, admin, _member = team
    client = _client(admin, organization)

    response = _post(
        client,
        {
            "service_id": str(WEBSITE_LOGIN_SERVICE_ID),
            "name": "GitHub",
            "organization_credential": True,
            "website_login": {
                "username": "bot@example.com",
                "password": "hunter2-secret",
                "totp_seed": "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ",
                "allowed_origins": ["https://GitHub.com/"],
            },
        },
    )

    assert response.status_code == 201, response.content
    body = response.json()
    assert body["credential_type"] == "website_login"
    assert (body["username"], body["allowed_origins"]) == (
        "bot@example.com",
        ["https://github.com"],
    )
    listed = client.get("/api/v1/credentials/").content.decode()
    for secret in ("hunter2-secret", "GEZDGNBV"):
        assert secret not in response.content.decode()
        assert secret not in listed


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"value": "plain"}, "needs website_login"),
        (
            {"website_login": {"password": "p", "allowed_origins": ["http://a.b"]}},
            "must start with https",
        ),
        (
            {
                "value": "plain",
                "website_login": {"password": "p", "allowed_origins": ["https://a.b"]},
            },
            "either value or website_login",
        ),
    ],
)
def test_rejects_invalid_website_logins(team, body, detail) -> None:
    organization, admin, _member = team

    response = _post(
        _client(admin, organization),
        {"service_id": str(WEBSITE_LOGIN_SERVICE_ID), **body},
    )

    assert response.status_code == 400
    assert detail in response.json()["detail"]


def test_edits_keep_secrets_unless_replaced(team) -> None:
    organization, admin, _member = team
    client = _client(admin, organization)
    created = _post(
        client,
        {
            "service_id": str(WEBSITE_LOGIN_SERVICE_ID),
            "website_login": {
                "username": "a",
                "password": "pw-1",
                "allowed_origins": ["https://a.test"],
            },
        },
    ).json()

    response = client.patch(
        f"/api/v1/credentials/{created['id']}/",
        data=json.dumps(
            {"website_login": {"allowed_origins": ["https://b.test", "https://c.test"]}}
        ),
        content_type="application/json",
    )

    assert response.status_code == 200, response.content
    assert response.json()["allowed_origins"] == ["https://b.test", "https://c.test"]
    login = Credential.objects.get(id=created["id"])
    unlocked = WebsiteLoginSvc.unlock(login, at=0)
    assert (unlocked.username, unlocked.password) == ("a", "pw-1")


def test_the_usage_log_is_complete_for_admins_and_own_for_members(team) -> None:
    organization, admin, member = team
    created = _post(
        _client(admin, organization),
        {
            "service_id": str(WEBSITE_LOGIN_SERVICE_ID),
            "organization_credential": True,
            "website_login": {"password": "pw", "allowed_origins": ["https://a.test"]},
        },
    ).json()
    for user in (admin, member):
        WebsiteLoginSvc().record(
            CredentialUse(
                credential_id=uuid.UUID(created["id"]),
                user_id=user.id,
                workspace_id=uuid.uuid4(),
                workspace_name=f"ws-{user.id}",
                chat_id=None,
                origin="https://a.test",
                result="submitted",
            )
        )
    url = f"/api/v1/credentials/{created['id']}/usage/"

    as_admin = _client(admin, organization).get(url).json()
    as_member = _client(member, organization).get(url).json()
    elsewhere = create_org()
    stranger = _client(create_member(elsewhere, create_user("stranger")), elsewhere)
    foreign = stranger.get(url)

    assert {use["workspace_name"] for use in as_admin} == {
        f"ws-{admin.id}",
        f"ws-{member.id}",
    }
    assert [use["workspace_name"] for use in as_member] == [f"ws-{member.id}"]
    assert as_member[0]["result"] == "submitted"
    assert as_member[0]["user_label"] == member.email
    assert foreign.status_code == 404
