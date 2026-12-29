"""Plugin payloads built from loaded definitions, and the member view of them."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from apps.credentials.models import Credential, CredentialService
from apps.plugins.models import (
    Plugin,
    PluginCredentialRequirement,
    PluginMcpServer,
    PluginSkill,
)
from apps.plugins.services.serialization import (
    LoadedComponents,
    credential_view,
    member_view,
    serialize_plugin,
)

ORG = uuid.uuid4()


def plugin(**fields: Any) -> Plugin:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "name": "Acme",
        "slug": "acme",
        "organization_id": ORG,
        "origin": "organization",
        "enabled": True,
        "published": True,
        **fields,
    }
    return Plugin(**values)


def server(**fields: Any) -> PluginMcpServer:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "name": "Tools",
        "slug": "tools",
        "transport": "streamable_http",
        "command": "",
        "args": None,
        "cwd": "/workspace",
        "env": {"MODE": "fast"},
        "resources": None,
        "tool_policy": {"internal_tools": ["stop"]},
        "runtime_artifact": {},
        "url": "https://mcp.example/mcp",
        "headers": {"X-Key": "{{credential.key}}"},
        "auth_type": "oauth",
        "oauth_requirement_key": "connect",
        **fields,
    }
    return PluginMcpServer(**values)


def requirement(credential: Credential | None = None) -> PluginCredentialRequirement:
    service = CredentialService(
        id=uuid.uuid4(), name="Acme key", slug="acme-key", credential_type="env"
    )
    return PluginCredentialRequirement(
        id=uuid.uuid4(),
        key="acme_key",
        description="Deploy key",
        required=False,
        credential_service=service,
        credential=credential,
    )


def credential(**fields: Any) -> Credential:
    return Credential(id=uuid.uuid4(), name="ci", **fields)


@pytest.mark.parametrize(
    ("fields", "org_enabled", "scope", "available"),
    [
        ({}, True, "organization", True),
        ({}, False, "organization", False),
        ({"enabled": False}, True, "organization", False),
        ({"published": False}, True, "organization", False),
        (
            {"organization_id": None, "owner_id": 7, "origin": "personal"},
            False,
            "personal",
            True,
        ),
        (
            {"organization_id": None, "enabled": False, "origin": "catalog"},
            True,
            "builtin",
            False,
        ),
        ({"organization_id": None, "origin": "catalog"}, True, "builtin", True),
    ],
)
def test_availability_depends_on_scope_activation_and_state(
    fields, org_enabled, scope, available
):
    payload = serialize_plugin(
        plugin(**fields), LoadedComponents(), org_enabled=org_enabled
    )
    assert (payload["scope"], payload["available"]) == (scope, available)
    assert payload["is_global"] is (scope == "builtin")
    assert payload["org_enabled"] is org_enabled
    assert payload["editable"] is False


def test_components_are_serialized_in_their_loaded_order():
    skills = [
        PluginSkill(
            id=uuid.uuid4(),
            name=name,
            slug=name,
            description="",
            body="b",
            position=index,
        )
        for index, name in enumerate(("second", "first"))
    ]
    payload = serialize_plugin(
        plugin(),
        LoadedComponents(skills=skills, mcps=[server()], reqs=[requirement()]),
        org_enabled=True,
        editable=True,
        org_id=ORG,
    )
    assert [skill["slug"] for skill in payload["skills"]] == ["second", "first"]
    (mcp,) = payload["mcp_servers"]
    assert (mcp["args"], mcp["resources"], mcp["runtime_artifact"]) == ([], {}, None)
    assert mcp["headers"] == {"X-Key": "{{credential.key}}"}
    (req,) = payload["credential_requirements"]
    assert (
        req["key"],
        req["required"],
        req["service_name"],
        req["credential_type"],
    ) == (
        "acme_key",
        False,
        "Acme key",
        "env",
    )
    assert req["credential_id"] is None
    assert payload["editable"] is True


def test_runtime_artifacts_are_copied_when_declared():
    artifact = {"id": "computer-use", "version": "1"}
    payload = serialize_plugin(
        plugin(),
        LoadedComponents(mcps=[server(transport="stdio", runtime_artifact=artifact)]),
        org_enabled=True,
    )
    assert payload["mcp_servers"][0]["runtime_artifact"] == artifact


def test_credential_views_show_usable_credentials_with_their_scope():
    shared = credential(organization_id=ORG)
    assert credential_view(requirement(shared), ORG) == {
        "credential_id": shared.id,
        "credential_name": "ci",
        "credential_scope": "organization",
    }
    personal = credential(user_id=3)
    assert credential_view(requirement(personal), ORG)["credential_scope"] == "personal"
    blank = {"credential_id": None, "credential_name": "", "credential_scope": ""}
    assert credential_view(requirement(None), ORG) == blank
    assert (
        credential_view(requirement(credential(organization_id=uuid.uuid4())), ORG)
        == blank
    )
    assert credential_view(requirement(shared), None) == blank


def test_members_see_what_a_server_is_but_not_its_configuration():
    payload = serialize_plugin(
        plugin(), LoadedComponents(mcps=[server()]), org_enabled=True
    )
    original = payload["mcp_servers"][0]
    (blank,) = member_view(payload)["mcp_servers"]
    assert {
        key: blank[key] for key in ("id", "name", "slug", "transport", "auth_type")
    } == {
        key: original[key] for key in ("id", "name", "slug", "transport", "auth_type")
    }
    assert (blank["command"], blank["args"], blank["cwd"], blank["url"]) == (
        "",
        [],
        "",
        "",
    )
    assert (blank["env"], blank["headers"], blank["tool_policy"]) == ({}, {}, {})
    assert (blank["oauth_requirement_key"], blank["runtime_artifact"]) == ("", None)
    assert payload["mcp_servers"][0]["env"] == {"MODE": "fast"}
