"""
Tests for plugin model constraints and validation.
"""

from __future__ import annotations

import uuid

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction

from apps.credentials.models import CredentialService
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.plugins.models import (
    OrgPluginActivation,
    Plugin,
    PluginCredentialRequirement,
    PluginMcpServer,
    PluginSkill,
    WorkspacePluginActivation,
)
from apps.runners.models.runners import Runner
from apps.runners.tests.factories import create_workspace


def _org(name: str) -> Organization:
    return Organization.objects.create(
        name=name, slug=f"{name.lower()}-{uuid.uuid4().hex[:8]}"
    )


@pytest.mark.django_db
def test_global_slug_unique_and_org_slug_scoped():
    Plugin.objects.create(name="G", slug="dup")
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Plugin.objects.create(name="G2", slug="dup")

    org_a, org_b = _org("A"), _org("B")
    Plugin.objects.create(name="P", slug="same", organization=org_a)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Plugin.objects.create(name="P2", slug="same", organization=org_a)
    # Same slug in another org is fine; global slug independent of org slugs.
    Plugin.objects.create(name="P3", slug="same", organization=org_b)
    Plugin.objects.create(name="G3", slug="same")


@pytest.mark.django_db
def test_personal_slug_scoped_to_owner_and_scopes_exclusive():
    user_model = get_user_model()
    alice = user_model.objects.create_user(
        email=f"a-{uuid.uuid4().hex[:8]}@t.local", password="secret"
    )
    bob = user_model.objects.create_user(
        email=f"b-{uuid.uuid4().hex[:8]}@t.local", password="secret"
    )
    mine = Plugin.objects.create(name="Mine", slug="mine", owner=alice)
    assert mine.scope == "personal"
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Plugin.objects.create(name="Mine 2", slug="mine", owner=alice)
    # Other owners, organizations and built-ins may reuse the slug.
    Plugin.objects.create(name="Mine", slug="mine", owner=bob)
    org = _org("Scope")
    assert Plugin.objects.create(name="O", slug="mine", organization=org).scope == (
        "organization"
    )
    assert Plugin.objects.create(name="G", slug="mine").scope == "builtin"
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Plugin.objects.create(
                name="Both", slug="both", owner=alice, organization=org
            )


@pytest.mark.django_db
def test_component_unique_constraints():
    plugin = Plugin.objects.create(name="P", slug=f"p-{uuid.uuid4().hex[:8]}")
    PluginSkill.objects.create(plugin=plugin, name="S", slug="s", body="b", position=0)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            PluginSkill.objects.create(
                plugin=plugin, name="S2", slug="s", body="b", position=1
            )
    PluginMcpServer.objects.create(
        plugin=plugin, name="M", slug="m", transport="stdio", command="npx"
    )
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            PluginMcpServer.objects.create(
                plugin=plugin, name="M2", slug="m", transport="stdio", command="npx"
            )


@pytest.mark.django_db
def test_activation_unique_constraints():
    user_model = get_user_model()
    user = user_model.objects.create_user(
        email=f"u-{uuid.uuid4().hex[:8]}@t.local", password="secret"
    )
    org = _org("Act")
    plugin = Plugin.objects.create(name="P", slug=f"p-{uuid.uuid4().hex[:8]}")
    OrgPluginActivation.objects.create(organization=org, plugin=plugin, enabled_by=user)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            OrgPluginActivation.objects.create(organization=org, plugin=plugin)

    runner = Runner.objects.create(
        name="r", api_token_hash=uuid.uuid4().hex, organization=org
    )
    workspace = create_workspace(runner=runner, name="w", created_by=user)
    WorkspacePluginActivation.objects.create(
        workspace=workspace, plugin=plugin, enabled_by=user
    )
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            WorkspacePluginActivation.objects.create(workspace=workspace, plugin=plugin)


@pytest.mark.django_db
def test_requirement_unique_constraints():
    plugin = Plugin.objects.create(name="P", slug=f"p-{uuid.uuid4().hex[:8]}")
    svc_a = CredentialService.objects.create(
        name="A",
        slug=f"a-{uuid.uuid4().hex[:8]}",
        credential_type="env",
        env_var_name="A_TOKEN",
    )
    svc_b = CredentialService.objects.create(
        name="B",
        slug=f"b-{uuid.uuid4().hex[:8]}",
        credential_type="env",
        env_var_name="B_TOKEN",
    )
    PluginCredentialRequirement.objects.create(
        plugin=plugin, key="api_key", credential_service=svc_a
    )
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            PluginCredentialRequirement.objects.create(
                plugin=plugin, key="api_key", credential_service=svc_b
            )
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            PluginCredentialRequirement.objects.create(
                plugin=plugin, key="other", credential_service=svc_a
            )


@pytest.mark.django_db
def test_credential_service_org_slug_constraints():
    org_a, org_b = _org("SvcA"), _org("SvcB")
    CredentialService.objects.create(
        name="G", slug="shared-svc", credential_type="env", env_var_name="X"
    )
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            CredentialService.objects.create(
                name="G2", slug="shared-svc", credential_type="env", env_var_name="Y"
            )
    CredentialService.objects.create(
        name="O",
        slug="shared-svc",
        credential_type="env",
        env_var_name="Z",
        organization=org_a,
    )
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            CredentialService.objects.create(
                name="O2",
                slug="shared-svc",
                credential_type="env",
                env_var_name="W",
                organization=org_a,
            )
    CredentialService.objects.create(
        name="O3",
        slug="shared-svc",
        credential_type="env",
        env_var_name="V",
        organization=org_b,
    )


@pytest.mark.django_db
def test_member_orgs_do_not_auto_enable_playwright():
    from apps.organizations.services import OrganizationService

    user_model = get_user_model()
    user = user_model.objects.create_user(
        email=f"seed-{uuid.uuid4().hex[:8]}@t.local", password="secret"
    )
    org = OrganizationService().create_organization(name="SeedOrg", user=user)
    Membership.objects.filter(user=user, organization=org).update(
        role=MembershipRole.ADMIN
    )
    playwright = Plugin.objects.filter(
        slug="playwright", organization__isnull=True
    ).first()
    assert playwright is not None
    assert not OrgPluginActivation.objects.filter(
        organization=org, plugin=playwright
    ).exists()
