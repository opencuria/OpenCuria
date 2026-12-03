"""Callers, request helpers and plugin bodies shared by the plugin API tests."""

from __future__ import annotations

import json
import uuid
from typing import Any, TypedDict

from django.test import Client

from apps.accounts.models import APIKey, APIKeyPermission, User
from apps.accounts.tests.factories import create_user
from apps.credentials.domain import ServiceDefinition
from apps.credentials.enums import CredentialType
from apps.credentials.services.credentials import CredentialSvc
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from apps.runners.tests.factories import create_workspace
from common.utils import generate_api_token, hash_token


class ApiContext(TypedDict):
    """An API key caller: its user, organization and request headers."""

    user: User
    org: Organization
    headers: dict[str, str]


def api_context(
    *, role: str = MembershipRole.ADMIN, permissions: list[str] | None = None
) -> ApiContext:
    user = create_user(
        email=f"plugin-{uuid.uuid4().hex[:8]}@example.com", password="secret"
    )
    org = Organization.objects.create(
        name=f"Org {uuid.uuid4().hex[:6]}",
        slug=f"org-{uuid.uuid4().hex[:10]}",
    )
    Membership.objects.create(user=user, organization=org, role=role)
    perms = (
        permissions
        if permissions is not None
        else [
            APIKeyPermission.PLUGINS_READ.value,
            APIKeyPermission.PLUGINS_WRITE.value,
            APIKeyPermission.CREDENTIALS_READ.value,
            APIKeyPermission.CREDENTIALS_WRITE.value,
            APIKeyPermission.ORG_CREDENTIAL_SERVICES_READ.value,
            APIKeyPermission.ORG_CREDENTIAL_SERVICES_WRITE.value,
            APIKeyPermission.WORKSPACES_UPDATE.value,
        ]
    )
    token = generate_api_token()
    APIKey.objects.create(
        user=user,
        name="plugin-test-key",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=perms,
    )
    return {
        "user": user,
        "org": org,
        "headers": {
            "X-API-Key": token,
            "X-Organization-Id": str(org.id),
        },
    }


def prepare_plugin_dependencies(
    body: dict[str, Any], headers: dict[str, str]
) -> dict[str, Any]:
    """Adapt concise test fixtures to the top-level service_id API contract."""
    if "credential_requirements" not in body:
        return body
    from apps.credentials.services.service_definitions import (
        CredentialServiceSvc,
        OrgCredentialServiceActivationSvc,
    )

    org_id = uuid.UUID(headers["X-Organization-Id"])
    servers = {
        server.get("oauth_requirement_key"): server
        for server in body.get("mcp_servers", [])
    }
    requirements = []
    for raw in body["credential_requirements"]:
        item = dict(raw)
        nested = item.get("credential_service") or {}
        service_id = item.get("service_id") or nested.get("service_id")
        if service_id is None:
            credential_type = nested.get("credential_type", "env")
            endpoint = (
                servers[item["key"]]["url"] if credential_type == "mcp_oauth" else ""
            )
            service = CredentialServiceSvc().create_service(
                ServiceDefinition(
                    name=nested.get("name") or item["key"],
                    slug=nested.get("slug") or nested.get("name") or item["key"],
                    description=nested.get("description", ""),
                    credential_type=CredentialType(credential_type),
                    env_var_name=nested.get("env_var_name", ""),
                    target_path=nested.get("target_path", ""),
                    label=nested.get("label", ""),
                    oauth_server_url=endpoint,
                ),
                organization_id=org_id,
            )
            OrgCredentialServiceActivationSvc().set_activation(
                org_id=org_id, service=service, active=True
            )
            service_id = service.id
        requirements.append(
            {
                "key": item["key"],
                "description": item.get("description", ""),
                "required": item.get("required", True),
                "service_id": str(service_id),
            }
        )
    return {**body, "credential_requirements": requirements}


def post_json(client: Client, path: str, headers: dict[str, str], body: dict[str, Any]):
    if path == "/api/v1/plugins/":
        body = prepare_plugin_dependencies(body, headers)
    return client.post(
        path,
        data=json.dumps(body),
        content_type="application/json",
        headers=headers,
    )


def patch_json(
    client: Client, path: str, headers: dict[str, str], body: dict[str, Any]
):
    if "credential_requirements" in body:
        body = prepare_plugin_dependencies(body, headers)
    return client.patch(
        path,
        data=json.dumps(body),
        content_type="application/json",
        headers=headers,
    )


def put_json(client: Client, path: str, headers: dict[str, str], body: dict[str, Any]):
    return client.patch(
        path,
        data=json.dumps(body),
        content_type="application/json",
        headers=headers,
    )


def workspace_for(ctx: ApiContext) -> Workspace:
    runner = Runner.objects.create(
        name="r",
        api_token_hash=hash_token(uuid.uuid4().hex),
        organization=ctx["org"],
    )
    return create_workspace(runner=runner, name="w", created_by=ctx["user"])


def minimal_plugin_body(
    name: str = "My Plugin", *, scope: str = "organization"
) -> dict[str, Any]:
    return {
        "name": name,
        "scope": scope,
        "skills": [
            {"name": "Guide", "body": "# guide", "position": 0},
        ],
        "mcp_servers": [
            {
                "name": "Tools",
                "transport": "stdio",
                "command": "npx",
                "args": ["-y", "thing"],
            },
        ],
    }


def plugin_with_secret(
    client: Client, ctx: ApiContext, name: str, *, active=True
) -> dict[str, Any]:
    """Create an organization plugin requiring one new env service."""
    body = minimal_plugin_body(name)
    body["credential_requirements"] = [
        {
            "key": "token",
            "credential_service": {
                "name": f"{name} Service",
                "credential_type": "env",
                "env_var_name": "TOKEN",
            },
        }
    ]
    created = post_json(client, "/api/v1/plugins/", ctx["headers"], body).json()
    if active:
        path = f"/api/v1/plugins/{created['id']}/activation/"
        post_json(client, path, ctx["headers"], {"active": True})
    created["service_id"] = created["credential_requirements"][0]["service_id"]
    return created


def org_credential(ctx: ApiContext, service_id: str):
    return CredentialSvc().create_org_credential(
        organization_id=ctx["org"].id,
        service_id=uuid.UUID(service_id),
        name="token",
        value="secret",
        user=ctx["user"],
    )
