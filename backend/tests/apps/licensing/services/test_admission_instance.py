"""Windows licensing on instance runners: each workspace's organization licenses it."""

from __future__ import annotations

import pytest

from apps.licensing.models import WindowsLicensePolicy
from apps.licensing.repositories import WindowsWorkspaceLicenseRepository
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
