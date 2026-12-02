"""Fixtures for the harness REST API tests."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.contrib.auth import get_user_model

from apps.harness.api import common as harness_api
from apps.harness.harness_service import HarnessService
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.service import PermissionService
from apps.harness.tests.fakes import FakeProvider, drop_emit, text_step
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.runners.enums import RunnerStatus
from apps.runners.models.runners import Runner
from apps.runners.tests.factories import create_workspace
from common.utils import hash_token
from common.workspace_lifecycle import WorkspaceStatus


@pytest.fixture
def api_setup(db) -> dict[str, Any]:
    """An org whose two members each own one running workspace on one runner."""
    org = Organization.objects.create(
        name=f"Harness API {uuid.uuid4().hex[:6]}",
        slug=f"harness-api-{uuid.uuid4().hex[:10]}",
    )
    users = {}
    for role in ("owner", "stranger"):
        users[role] = get_user_model().objects.create_user(
            email=f"{role}-{uuid.uuid4().hex[:8]}@example.com", password="secret"
        )
        Membership.objects.create(
            user=users[role], organization=org, role=MembershipRole.MEMBER
        )
    runner = Runner.objects.create(
        name="harness-api-runner",
        api_token_hash=hash_token(f"harness-api-{uuid.uuid4().hex}"),
        status=RunnerStatus.ONLINE,
        sid=f"harness-api-{uuid.uuid4().hex[:8]}",
        organization=org,
    )
    owned, foreign = (
        create_workspace(
            runner=runner,
            name=name,
            status=WorkspaceStatus.RUNNING,
            created_by=users[role],
        )
        for name, role in (("Owned", "owner"), ("Foreign", "stranger"))
    )
    return {
        "org": org,
        "runner": runner,
        "owned": owned,
        "foreign": foreign,
        **users,
    }


@pytest.fixture
def fake_harness_service(monkeypatch):
    """Route API calls through an allow-all service with a fake provider."""
    fake = FakeProvider(final=text_step("api-answer"))
    service = HarnessService(
        permissions=PermissionService(
            evaluator=PermissionEvaluator(global_rules={"*": "allow"})
        ),
        emit=drop_emit,
        provider_factory=lambda _org: fake,
    )
    monkeypatch.setattr(harness_api, "resolve_harness_service", lambda: service)
    return service
