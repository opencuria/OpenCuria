"""Unit tests for the plugin runtime snapshot + credential rendering.

Covers effective-plugin resolution (visible, enabled+published, org AND
workspace activation), credential templates (personal/org, missing,
org-deactivate, foreign rows ignored), and the guarantee that no secret
values are logged or returned through the API-shaped payloads.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest

from apps.credentials.models import (
    Credential,
    CredentialService,
    OrgCredentialServiceActivation,
)
from apps.credentials.services.credentials import CredentialSvc
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.plugins.models import Plugin
from apps.plugins.schemas import PluginPayload
from apps.plugins.services import runtime as plugin_runtime
from apps.plugins.services.plugins import (
    PluginChanges,
    PluginComponents,
    PluginDraft,
    PluginEditor,
    PluginService,
)
from apps.plugins.services.workspace_selection import WorkspacePluginService
from apps.runners.models.runners import Runner
from common.exceptions import ConflictError, NotFoundError
from common.utils import encrypt_value, hash_token
from tests.apps.accounts.factories import create_user
from tests.apps.plugins.factories import without_core_plugins
from tests.apps.runners.factories import create_workspace


def _runtime_service(org, name: str, env_var_name: str):
    """Create and activate a service used by a test plugin dependency."""
    service = CredentialService.objects.create(
        name=name,
        slug=f"{name.lower().replace(' ', '-')}-{uuid.uuid4().hex[:8]}",
        organization=org,
        credential_type="env",
        env_var_name=env_var_name,
    )
    OrgCredentialServiceActivation.objects.create(
        organization=org, credential_service=service
    )
    return service


@pytest.fixture
def org_ctx(db):
    user = create_user(
        email=f"rt-{uuid.uuid4().hex[:8]}@example.com", password="secret"
    )
    org = Organization.objects.create(
        name=f"RT {uuid.uuid4().hex[:6]}", slug=f"rt-{uuid.uuid4().hex[:10]}"
    )
    Membership.objects.create(user=user, organization=org, role=MembershipRole.ADMIN)
    runner = Runner.objects.create(
        name="rt-runner",
        api_token_hash=hash_token(uuid.uuid4().hex),
        organization=org,
    )
    workspace = create_workspace(runner=runner, name="rt-ws", created_by=user)
    without_core_plugins(org)
    return {"user": user, "org": org, "workspace": workspace}


def _org_credential(org_ctx, service_id: uuid.UUID, value: str) -> Credential:
    """Create an organization credential of *service_id* holding *value*."""
    return CredentialSvc().create_org_credential(
        organization_id=org_ctx["org"].id,
        service_id=service_id,
        name="tok",
        value=value,
        user=org_ctx["user"],
    )


def _enable_with_credential(org_ctx, plugin_id, credential: Credential) -> None:
    """Attach *credential* to the test workspace and enable *plugin_id* there."""
    from apps.runners.services.workspace_configuration import (
        WorkspaceChanges,
        WorkspaceConfigurationService,
    )

    org_ctx["workspace"].credentials.add(credential)
    WorkspaceConfigurationService().update(
        org_ctx["workspace"].id,
        WorkspaceChanges(credentials=[credential], plugin_ids=[plugin_id]),
        user=org_ctx["user"],
        organization_id=org_ctx["org"].id,
    )


def _make_plugin(org, user, *, name="P", slug="p", published=True, enabled=True):
    return PluginService().create_plugin(
        PluginEditor(org.id, user, admin=True),
        PluginDraft(
            name=name,
            slug=slug,
            scope="organization",
            enabled=enabled,
            published=published,
        ),
        PluginComponents(
            skills=[{"name": "Guide", "body": "# guide", "position": 0}],
            mcp_servers=[
                {
                    "name": "Tools",
                    "transport": "stdio",
                    "command": "npx",
                    "args": ["-y", "thing"],
                    "env": {"TOKEN": "{{credential.api_key}}"},
                }
            ],
            credential_requirements=[
                {
                    "key": "api_key",
                    "required": True,
                    "service_id": str(
                        _runtime_service(org, "RT Service", "RT_TOKEN").id
                    ),
                }
            ],
        ),
    )


@pytest.mark.django_db
def test_snapshot_only_effective_plugins(org_ctx):
    PluginService().create_plugin(
        PluginEditor(org_ctx["org"].id, org_ctx["user"], admin=True),
        PluginDraft(
            name="Hidden", slug="hidden", scope="organization", published=False
        ),
        PluginComponents(skills=[], mcp_servers=[]),
    )
    payload = _make_plugin(org_ctx["org"], org_ctx["user"])
    plugin_id = payload["id"]
    from apps.plugins.models import PluginMcpServer

    PluginMcpServer.objects.filter(plugin_id=plugin_id).update(
        resources={"desktop": {"activation": "first_tool"}}
    )
    service_id = uuid.UUID(str(payload["credential_requirements"][0]["service_id"]))
    PluginService().set_org_activation(
        plugin_id, org_id=org_ctx["org"].id, user=org_ctx["user"], active=True
    )
    # No workspace activation yet -> no effective plugins.
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=org_ctx["workspace"], org_id=org_ctx["org"].id
    )
    assert snapshot.plugins == ()

    credential = _org_credential(org_ctx, service_id, "secret-value")
    _enable_with_credential(org_ctx, plugin_id, credential)
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=org_ctx["workspace"], org_id=org_ctx["org"].id
    )
    assert [p.slug for p in snapshot.plugins] == ["p"]
    assert len(snapshot.plugins[0].skills) == 1
    assert len(snapshot.plugins[0].mcp_servers) == 1
    desktop = snapshot.plugins[0].mcp_servers[0].resources.desktop
    assert desktop is not None
    assert desktop.activation == "first_tool"
    assert snapshot.plugin_skills
    assert "guide" in snapshot.plugin_skills[0].markdown.lower()


@pytest.mark.django_db
def test_org_deactivate_makes_workspace_activation_ineffective(org_ctx):
    payload = _make_plugin(org_ctx["org"], org_ctx["user"])
    plugin_id = payload["id"]
    service_id = uuid.UUID(str(payload["credential_requirements"][0]["service_id"]))
    PluginService().set_org_activation(
        plugin_id, org_id=org_ctx["org"].id, user=org_ctx["user"], active=True
    )
    credential = _org_credential(org_ctx, service_id, "secret-value")
    _enable_with_credential(org_ctx, plugin_id, credential)
    PluginService().set_org_activation(
        plugin_id, org_id=org_ctx["org"].id, user=org_ctx["user"], active=False
    )
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=org_ctx["workspace"], org_id=org_ctx["org"].id
    )
    assert snapshot.plugins == ()

    # Re-enabling restores the existing workspace selection.
    PluginService().set_org_activation(
        plugin_id, org_id=org_ctx["org"].id, user=org_ctx["user"], active=True
    )
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=org_ctx["workspace"], org_id=org_ctx["org"].id
    )
    assert [plugin.id for plugin in snapshot.plugins] == [plugin_id]


@pytest.mark.django_db
def test_foreign_plugin_rows_ignored(org_ctx):
    other_org = Organization.objects.create(
        name=f"Other {uuid.uuid4().hex[:6]}", slug=f"other-{uuid.uuid4().hex[:10]}"
    )
    Membership.objects.create(
        user=org_ctx["user"], organization=other_org, role=MembershipRole.ADMIN
    )
    payload = _make_plugin(other_org, org_ctx["user"], name="Foreign", slug="foreign")
    plugin_id = payload["id"]
    PluginService().set_org_activation(
        plugin_id, org_id=other_org.id, user=org_ctx["user"], active=True
    )
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=org_ctx["workspace"], org_id=org_ctx["org"].id
    )
    assert all(str(p.id) != str(plugin_id) for p in snapshot.plugins)


@pytest.mark.django_db
def test_personal_and_org_credential_templates(org_ctx):
    payload = _make_plugin(org_ctx["org"], org_ctx["user"])
    plugin_id = payload["id"]
    service_id = uuid.UUID(str(payload["credential_requirements"][0]["service_id"]))
    PluginService().set_org_activation(
        plugin_id, org_id=org_ctx["org"].id, user=org_ctx["user"], active=True
    )
    credential = CredentialSvc().create_personal_credential(
        service_id=service_id,
        name="personal",
        value="personal-secret",
        user=org_ctx["user"],
        org_id=org_ctx["org"].id,
    )
    _enable_with_credential(org_ctx, plugin_id, credential)
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=org_ctx["workspace"], org_id=org_ctx["org"].id
    )
    plugin = snapshot.plugins[0]
    resolved = plugin_runtime.resolve_runtime_credentials(
        snapshot, workspace=org_ctx["workspace"]
    )
    assert resolved[plugin.id]["api_key"] == "personal-secret"
    env, _headers = plugin_runtime.render_server_config(
        plugin, plugin.mcp_servers[0], resolved[plugin.id]
    )
    assert env == {"TOKEN": "personal-secret"}


@pytest.mark.django_db
def test_missing_required_credential_fails_fast(org_ctx):
    payload = _make_plugin(org_ctx["org"], org_ctx["user"])
    plugin_id = payload["id"]
    PluginService().set_org_activation(
        plugin_id, org_id=org_ctx["org"].id, user=org_ctx["user"], active=True
    )
    # Bypass the attach-time guard: create the workspace activation row
    # directly so runtime resolution sees the gap.
    plugin = Plugin.objects.get(id=plugin_id)
    org_ctx["workspace"].plugin_activations.create(plugin=plugin)
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=org_ctx["workspace"], org_id=org_ctx["org"].id
    )
    assert len(snapshot.plugins) == 1
    with pytest.raises(plugin_runtime.PluginCredentialConfigError, match="api_key"):
        plugin_runtime.resolve_runtime_credentials(
            snapshot, workspace=org_ctx["workspace"]
        )


@pytest.mark.django_db
def test_optional_placeholder_referenced_but_missing_is_config_error(org_ctx):
    created = PluginService().create_plugin(
        PluginEditor(org_ctx["org"].id, org_ctx["user"], admin=True),
        PluginDraft(name="Opt", slug="opt", scope="organization"),
        PluginComponents(
            skills=[],
            mcp_servers=[
                {
                    "name": "Tools",
                    "transport": "stdio",
                    "command": "npx",
                    "env": {"OPTIONAL": "prefix-{{credential.opt_key}}-suffix"},
                }
            ],
            credential_requirements=[
                {
                    "key": "opt_key",
                    "required": False,
                    "service_id": str(
                        _runtime_service(org_ctx["org"], "Opt Service", "OPT_TOKEN").id
                    ),
                }
            ],
        ),
    )
    plugin_id = created["id"]
    PluginService().set_org_activation(
        plugin_id, org_id=org_ctx["org"].id, user=org_ctx["user"], active=True
    )
    plugin = Plugin.objects.get(id=plugin_id)
    org_ctx["workspace"].plugin_activations.create(plugin=plugin)
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=org_ctx["workspace"], org_id=org_ctx["org"].id
    )
    resolved = plugin_runtime.resolve_runtime_credentials(
        snapshot, workspace=org_ctx["workspace"]
    )
    assert resolved[plugin_id] == {}
    with pytest.raises(plugin_runtime.PluginCredentialConfigError, match="opt_key"):
        plugin_runtime.render_server_config(
            snapshot.plugins[0], snapshot.plugins[0].mcp_servers[0], {}
        )


@pytest.mark.django_db
def test_unknown_placeholder_key_is_config_error(org_ctx):
    created = PluginService().create_plugin(
        PluginEditor(org_ctx["org"].id, org_ctx["user"], admin=True),
        PluginDraft(name="Bad", slug="bad", scope="organization"),
        PluginComponents(
            skills=[],
            mcp_servers=[
                {
                    "name": "Tools",
                    "transport": "stdio",
                    "command": "npx",
                    "env": {"TOKEN": "{{credential.nope}}"},
                }
            ],
        ),
    )
    plugin_id = created["id"]
    PluginService().set_org_activation(
        plugin_id, org_id=org_ctx["org"].id, user=org_ctx["user"], active=True
    )
    plugin = Plugin.objects.get(id=plugin_id)
    org_ctx["workspace"].plugin_activations.create(plugin=plugin)
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=org_ctx["workspace"], org_id=org_ctx["org"].id
    )
    with pytest.raises(plugin_runtime.PluginCredentialConfigError, match="nope"):
        plugin_runtime.render_server_config(
            snapshot.plugins[0], snapshot.plugins[0].mcp_servers[0], {}
        )


@pytest.mark.django_db
def test_literals_preserved_and_unused_mapping_validated(org_ctx):
    created = PluginService().create_plugin(
        PluginEditor(org_ctx["org"].id, org_ctx["user"], admin=True),
        PluginDraft(name="Lit", slug="lit", scope="organization"),
        PluginComponents(
            skills=[],
            mcp_servers=[
                {
                    "name": "HTTP",
                    "transport": "streamable_http",
                    "url": "http://localhost:9000/mcp",
                    "env": {"IGNORED": "plain"},
                    "headers": {"X-Mode": "mode-{{credential.req_key}}-end"},
                }
            ],
            credential_requirements=[
                {
                    "key": "req_key",
                    "required": True,
                    "service_id": str(
                        _runtime_service(org_ctx["org"], "Lit Service", "LIT_TOKEN").id
                    ),
                }
            ],
        ),
    )
    service_id = uuid.UUID(str(created["credential_requirements"][0]["service_id"]))
    credential = CredentialSvc().create_org_credential(
        organization_id=org_ctx["org"].id,
        service_id=service_id,
        name="lit",
        value="lit-secret",
        user=org_ctx["user"],
    )
    org_ctx["workspace"].credentials.add(credential)
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=org_ctx["workspace"], org_id=org_ctx["org"].id
    )
    assert snapshot.plugins == ()
    PluginService().set_org_activation(
        created["id"],
        org_id=org_ctx["org"].id,
        user=org_ctx["user"],
        active=True,
    )
    plugin = Plugin.objects.get(id=created["id"])
    org_ctx["workspace"].plugin_activations.create(plugin=plugin)
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=org_ctx["workspace"], org_id=org_ctx["org"].id
    )
    resolved = plugin_runtime.resolve_runtime_credentials(
        snapshot, workspace=org_ctx["workspace"]
    )
    env, headers = plugin_runtime.render_server_config(
        snapshot.plugins[0],
        snapshot.plugins[0].mcp_servers[0],
        resolved[snapshot.plugins[0].id],
    )
    assert env == {"IGNORED": "plain"}
    assert headers == {"X-Mode": "mode-lit-secret-end"}


@pytest.mark.django_db
def test_no_secret_values_in_snapshot(caplog, org_ctx):
    payload = _make_plugin(org_ctx["org"], org_ctx["user"])
    plugin_id = payload["id"]
    service_id = uuid.UUID(str(payload["credential_requirements"][0]["service_id"]))
    PluginService().set_org_activation(
        plugin_id, org_id=org_ctx["org"].id, user=org_ctx["user"], active=True
    )
    credential = _org_credential(org_ctx, service_id, "top-secret-value")
    _enable_with_credential(org_ctx, plugin_id, credential)
    with caplog.at_level("INFO"):
        snapshot = plugin_runtime.build_workspace_plugin_snapshot(
            workspace=org_ctx["workspace"], org_id=org_ctx["org"].id
        )
        plugin_runtime.resolve_runtime_credentials(
            snapshot, workspace=org_ctx["workspace"]
        )
    assert "top-secret-value" not in repr(snapshot)
    assert "top-secret-value" not in caplog.text
    assert isinstance(snapshot.plugins[0].requirements[0].service_id, uuid.UUID)
    assert not isinstance(CredentialService.objects.get(id=service_id), str)


@pytest.mark.django_db
def test_prepared_runtime_repr_hides_plaintexts(org_ctx):
    """PreparedPluginRuntime repr must never carry decrypted secrets."""
    from apps.plugins.services.runtime_snapshot import PreparedPluginRuntime

    payload = _make_plugin(org_ctx["org"], org_ctx["user"])
    plugin_id = payload["id"]
    service_id = uuid.UUID(str(payload["credential_requirements"][0]["service_id"]))
    PluginService().set_org_activation(
        plugin_id, org_id=org_ctx["org"].id, user=org_ctx["user"], active=True
    )
    credential = _org_credential(org_ctx, service_id, "prepared-top-secret")
    _enable_with_credential(org_ctx, plugin_id, credential)
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=org_ctx["workspace"], org_id=org_ctx["org"].id
    )
    resolved = plugin_runtime.resolve_runtime_credentials(
        snapshot, workspace=org_ctx["workspace"]
    )
    prepared = PreparedPluginRuntime(
        snapshot=snapshot,
        plaintexts=dict(resolved),
    )
    assert "prepared-top-secret" not in repr(prepared)
    assert "prepared-top-secret" not in repr(prepared.snapshot)
    assert prepared.plaintexts_for(plugin_id)["api_key"] == "prepared-top-secret"


@pytest.mark.django_db
def test_stale_workspace_org_relation_fails_closed_without_query(org_ctx):
    """A workspace without a loaded runner relation fails closed (no ORM)."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    payload = _make_plugin(org_ctx["org"], org_ctx["user"])
    plugin_id = payload["id"]
    PluginService().set_org_activation(
        plugin_id, org_id=org_ctx["org"].id, user=org_ctx["user"], active=True
    )
    from apps.runners.models.workspaces import Workspace as _Workspace

    bare = _Workspace(id=org_ctx["workspace"].id)
    with (
        CaptureQueriesContext(connection) as queries,
        pytest.raises(plugin_runtime.PluginCredentialConfigError),
    ):
        plugin_runtime.build_workspace_plugin_snapshot(
            workspace=bare, org_id=org_ctx["org"].id
        )
    assert queries.captured_queries == []


@pytest.mark.django_db
@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize(
    "scope", ["global", "current", "foreign", "internal", "missing"]
)
def test_requirement_service_visibility_and_atomicity(
    org_ctx: dict[str, Any], operation: str, scope: str
) -> None:
    """Dependency lookup preserves visibility and rolls back rejected edits."""
    service_id = uuid.uuid4()
    if scope != "missing":
        organization = None
        if scope == "current":
            organization = org_ctx["org"]
        elif scope == "foreign":
            organization = Organization.objects.create(name="Foreign", slug="foreign")
        service_id = CredentialService.objects.create(
            name="Dependency",
            slug="boundary-dependency",
            organization=organization,
            credential_type="provider_secret" if scope == "internal" else "env",
            env_var_name="BOUNDARY_TOKEN",
        ).id

    service = PluginService()
    original = _make_plugin(org_ctx["org"], org_ctx["user"])
    editor = PluginEditor(org_ctx["org"].id, org_ctx["user"], admin=True)
    components = PluginComponents(
        credential_requirements=[{"key": "token", "service_id": str(service_id)}]
    )

    def write() -> PluginPayload:
        if operation == "create":
            return service.create_plugin(
                editor,
                PluginDraft(name="Changed", slug="changed", scope="organization"),
                components,
            )
        return service.update_plugin(
            original["id"], editor, PluginChanges(name="Changed"), components
        )

    if scope in {"global", "current"}:
        result = write()
        assert result["credential_requirements"][0]["service_id"] == service_id
    else:
        with pytest.raises(NotFoundError) as error:
            write()
        assert error.value.code == "not_found"
        assert error.value.message == f"CredentialService '{service_id}' not found"
        assert not Plugin.objects.filter(slug="changed").exists()
        assert original in service.list_visible(org_id=org_ctx["org"].id)


@pytest.mark.django_db
@pytest.mark.parametrize("foreign_owner", [False, True])
def test_runtime_attachment_order_and_ownership(
    org_ctx: dict[str, Any], foreign_owner: bool
) -> None:
    """Newest valid attachment wins; a newer foreign personal row is ignored."""
    payload = _make_plugin(org_ctx["org"], org_ctx["user"])
    plugin_id = payload["id"]
    service_id = payload["credential_requirements"][0]["service_id"]
    service = PluginService()
    service.set_org_activation(
        plugin_id, org_id=org_ctx["org"].id, user=org_ctx["user"], active=True
    )
    org_ctx["workspace"].plugin_activations.create(plugin_id=plugin_id)
    oldest = Credential.objects.create(
        service_id=service_id,
        organization=org_ctx["org"],
        name="Oldest",
        encrypted_value=encrypt_value("old-secret"),
    )
    owner = org_ctx["user"]
    if foreign_owner:
        owner = create_user(email="foreign@example.test")
    newest = Credential.objects.create(
        service_id=service_id,
        user=owner,
        name="Newest",
        encrypted_value=encrypt_value("new-secret"),
    )
    org_ctx["workspace"].credentials.add(oldest, newest)
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=org_ctx["workspace"], org_id=org_ctx["org"].id
    )
    assert plugin_runtime.resolve_runtime_credentials(
        snapshot, workspace=org_ctx["workspace"]
    ) == {plugin_id: {"api_key": "old-secret" if foreign_owner else "new-secret"}}
    assert (
        next(
            row
            for row in WorkspacePluginService().list_workspace_plugins(
                workspace=org_ctx["workspace"], org_id=org_ctx["org"].id
            )
            if row["id"] == plugin_id
        )["ready"]
        is True
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "resolve",
    [
        plugin_runtime.resolve_runtime_credentials,
        plugin_runtime.resolve_runtime_oauth_credentials,
    ],
)
def test_plugin_runtime_rejects_internal_provider_attachments(
    org_ctx: dict[str, Any], resolve: Callable[..., Any]
) -> None:
    """Even an empty plugin snapshot must reject an internal secret attachment."""
    service = CredentialService.objects.create(
        name="Internal", slug="boundary-internal", credential_type="provider_secret"
    )
    credential = Credential.objects.create(
        service=service,
        user=org_ctx["user"],
        name="Internal",
        encrypted_value=encrypt_value("internal-secret"),
    )
    org_ctx["workspace"].credentials.add(credential)
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=org_ctx["workspace"], org_id=org_ctx["org"].id
    )
    with pytest.raises(
        ConflictError, match="Internal provider secrets cannot be used by plugins"
    ):
        resolve(snapshot, workspace=org_ctx["workspace"])


@pytest.mark.django_db
def test_seeded_servers_carry_their_windows_deviations(org_ctx):
    """Catalog Playwright and core Computer Use resolve per guest OS; copies do not."""
    from apps.plugins.models import OrgPluginOptOut
    from apps.plugins.services.catalog import CATALOG, PLAYWRIGHT_PLUGIN_ID
    from apps.plugins.services.runtime_snapshot import McpServerUnavailableError
    from apps.runners.services.workspace_configuration import (
        WorkspaceChanges,
        WorkspaceConfigurationService,
    )

    org, user = org_ctx["org"], org_ctx["user"]
    OrgPluginOptOut.objects.filter(organization=org).delete()
    entry = next(item for item in CATALOG if item.id == PLAYWRIGHT_PLUGIN_ID)
    package = ["-y", f"@playwright/mcp@{entry.version}"]
    copy = PluginService().create_plugin(
        PluginEditor(org.id, user, admin=True),
        PluginDraft(name="Playwright copy", slug="playwright", scope="organization"),
        PluginComponents(
            skills=[],
            mcp_servers=[
                {
                    "name": "Playwright",
                    "slug": "playwright",
                    "command": "npx",
                    "args": [],
                }
            ],
        ),
    )
    plugin_ids = [PLAYWRIGHT_PLUGIN_ID, uuid.UUID(str(copy["id"]))]
    for plugin_id in plugin_ids:
        PluginService().set_org_activation(
            plugin_id, org_id=org.id, user=user, active=True
        )
    WorkspaceConfigurationService().update(
        org_ctx["workspace"].id,
        WorkspaceChanges(credentials=[], plugin_ids=plugin_ids),
        user=user,
        organization_id=org.id,
    )
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=org_ctx["workspace"], org_id=org.id
    )
    servers = {
        (plugin.organization_id is None, plugin.slug): plugin.mcp_servers[0]
        for plugin in snapshot.plugins
    }
    seeded = servers[(True, "playwright")]
    assert seeded.for_guest("linux") is seeded
    assert list(seeded.for_guest("linux").args) == [*package, *entry.args]
    windows = seeded.for_guest("windows")
    assert list(windows.args) == [*package, *(entry.windows_args or ())]
    assert windows.command == seeded.command
    assert windows.env == seeded.env
    assert "--no-sandbox" not in windows.args
    assert "--executable-path" not in windows.args
    assert servers[(False, "playwright")].guest_overrides == {}
    cua = servers[(True, "computer-use")]
    assert cua.runs_on("linux")
    assert not cua.runs_on("windows")
    assert cua.for_guest("linux") is cua
    with pytest.raises(
        McpServerUnavailableError, match="not available for Windows workspaces"
    ):
        cua.for_guest("windows")
    org_copy = servers[(False, "playwright")]
    assert org_copy.guest_overrides == {}
    assert org_copy.for_guest("windows") is org_copy


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ({"activation": "first_tool"}, "first_tool"),
        ({"activation": "server_start"}, "server_start"),
        ({"activation": "on_demand"}, "server_start"),
        ({"activation": None}, "server_start"),
        ({}, "server_start"),
        ("first_tool", "server_start"),
        (["first_tool"], "server_start"),
    ],
)
def test_unknown_desktop_policies_start_with_the_server(stored, expected):
    """Regression (BE-6): a stored policy other than first_tool is server_start.

    Before, an unvalidated value passed through or a non-object raised
    AttributeError.
    """
    from apps.plugins.models import PluginMcpServer
    from apps.plugins.services import runtime

    snapshot = runtime._resources(PluginMcpServer(resources={"desktop": stored}))

    assert snapshot.desktop is not None
    assert snapshot.desktop.activation == expected
    assert runtime._resources(PluginMcpServer(resources={})).desktop is None
