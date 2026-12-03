"""MCP runtime snapshots fail closed.

A workspace org mismatch raises; foreign attached credentials are ignored
(missing-required gap, no leak).
"""

from __future__ import annotations

import pytest

from apps.credentials.domain import ServiceDefinition
from apps.credentials.enums import CredentialType
from apps.plugins.services.plugins import PluginComponents, PluginDraft, PluginEditor
from apps.runners.tests.factories import create_workspace

# -- snapshot fail-closed -------------------------------------------------------


@pytest.mark.django_db
def test_workspace_org_mismatch_fails_closed(db):
    import uuid as _uuid

    from django.contrib.auth import get_user_model

    from apps.organizations.models import Organization
    from apps.plugins.services import runtime as plugin_runtime
    from apps.runners.models.runners import Runner
    from common.utils import hash_token

    user_model = get_user_model()
    user = user_model.objects.create_user(
        email=f"mm-{_uuid.uuid4().hex[:8]}@example.com", password="s"
    )
    org_a = Organization.objects.create(name="A", slug=f"a-{_uuid.uuid4().hex[:8]}")
    org_b = Organization.objects.create(name="B", slug=f"b-{_uuid.uuid4().hex[:8]}")
    runner = Runner.objects.create(
        name="r", api_token_hash=hash_token(_uuid.uuid4().hex), organization=org_a
    )
    workspace = create_workspace(runner=runner, name="w", created_by=user)
    with pytest.raises(plugin_runtime.PluginCredentialConfigError):
        plugin_runtime.build_workspace_plugin_snapshot(
            workspace=workspace, org_id=org_b.id
        )


@pytest.mark.django_db
def test_foreign_credential_attach_ignored(db, caplog):
    import uuid as _uuid

    from django.contrib.auth import get_user_model

    from apps.credentials.services.credentials import CredentialSvc
    from apps.credentials.services.service_definitions import CredentialServiceSvc
    from apps.organizations.models import Membership, MembershipRole, Organization
    from apps.plugins.models import Plugin
    from apps.plugins.services import runtime as plugin_runtime
    from apps.plugins.services.plugins import PluginService
    from apps.runners.models.runners import Runner
    from common.utils import hash_token

    user_model = get_user_model()
    user = user_model.objects.create_user(
        email=f"fc-{_uuid.uuid4().hex[:8]}@example.com", password="s"
    )
    org = Organization.objects.create(name="O", slug=f"o-{_uuid.uuid4().hex[:8]}")
    Membership.objects.create(user=user, organization=org, role=MembershipRole.ADMIN)
    other = Organization.objects.create(name="X", slug=f"x-{_uuid.uuid4().hex[:8]}")
    runner = Runner.objects.create(
        name="r", api_token_hash=hash_token(_uuid.uuid4().hex), organization=org
    )
    workspace = create_workspace(runner=runner, name="w", created_by=user)
    created = PluginService().create_plugin(
        PluginEditor(org.id, user, admin=True),
        PluginDraft(name="FP", slug="fp", scope="organization"),
        PluginComponents(
            skills=[],
            mcp_servers=[
                {
                    "name": "T",
                    "transport": "stdio",
                    "command": "npx",
                    "env": {"TOKEN": "{{credential.api_key}}"},
                }
            ],
            credential_requirements=[
                {
                    "key": "api_key",
                    "required": True,
                    "service_id": str(
                        CredentialServiceSvc()
                        .create_service(
                            ServiceDefinition(
                                name="S",
                                slug=f"s-{_uuid.uuid4().hex[:8]}",
                                credential_type=CredentialType.ENV,
                                env_var_name="S_TOKEN",
                            ),
                            organization_id=org.id,
                        )
                        .id
                    ),
                }
            ],
        ),
    )
    plugin_id = created["id"]
    PluginService().set_org_activation(plugin_id, org_id=org.id, user=user, active=True)
    plugin = Plugin.objects.get(id=plugin_id)
    workspace.plugin_activations.create(plugin=plugin)
    # Attach a credential owned by the OTHER org directly (simulated
    # corruption bypassing attach-time guards).
    from apps.credentials.services.service_definitions import CredentialServiceSvc

    foreign_svc = CredentialServiceSvc().create_service(
        ServiceDefinition(
            name="S",
            slug="s",
            credential_type=CredentialType.ENV,
            env_var_name="S_TOKEN",
        ),
        organization_id=other.id,
    )
    from apps.credentials.models import OrgCredentialServiceActivation

    OrgCredentialServiceActivation.objects.create(
        organization=other, credential_service=foreign_svc
    )
    foreign = CredentialSvc().create_org_credential(
        organization_id=other.id,
        service_id=foreign_svc.id,
        name="foreign",
        value="foreign-secret",
        user=user,
    )
    workspace.credentials.add(foreign)
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=workspace, org_id=org.id
    )
    assert len(snapshot.plugins) == 1
    with caplog.at_level("INFO"):
        with pytest.raises(plugin_runtime.PluginCredentialConfigError, match="api_key"):
            plugin_runtime.resolve_runtime_credentials(snapshot, workspace=workspace)
    assert "foreign-secret" not in caplog.text
