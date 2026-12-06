"""Plugin MCP servers: the single credential link of a plugin (credential
service plus optional credential, values stored as credentials and never
returned) and stdio command lines.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.test import Client

from apps.accounts.models import APIKeyPermission
from apps.credentials.models import (
    Credential,
    CredentialService,
)
from apps.credentials.services.credentials import CredentialSvc
from apps.credentials.services.service_definitions import CredentialServiceSvc
from apps.organizations.models import MembershipRole
from apps.plugins.models import WorkspacePluginActivation
from apps.plugins.services import runtime as plugin_runtime
from apps.plugins.services.validation import normalize_mcp_payload
from apps.runners.services.workspace_configuration import (
    WorkspaceChanges,
    WorkspaceConfigurationService,
)
from common.utils import decrypt_value
from tests.apps.plugins.personal_fixtures import (
    DEFAULT_PERMISSIONS,
    PLUGINS,
    make_caller,
    make_org,
    make_workspace,
    plugin_body,
)

# ---------------------------------------------------------------------------
# MCP server secrets, command lines and timeouts
# ---------------------------------------------------------------------------


def _create_plugin_with_secret(
    client: Client, owner
) -> tuple[dict[str, Any], Credential]:
    """Create a plugin whose secret becomes its own personal credential."""
    created = owner.post(
        client,
        PLUGINS,
        plugin_body(
            mcp_servers=[
                {
                    "name": "Tools",
                    "command": "npx -y @acme/mcp",
                    "env": {"MODE": "fast", "ACME_KEY": "{{credential.acme_key}}"},
                }
            ],
            credential_requirements=[
                {
                    "key": "acme_key",
                    "new_service": {"name": "Acme key", "env_var_name": "ACME_KEY"},
                    "value": "sk-live-123",
                }
            ],
        ),
    )
    assert created.status_code == 201, created.content[:500]
    plugin = created.json()
    requirement = plugin["credential_requirements"][0]
    assert requirement["credential_id"]
    assert requirement["credential_scope"] == "personal"
    assert "sk-live-123" not in created.content.decode()
    assert "sk-live-123" not in owner.get(client, PLUGINS).content.decode()

    # One link: a personal service of the owner, a credential of that service.
    service = CredentialService.objects.get(id=requirement["service_id"])
    assert (service.owner_id, service.organization_id) == (owner.user.id, None)
    credential = Credential.objects.get(id=requirement["credential_id"])
    assert credential.service_id == service.id
    assert "sk-live-123" not in credential.encrypted_value
    assert decrypt_value(credential.encrypted_value) == "sk-live-123"

    return plugin, credential


@pytest.mark.django_db
def test_plugin_credentials_link_a_service_and_optionally_a_credential(client: Client):
    owner = make_caller(
        make_org(),
        permissions=[*DEFAULT_PERMISSIONS, APIKeyPermission.CREDENTIALS_WRITE.value],
    )
    plugin, credential = _create_plugin_with_secret(client, owner)
    requirement = plugin["credential_requirements"][0]

    # The plugin brings its credential: nothing is attached to the workspace.
    workspace = make_workspace(owner)
    WorkspacePluginActivation.objects.create(
        workspace=workspace, plugin_id=plugin["id"]
    )
    plugin_id = uuid.UUID(plugin["id"])

    def plaintexts() -> dict[str, str]:
        prepared = plugin_runtime.prepare_workspace_runtime(
            workspace=workspace, org_id=owner.org.id
        )
        assert "sk-live" not in repr(prepared)
        return prepared.plaintexts_for(plugin_id)

    assert plaintexts() == {"acme_key": "sk-live-123"}

    path = f"{PLUGINS}{plugin['id']}/"
    link = {
        "key": "acme_key",
        "service_id": requirement["service_id"],
        "credential_id": requirement["credential_id"],
    }
    kept = owner.patch(client, path, {"credential_requirements": [link]})
    assert kept.status_code == 200, kept.content[:500]
    assert kept.json()["credential_requirements"][0]["credential_id"] == str(
        credential.id
    )
    assert plaintexts() == {"acme_key": "sk-live-123"}

    # A new value becomes a new linked credential; the old one never changes.
    replaced = owner.patch(
        client, path, {"credential_requirements": [{**link, "value": "sk-new"}]}
    )
    assert replaced.status_code == 200, replaced.content[:500]
    new_id = replaced.json()["credential_requirements"][0]["credential_id"]
    assert new_id != str(credential.id)
    assert plaintexts() == {"acme_key": "sk-new"}
    credential.refresh_from_db()
    assert decrypt_value(credential.encrypted_value) == "sk-live-123"
    credential = Credential.objects.get(id=new_id)

    # Without a credential, each workspace attaches its own.
    per_workspace = owner.patch(
        client, path, {"credential_requirements": [{**link, "credential_id": None}]}
    )
    assert per_workspace.status_code == 200
    assert per_workspace.json()["credential_requirements"][0]["credential_id"] is None
    with pytest.raises(plugin_runtime.PluginCredentialConfigError):
        plaintexts()
    WorkspaceConfigurationService().update(
        workspace.id,
        WorkspaceChanges(credentials=[credential], plugin_ids=[plugin_id]),
        user=owner.user,
        organization_id=owner.org.id,
    )
    assert plaintexts() == {"acme_key": "sk-new"}

    # The credential must belong to the linked service.
    other_service = CredentialServiceSvc().create_secret_service(
        name="Other", env_var_name="OTHER", owner=owner.user
    )
    other = CredentialSvc().create_personal_credential(
        service_id=other_service.id,
        name="Other",
        value="x",
        user=owner.user,
        org_id=owner.org.id,
    )
    mismatch = owner.patch(
        client,
        path,
        {"credential_requirements": [{**link, "credential_id": str(other.id)}]},
    )
    assert mismatch.status_code == 400
    assert "does not belong" in mismatch.json()["detail"]


@pytest.mark.django_db
def test_organization_plugins_share_organization_credentials_only(client: Client):
    org = make_org()
    admin = make_caller(
        org,
        role=MembershipRole.ADMIN,
        permissions=[*DEFAULT_PERMISSIONS, APIKeyPermission.CREDENTIALS_WRITE.value],
    )
    created = admin.post(
        client,
        PLUGINS,
        plugin_body(
            scope="organization",
            mcp_servers=[
                {
                    "name": "Remote",
                    "transport": "streamable_http",
                    "url": "https://mcp.example.com/mcp",
                    "headers": {"Authorization": "{{credential.authorization}}"},
                }
            ],
            credential_requirements=[
                {
                    "key": "authorization",
                    "new_service": {"name": "Remote token"},
                    "value": "Bearer team-token",
                }
            ],
        ),
    )
    assert created.status_code == 201, created.content[:500]
    requirement = created.json()["credential_requirements"][0]
    assert requirement["credential_scope"] == "organization"
    service = CredentialService.objects.get(id=requirement["service_id"])
    assert (service.owner_id, service.organization_id) == (None, org.id)

    personal = CredentialSvc().create_personal_credential(
        service_id=service.id,
        name="Mine",
        value="Bearer mine",
        user=admin.user,
        org_id=org.id,
    )
    rejected = admin.patch(
        client,
        f"{PLUGINS}{created.json()['id']}/",
        {
            "credential_requirements": [
                {
                    "key": "authorization",
                    "service_id": str(service.id),
                    "credential_id": str(personal.id),
                }
            ]
        },
    )
    assert rejected.status_code == 400
    assert "organization credentials" in rejected.json()["detail"]


@pytest.mark.django_db
def test_storing_credential_values_needs_the_credentials_permission(client: Client):
    member = make_caller(make_org())
    response = member.post(
        client,
        PLUGINS,
        plugin_body(
            credential_requirements=[
                {"key": "token", "new_service": {"name": "Token"}, "value": "x"}
            ]
        ),
    )
    assert response.status_code == 403
    assert "credentials:write" in response.json()["detail"]
    assert not CredentialService.objects.filter(name="Token").exists()


@pytest.mark.django_db
def test_stdio_command_line_is_split_without_a_shell(client: Client):
    split = normalize_mcp_payload(
        {"name": "Acme", "command": "npx -y @acme/mcp --flag 'a b'"}
    )
    assert (split["command"], split["args"]) == (
        "npx",
        ["-y", "@acme/mcp", "--flag", "a b"],
    )
    plain = normalize_mcp_payload({"name": "Acme", "command": "npx", "args": ["-y"]})
    assert (plain["command"], plain["args"]) == ("npx", ["-y"])
    with pytest.raises(ValueError, match="whole command line"):
        normalize_mcp_payload({"name": "Acme", "command": "npx -y", "args": ["x"]})
    with pytest.raises(ValueError, match="cannot be parsed"):
        normalize_mcp_payload({"name": "Acme", "command": "npx 'unterminated"})

    owner = make_caller(make_org())
    created = owner.post(
        client,
        PLUGINS,
        plugin_body(
            mcp_servers=[{"name": "Acme", "command": "npx -y @acme/mcp --flag 'a b'"}]
        ),
    )
    assert created.status_code == 201, created.content[:500]
    server = created.json()["mcp_servers"][0]
    assert (server["command"], server["args"]) == (
        "npx",
        ["-y", "@acme/mcp", "--flag", "a b"],
    )
    ambiguous = owner.post(
        client,
        PLUGINS,
        plugin_body(
            "Ambiguous",
            mcp_servers=[{"name": "Acme", "command": "npx -y", "args": ["x"]}],
        ),
    )
    assert ambiguous.status_code == 400
