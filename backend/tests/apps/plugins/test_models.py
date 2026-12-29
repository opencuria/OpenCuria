"""
Tests for plugin model constraints and validation.
"""

from __future__ import annotations

import uuid

import pytest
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
from tests.apps.accounts.factories import create_user
from tests.apps.runners.factories import create_workspace


def _org(name: str) -> Organization:
    return Organization.objects.create(
        name=name, slug=f"{name.lower()}-{uuid.uuid4().hex[:8]}"
    )


@pytest.mark.django_db
def test_global_slug_unique_and_org_slug_scoped():
    Plugin.objects.create(name="G", slug="dup")
    with pytest.raises(IntegrityError), transaction.atomic():
        Plugin.objects.create(name="G2", slug="dup")

    org_a, org_b = _org("A"), _org("B")
    Plugin.objects.create(name="P", slug="same", organization=org_a)
    with pytest.raises(IntegrityError), transaction.atomic():
        Plugin.objects.create(name="P2", slug="same", organization=org_a)
    # Same slug in another org is fine; global slug independent of org slugs.
    Plugin.objects.create(name="P3", slug="same", organization=org_b)
    Plugin.objects.create(name="G3", slug="same")


@pytest.mark.django_db
def test_personal_slug_scoped_to_owner_and_scopes_exclusive():
    alice = create_user(email=f"a-{uuid.uuid4().hex[:8]}@t.local", password="secret")
    bob = create_user(email=f"b-{uuid.uuid4().hex[:8]}@t.local", password="secret")
    mine = Plugin.objects.create(name="Mine", slug="mine", owner=alice)
    assert mine.scope == "personal"
    with pytest.raises(IntegrityError), transaction.atomic():
        Plugin.objects.create(name="Mine 2", slug="mine", owner=alice)
    # Other owners, organizations and built-ins may reuse the slug.
    Plugin.objects.create(name="Mine", slug="mine", owner=bob)
    org = _org("Scope")
    assert Plugin.objects.create(name="O", slug="mine", organization=org).scope == (
        "organization"
    )
    assert Plugin.objects.create(name="G", slug="mine").scope == "builtin"
    with pytest.raises(IntegrityError), transaction.atomic():
        Plugin.objects.create(name="Both", slug="both", owner=alice, organization=org)


@pytest.mark.django_db
def test_component_unique_constraints():
    plugin = Plugin.objects.create(name="P", slug=f"p-{uuid.uuid4().hex[:8]}")
    PluginSkill.objects.create(plugin=plugin, name="S", slug="s", body="b", position=0)
    with pytest.raises(IntegrityError), transaction.atomic():
        PluginSkill.objects.create(
            plugin=plugin, name="S2", slug="s", body="b", position=1
        )
    PluginMcpServer.objects.create(
        plugin=plugin, name="M", slug="m", transport="stdio", command="npx"
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        PluginMcpServer.objects.create(
            plugin=plugin, name="M2", slug="m", transport="stdio", command="npx"
        )


@pytest.mark.django_db
def test_activation_unique_constraints():
    user = create_user(email=f"u-{uuid.uuid4().hex[:8]}@t.local", password="secret")
    org = _org("Act")
    plugin = Plugin.objects.create(name="P", slug=f"p-{uuid.uuid4().hex[:8]}")
    OrgPluginActivation.objects.create(organization=org, plugin=plugin, enabled_by=user)
    with pytest.raises(IntegrityError), transaction.atomic():
        OrgPluginActivation.objects.create(organization=org, plugin=plugin)

    runner = Runner.objects.create(
        name="r", api_token_hash=uuid.uuid4().hex, organization=org
    )
    workspace = create_workspace(runner=runner, name="w", created_by=user)
    WorkspacePluginActivation.objects.create(
        workspace=workspace, plugin=plugin, enabled_by=user
    )
    with pytest.raises(IntegrityError), transaction.atomic():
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
    with pytest.raises(IntegrityError), transaction.atomic():
        PluginCredentialRequirement.objects.create(
            plugin=plugin, key="api_key", credential_service=svc_b
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        PluginCredentialRequirement.objects.create(
            plugin=plugin, key="other", credential_service=svc_a
        )


@pytest.mark.django_db
def test_credential_service_org_slug_constraints():
    org_a, org_b = _org("SvcA"), _org("SvcB")
    CredentialService.objects.create(
        name="G", slug="shared-svc", credential_type="env", env_var_name="X"
    )
    with pytest.raises(IntegrityError), transaction.atomic():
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
    with pytest.raises(IntegrityError), transaction.atomic():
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
    from apps.organizations.services.organizations import OrganizationService

    user = create_user(email=f"seed-{uuid.uuid4().hex[:8]}@t.local", password="secret")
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


@pytest.mark.django_db
def test_saving_keeps_the_origin_in_step_with_owner_and_organization():
    owner = create_user(email=f"origin-{uuid.uuid4().hex[:8]}@t.local")
    org = Organization.objects.create(name="Origin", slug=f"o-{uuid.uuid4().hex[:8]}")

    personal = Plugin.objects.create(name="P", slug="p", owner=owner, origin="core")
    shared = Plugin.objects.create(name="O", slug="o", organization=org)
    catalog = Plugin.objects.create(name="C", slug="c", origin="personal")
    core = Plugin.objects.create(name="K", slug="k", origin="core")

    assert [p.origin for p in (personal, shared, catalog, core)] == [
        "personal",
        "organization",
        "catalog",
        "core",
    ]
    assert [p.scope for p in (personal, shared, catalog, core)] == [
        "personal",
        "organization",
        "builtin",
        "builtin",
    ]
    assert core.is_core
    assert not catalog.is_core


@pytest.mark.django_db
def test_the_database_refuses_an_origin_that_contradicts_the_scope():
    plugin = Plugin.objects.create(name="C", slug=f"c-{uuid.uuid4().hex[:6]}")
    with transaction.atomic(), pytest.raises(IntegrityError):
        Plugin.objects.filter(id=plugin.id).update(origin="personal")
