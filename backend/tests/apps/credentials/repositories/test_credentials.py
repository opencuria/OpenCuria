"""Tests for the persistence of credential services, credentials and activations."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest

from apps.accounts.models import User
from apps.credentials.enums import CredentialType
from apps.credentials.models import Credential, CredentialService
from apps.credentials.repositories.credentials import (
    CredentialMaterial,
    CredentialRepository,
    CredentialServiceRepository,
    OrgCredentialServiceActivationRepository,
)
from apps.organizations.models import Organization
from apps.runners.models.workspaces import Workspace
from tests.apps.accounts.factories import create_user
from tests.apps.runners.factories import create_runner, create_workspace

pytestmark = pytest.mark.django_db


@dataclass
class World:
    """Two organizations, two users and a service of every visibility."""

    org: Organization
    other_org: Organization
    user: User
    other_user: User
    global_env: CredentialService
    org_env: CredentialService
    foreign_env: CredentialService
    personal_env: CredentialService
    oauth: CredentialService
    internal: CredentialService


def _service(
    slug: str, kind: str = CredentialType.ENV, **scope: object
) -> CredentialService:
    return CredentialService.objects.create(
        name=slug.title(), slug=slug, credential_type=kind, **scope
    )


@pytest.fixture
def world() -> World:
    org = Organization.objects.create(name="Org", slug="repo-org")
    other_org = Organization.objects.create(name="Other", slug="repo-other")
    user = create_user("repo-user@example.com")
    return World(
        org=org,
        other_org=other_org,
        user=user,
        other_user=create_user("repo-other@example.com"),
        global_env=_service("repo-global"),
        org_env=_service("repo-org-env", organization=org),
        foreign_env=_service("repo-foreign", organization=other_org),
        personal_env=_service("repo-personal", owner=user),
        oauth=_service("repo-oauth", CredentialType.MCP_OAUTH),
        internal=_service(
            "provider-account-openrouter",
            CredentialType.PROVIDER_SECRET,
            organization=org,
        ),
    )


def _credential(service: CredentialService, **owner: object) -> Credential:
    return Credential.objects.create(
        service=service, name=service.slug, encrypted_value="cipher", **owner
    )


def _workspace(world: World) -> Workspace:
    return create_workspace(
        runner=create_runner(world.org), name="ws", created_by=world.user
    )


def test_services_visible_in_an_organization(world: World) -> None:
    """Global and own-org services; personal ones only for their owner."""
    shared = set(CredentialServiceRepository.list_visible_to_org(world.org.id))
    with_personal = set(
        CredentialServiceRepository.list_visible_to_org(world.org.id, world.user.id)
    )

    assert {world.global_env, world.org_env, world.oauth} <= shared
    assert world.foreign_env not in shared
    assert world.personal_env not in shared
    assert world.internal not in with_personal
    assert with_personal - shared == {world.personal_env}
    assert (
        CredentialServiceRepository.get_visible_by_id(
            world.foreign_env.id, world.org.id
        )
        is None
    )


def test_internal_provider_services_are_never_listed_or_fetched(world: World) -> None:
    """Provider secret services stay server-side."""
    assert world.internal not in set(CredentialServiceRepository.list_all())
    assert CredentialServiceRepository.get_by_id(world.internal.id) is None
    assert CredentialServiceRepository.get_by_id(world.global_env.id) == (
        world.global_env
    )
    assert (
        CredentialServiceRepository.get_org_by_slug(
            "provider-account-openrouter", world.org.id
        )
        is None
    )


def test_slug_lookups_are_per_scope(world: World) -> None:
    """Global, organization and personal slugs are looked up separately."""
    assert CredentialServiceRepository.get_global_by_slug("repo-global") == (
        world.global_env
    )
    assert CredentialServiceRepository.get_global_by_slug("repo-org-env") is None
    assert CredentialServiceRepository.get_org_by_slug(
        "repo-org-env", world.org.id
    ) == (world.org_env)
    assert (
        CredentialServiceRepository.get_org_by_slug("repo-org-env", world.other_org.id)
        is None
    )
    assert (
        CredentialServiceRepository.get_personal_by_slug("repo-personal", world.user.id)
        == world.personal_env
    )
    assert (
        CredentialServiceRepository.get_personal_by_slug(
            "repo-personal", world.other_user.id
        )
        is None
    )


def test_credentials_of_a_member_in_an_organization(world: World) -> None:
    """Own and org credentials of services visible there; nothing else."""
    own = _credential(world.global_env, user=world.user)
    org_owned = _credential(world.org_env, organization=world.org)
    _credential(world.global_env, user=world.other_user)
    _credential(world.global_env, organization=world.other_org)
    _credential(world.foreign_env, user=world.user)
    _credential(world.internal, organization=world.org)

    listed = set(CredentialRepository.list_for_user_in_org(world.user.id, world.org.id))

    assert listed == {own, org_owned}


def test_attachment_reads_skip_internal_secrets(world: World) -> None:
    """Workspace id lists never include provider secrets."""
    workspace = _workspace(world)
    env = _credential(world.global_env, user=world.user)
    oauth = _credential(world.oauth, user=world.user)
    internal = _credential(world.internal, organization=world.org)
    workspace.credentials.add(env, oauth, internal)
    empty = create_workspace(
        runner=workspace.runner, name="empty", created_by=world.user
    )

    ids = CredentialRepository.ids_for_workspaces([workspace.id, empty.id])

    assert sorted(ids[workspace.id]) == sorted([env.id, oauth.id])
    assert ids[empty.id] == []
    assert CredentialRepository.ids_for_workspaces([]) == {}
    assert CredentialRepository.material_ids_for_workspace(workspace.id) == {env.id}
    assert set(CredentialRepository.list_for_workspace(workspace.id)) == {env, oauth}
    assert set(
        CredentialRepository.list_for_workspace(workspace.id, include_internal=True)
    ) == {env, oauth, internal}


def test_internal_secrets_are_invisible_to_ordinary_reads_and_deletes(
    world: World,
) -> None:
    """get, list and delete treat provider secrets as missing."""
    internal = _credential(world.internal, organization=world.org)
    env = _credential(world.org_env, organization=world.org)

    assert CredentialRepository.get_by_id(internal.id) is None
    assert CredentialRepository.list_by_ids([internal.id, env.id]) == [env]
    assert CredentialRepository.get_many_by_ids(
        [internal.id, env.id], org_id=world.org.id, user_id=world.user.id
    ) == [env]
    assert CredentialRepository.delete(internal.id) == 0
    assert Credential.objects.filter(id=internal.id).exists()
    assert CredentialRepository.get_many_internal_provider_secrets(
        [internal.id, env.id]
    ) == [internal]
    assert CredentialRepository.delete(env.id) == 1


def test_get_many_by_ids_is_scoped_to_the_member(world: World) -> None:
    """Untrusted ids resolve only to the org's and the member's credentials."""
    own = _credential(world.global_env, user=world.user)
    foreign = _credential(world.global_env, user=world.other_user)
    other_org = _credential(world.global_env, organization=world.other_org)

    found = CredentialRepository.get_many_by_ids(
        [own.id, foreign.id, other_org.id, uuid.uuid4()],
        org_id=world.org.id,
        user_id=world.user.id,
    )

    assert found == [own]


def test_created_credentials_record_their_owner_and_creator(world: World) -> None:
    """Personal credentials are created by their owner; org ones by an admin."""
    material = CredentialMaterial(
        service=world.global_env, name="Key", encrypted_value="c", public_key="ssh-ed"
    )

    personal = CredentialRepository.create_personal(world.user, material)
    org_owned = CredentialRepository.create_org(
        world.org.id, material, created_by=world.other_user
    )

    assert (personal.user_id, personal.created_by_id, personal.public_key) == (
        world.user.id,
        world.user.id,
        "ssh-ed",
    )
    assert (org_owned.organization_id, org_owned.created_by_id) == (
        world.org.id,
        world.other_user.id,
    )
    # The service row is passed as is, never deep-copied with its relations.
    assert personal.service is world.global_env
    assert org_owned.service is world.global_env


def test_update_changes_only_the_given_fields(world: World) -> None:
    """None keeps a field."""
    credential = _credential(world.global_env, user=world.user)

    CredentialRepository.update(credential, name="Renamed")
    credential.refresh_from_db()
    assert (credential.name, credential.encrypted_value) == ("Renamed", "cipher")

    CredentialRepository.update(credential, encrypted_value="new")
    credential.refresh_from_db()
    assert (credential.name, credential.encrypted_value) == ("Renamed", "new")


def test_activations_are_idempotent_and_per_organization(world: World) -> None:
    """ensure_activated ignores duplicates; deactivate removes one row."""
    repo = OrgCredentialServiceActivationRepository
    repo.ensure_activated(world.org.id, [])
    assert repo.activated_service_ids(world.org.id) == set()

    repo.ensure_activated(world.org.id, [world.org_env.id, world.global_env.id])
    repo.ensure_activated(world.org.id, [world.org_env.id])
    assert repo.activated_service_ids(world.org.id) == {
        world.org_env.id,
        world.global_env.id,
    }
    assert repo.activated_service_ids(world.other_org.id) == set()

    repo.deactivate(world.org.id, world.org_env.id)
    assert repo.activated_service_ids(world.org.id) == {world.global_env.id}


def test_activate_all_global_activates_global_services_only(world: World) -> None:
    """Organization services of any org stay as they are."""
    OrgCredentialServiceActivationRepository.activate_all_global(world.other_org.id)

    active = OrgCredentialServiceActivationRepository.activated_service_ids(
        world.other_org.id
    )
    assert {world.global_env.id, world.oauth.id} <= active
    assert world.org_env.id not in active
    assert world.foreign_env.id not in active
