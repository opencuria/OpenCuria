"""Permission requests and allowlist grants: labels and unique grants per scope."""

from __future__ import annotations

import uuid

import pytest
from django.db import IntegrityError, transaction

from apps.harness.permissions.models import (
    PermissionAllowlist,
    PermissionRemember,
    PermissionRequest,
    PermissionRequestStatus,
)

pytestmark = pytest.mark.django_db


def test_a_request_waits_for_a_one_time_answer():
    request = PermissionRequest.objects.create(
        organization_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        tool="shell",
        pattern="ls *",
    )
    assert (request.status, request.remember) == (
        PermissionRequestStatus.PENDING,
        PermissionRemember.ONCE,
    )
    assert str(request) == "PermissionRequest(shell:ls *=pending)"


def test_a_grant_exists_once_per_organization_workspace_tool_and_pattern():
    org, workspace = uuid.uuid4(), uuid.uuid4()
    grant = PermissionAllowlist.objects.create(
        organization_id=org, workspace_id=workspace, tool="shell", pattern="git *"
    )
    assert str(grant) == "Allowlist(shell:git *)"
    PermissionAllowlist.objects.create(
        organization_id=org, workspace_id=uuid.uuid4(), tool="shell", pattern="git *"
    )
    with transaction.atomic(), pytest.raises(IntegrityError):
        PermissionAllowlist.objects.create(
            organization_id=org, workspace_id=workspace, tool="shell", pattern="git *"
        )
