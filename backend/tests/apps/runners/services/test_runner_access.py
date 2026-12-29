"""Who sees, uses and manages organization and instance runners."""

from __future__ import annotations

import pytest

from apps.organizations.models import MembershipRole
from apps.runners.services.runner_access import RunnerAccess
from common.exceptions import AuthenticationError, NotFoundError
from tests.apps.runners.factories import (
    create_member,
    create_org,
    create_runner,
    create_user,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin(organization):
    return create_member(organization, role=MembershipRole.ADMIN)


@pytest.fixture
def member(organization):
    return create_member(organization)


@pytest.fixture
def instance_admin(organization):
    """A superuser who is a plain member of the organization."""
    return create_member(organization, create_user("root", is_superuser=True))


def test_members_see_their_organizations_and_the_instance_runners(
    runner, member, organization
):
    instance_runner = create_runner(instance=True)
    foreign = create_runner(create_org())

    assert RunnerAccess.visible(member, organization.id, runner.id) == runner
    assert RunnerAccess.visible(member, organization.id, instance_runner.id) == (
        instance_runner
    )
    with pytest.raises(NotFoundError):
        RunnerAccess.visible(member, organization.id, foreign.id)
    with pytest.raises(NotFoundError):
        RunnerAccess.visible(create_user(), organization.id, runner.id)


def test_org_admins_manage_only_their_organizations_runners(
    runner, admin, member, organization
):
    instance_runner = create_runner(instance=True)

    assert RunnerAccess.managed(admin, organization.id, runner.id) == runner
    with pytest.raises(AuthenticationError, match="instance admin"):
        RunnerAccess.managed(admin, organization.id, instance_runner.id)
    with pytest.raises(AuthenticationError, match="admin of this organization"):
        RunnerAccess.managed(member, organization.id, runner.id)


def test_instance_admins_manage_only_the_instance_runners(
    runner, instance_admin, organization
):
    instance_runner = create_runner(instance=True)

    assert RunnerAccess.can_manage(instance_admin, organization.id, instance_runner)
    assert not RunnerAccess.can_manage(instance_admin, organization.id, runner)
    assert RunnerAccess.sees_every_workspace(
        instance_admin, organization.id, instance_runner
    )


def test_lists_name_whoever_manages_each_runner(
    runner, admin, member, instance_admin, organization
):
    shared, foreign = create_runner(instance=True), create_runner(create_org())
    runners = [runner, shared, foreign]
    managed = {
        user: RunnerAccess.managed_among(user, organization.id, runners)
        for user in (admin, member, instance_admin)
    }
    assert managed == {admin: {runner.id}, member: set(), instance_admin: {shared.id}}
    assert RunnerAccess.managers(runner) == [str(admin.pk)]
    assert RunnerAccess.managers(shared) == [str(instance_admin.pk)]
    assert RunnerAccess.managers(foreign) == []


def test_deactivated_superusers_manage_nothing(organization):
    root = create_member(
        organization, create_user("root", is_superuser=True, is_active=False)
    )

    assert not RunnerAccess.can_manage(
        root, organization.id, create_runner(instance=True)
    )
