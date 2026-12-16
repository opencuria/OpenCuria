"""Windows licensing on instance runners: each workspace's organization licenses it."""

from __future__ import annotations

import pytest

from apps.licensing.models import WindowsLicensePolicy
from apps.licensing.repositories import WindowsWorkspaceLicenseRepository
from apps.organizations.models import MembershipRole
from common.exceptions import ConflictError
from tests.apps.licensing.factories import create, make_user
from tests.apps.runners.factories import create_member, create_org, create_runner

pytestmark = pytest.mark.django_db


def test_every_organization_counts_only_its_workspaces_on_an_instance_runner(
    organization, member
):
    instance_runner = create_runner(instance=True, qemu_max_vcpus=64)
    other = create_org()
    colleague = create_member(other, make_user("other-member"))
    for owner in (organization, other):
        WindowsLicensePolicy.objects.update_or_create(
            organization=owner, defaults={"mode": "unlicensed", "max_running": 1}
        )

    ours = create(instance_runner, member, organization=organization)
    theirs = create(instance_runner, colleague, organization=other)

    assert (ours.organization_id, theirs.organization_id) == (organization.id, other.id)
    for owner in (organization, other):
        assert (
            WindowsWorkspaceLicenseRepository.count_running(
                owner.id, exclude_workspace_id=None
            )
            == 1
        )
    with pytest.raises(ConflictError) as error:
        create(instance_runner, member, organization=organization)
    assert error.value.code == "windows_running_limit"


def test_each_organization_licenses_and_activates_its_users_on_an_instance_runner(
    organization, admin, member, licenses, admission
):
    instance_runner = create_runner(instance=True, qemu_max_vcpus=64)
    other = create_org()
    other_admin = create_member(
        other, make_user("other-admin"), role=MembershipRole.ADMIN
    )
    colleague = create_member(other, make_user("other-member"))
    workspaces = []
    for owner, owner_admin, user, kms_host in (
        (organization, admin, member, "kms.ours.example"),
        (other, other_admin, colleague, "kms.theirs.example"),
    ):
        licenses.update_policy(
            org_id=owner.id,
            user=owner_admin,
            changes={"mode": "per_user", "kms_host": kms_host, "user_license_seats": 1},
        )
        licenses.grant_user(org_id=owner.id, user=owner_admin, user_id=user.id)
        workspaces.append(create(instance_runner, user, organization=owner))

    assert [admission.activation_payload(workspace) for workspace in workspaces] == [
        {"mode": "kms", "kms_host": "kms.ours.example"},
        {"mode": "kms", "kms_host": "kms.theirs.example"},
    ]
    # A member of both organizations holds only the license of the first.
    create_member(other, member)
    with pytest.raises(ConflictError) as error:
        create(instance_runner, member, organization=other)
    assert error.value.code == "windows_user_not_licensed"
