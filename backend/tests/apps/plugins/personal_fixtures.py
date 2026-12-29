"""Callers, workspaces and plugin bodies shared by the personal plugin tests."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

from django.test import Client

from apps.accounts.models import APIKey, APIKeyPermission
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.plugins.schemas import PluginPayload
from apps.plugins.services.plugins import (
    PluginComponents,
    PluginDraft,
    PluginEditor,
    PluginService,
)
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from common.utils import generate_api_token, hash_token
from tests.apps.accounts.factories import create_user
from tests.apps.plugins.factories import without_core_plugins
from tests.apps.runners.factories import create_workspace

PLUGINS = "/api/v1/plugins/"


DEFAULT_PERMISSIONS = [
    APIKeyPermission.PLUGINS_READ.value,
    APIKeyPermission.PLUGINS_WRITE.value,
    APIKeyPermission.SKILLS_READ.value,
    APIKeyPermission.WORKSPACES_UPDATE.value,
    APIKeyPermission.CREDENTIALS_READ.value,
]


@dataclass
class Caller:
    """A user with an API key for one organization."""

    user: Any
    org: Organization
    headers: dict[str, str]

    def get(self, client: Client, path: str):
        return client.get(path, headers=self.headers)

    def post(self, client: Client, path: str, body: dict[str, Any]):
        return client.post(
            path,
            data=json.dumps(body),
            content_type="application/json",
            headers=self.headers,
        )

    def patch(self, client: Client, path: str, body: dict[str, Any]):
        return client.patch(
            path,
            data=json.dumps(body),
            content_type="application/json",
            headers=self.headers,
        )

    def delete(self, client: Client, path: str):
        return client.delete(path, headers=self.headers)


def make_org(name: str = "Org") -> Organization:
    """Create an organization without core plugins (tests name their plugins)."""
    org = Organization.objects.create(
        name=f"{name} {uuid.uuid4().hex[:6]}", slug=f"org-{uuid.uuid4().hex[:10]}"
    )
    without_core_plugins(org)
    return org


def make_caller(
    org: Organization,
    *,
    role: str = MembershipRole.MEMBER,
    user: Any = None,
    permissions: list[str] | None = None,
) -> Caller:
    if user is None:
        user = create_user(
            email=f"user-{uuid.uuid4().hex[:8]}@example.com", password="secret"
        )
    Membership.objects.create(user=user, organization=org, role=role)
    token = generate_api_token()
    APIKey.objects.create(
        user=user,
        name="personal-plugin-test",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=DEFAULT_PERMISSIONS if permissions is None else permissions,
    )
    return Caller(
        user=user,
        org=org,
        headers={"X-API-Key": token, "X-Organization-Id": str(org.id)},
    )


def make_workspace(caller: Caller) -> Workspace:
    runner = Runner.objects.create(
        name=f"runner-{uuid.uuid4().hex[:6]}",
        api_token_hash=hash_token(uuid.uuid4().hex),
        organization=caller.org,
    )
    return create_workspace(
        runner=runner, name=f"ws-{uuid.uuid4().hex[:6]}", created_by=caller.user
    )


def plugin_body(name: str = "Acme", **extra: Any) -> dict[str, Any]:
    return {
        "name": name,
        "skills": [{"name": "Guide", "body": "# Guide\n\nUse the v2 API."}],
        "mcp_servers": [{"name": "Tools", "command": "npx -y @acme/mcp"}],
        **extra,
    }


def create_plugin(service_user: Any, org: Organization, **values: Any) -> PluginPayload:
    """Create a plugin from flat keyword values like the REST payload."""
    admin = values.pop("admin", False)
    components = {
        key: values.pop(key)
        for key in ("skills", "mcp_servers", "credential_requirements", "settings")
        if key in values
    }
    values.setdefault("name", "Personal")
    return PluginService().create_plugin(
        PluginEditor(org.id, service_user, admin=admin),
        PluginDraft(**values),
        PluginComponents(**components),
    )
