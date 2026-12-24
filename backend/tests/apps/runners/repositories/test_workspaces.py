"""Workspace repository locking, sharing facts and viewer-scoped listings."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.db import connection, transaction
from django.utils import timezone

from apps.organizations.models import Membership
from apps.runners.enums import RunnerStatus
from apps.runners.models.workspaces import Workspace
from apps.runners.repositories.workspaces import WorkspaceRepository
from common.workspace_lifecycle import WorkspaceOperation
from common.workspace_sharing import WorkspaceSharing
from tests.apps.runners.factories import (
    create_member,
    create_org,
    create_user,
    create_workspace,
)


@pytest.mark.django_db(transaction=True)
def test_locked_get_by_id_locks_workspace_with_nullable_related_rows(workspace):
    """Locking the workspace must not try to lock nullable related rows."""
    if not connection.features.has_select_for_update:
        pytest.skip("Row locking is unsupported by this database")

    with transaction.atomic():
        locked = WorkspaceRepository.get_by_id(workspace.id, lock=True)

    assert locked is not None
    assert (locked.runner_id, locked.created_by_id) == (
        workspace.runner_id,
        workspace.created_by_id,
    )


@pytest.mark.django_db
def test_sharing_facts_name_the_owner_and_level_within_the_organization(
    workspace, organization
):
    owner = create_member(organization, workspace.created_by)
    member = create_member(organization)
    assert WorkspaceRepository.sharing_facts(
        workspace.id, organization_id=organization.id, member_id=owner.id
    ) == (owner.id, WorkspaceSharing.PRIVATE)
    WorkspaceRepository.set_sharing(workspace, WorkspaceSharing.USE)
    assert WorkspaceRepository.sharing_facts(
        workspace.id, organization_id=organization.id, member_id=member.id
    ) == (owner.id, WorkspaceSharing.USE)


@pytest.mark.django_db
def test_sharing_facts_of_other_organizations_or_unknown_workspaces_are_none(
    workspace, organization
):
    owner = create_member(organization, workspace.created_by)
    other = create_org()
    create_member(other, owner)
    for workspace_id, organization_id in (
        (workspace.id, other.id),
        (uuid.uuid4(), organization.id),
    ):
        assert (
            WorkspaceRepository.sharing_facts(
                workspace_id, organization_id=organization_id, member_id=owner.id
            )
            is None
        )


@pytest.mark.django_db
def test_sharing_facts_are_for_active_members_only(workspace, organization):
    def facts(user):
        return WorkspaceRepository.sharing_facts(
            workspace.id, organization_id=organization.id, member_id=user.id
        )

    # Active in another organization, or a member whose account is disabled.
    assert facts(create_member(create_org())) is None
    disabled = create_member(organization, create_user(is_active=False))
    assert facts(disabled) is None
    member = create_member(organization)
    assert facts(member) is not None
    Membership.objects.filter(user=member).delete()
    assert facts(member) is None


@pytest.mark.django_db
def test_set_sharing_stores_only_the_level_and_the_update_time(workspace):
    stale = Workspace.objects.get(id=workspace.id)
    Workspace.objects.filter(id=workspace.id).update(name="Renamed elsewhere")
    before = stale.updated_at

    stored = WorkspaceRepository.set_sharing(stale, WorkspaceSharing.MANAGE)

    fresh = Workspace.objects.get(id=workspace.id)
    assert stored is stale
    assert (fresh.sharing, fresh.name) == (
        WorkspaceSharing.MANAGE,
        "Renamed elsewhere",
    )
    assert fresh.updated_at >= before


@pytest.mark.django_db
def test_viewers_list_their_own_and_every_shared_workspace(runner, user):
    other = create_user("other")
    own = create_workspace(runner=runner, created_by=user)
    hidden = create_workspace(runner=runner, created_by=other)
    shared = [
        create_workspace(runner=runner, created_by=other, sharing=sharing)
        for sharing in (
            WorkspaceSharing.PREVIEWS,
            WorkspaceSharing.USE,
            WorkspaceSharing.MANAGE,
        )
    ]

    listed = WorkspaceRepository.list_for_scope(
        organization_id=runner.organization_id, visible_to=user
    )

    assert [row.id for row in listed] == [row.id for row in reversed([own, *shared])]
    assert hidden.id not in {row.id for row in listed}
    everything = WorkspaceRepository.list_for_scope(
        organization_id=runner.organization_id
    )
    assert hidden.id in {row.id for row in everything}


@pytest.mark.django_db
def test_an_automatic_stop_is_claimed_only_while_its_reasons_hold(
    workspace, organization
):
    """What changed since the workspace was picked for a stop keeps it running."""

    def claim(workspace_id=workspace.id, *, timeout=30, busy=False):
        return WorkspaceRepository.claim_auto_stop(
            workspace_id,
            idle_before=timezone.now() + timedelta(minutes=1),
            expected_timeout_minutes=timeout,
            has_busy_agent=lambda _workspace_id: busy,
        )

    organization.workspace_auto_stop_timeout_minutes = 30
    organization.save()
    assert claim(uuid.uuid4()) is None, "deleted meanwhile"
    assert claim(timeout=60) is None, "the timeout was changed"
    assert claim(busy=True) is None, "an agent started"
    workspace.runner.status = RunnerStatus.OFFLINE
    workspace.runner.save()
    assert claim() is None, "the runner left"
    workspace.runner.status = RunnerStatus.ONLINE
    workspace.runner.save()

    claimed = claim()

    assert claimed is not None
    assert claimed.active_operation == WorkspaceOperation.STOPPING
    assert claim() is None, "claimed once"
