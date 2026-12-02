"""Shared fixtures for the harness app tests."""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from django.contrib.auth import get_user_model

from apps.harness.models.provider_accounts import ProviderConnection
from apps.harness.models.sessions import HarnessSession
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.tests.fakes import FakeAccessor
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.runners.tests.factories import create_workspace

# Allow sync ORM calls from async test functions (Django safety check).
os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"


@pytest.fixture
def organization(db) -> Organization:
    """Default organization for harness fixtures."""
    return Organization.objects.create(
        name=f"Harness Org {uuid.uuid4().hex[:6]}",
        slug=f"harness-org-{uuid.uuid4().hex[:10]}",
    )


@pytest.fixture
def provider_account_user(organization: Organization) -> Any:
    """An active administrator for provider-account and catalog tests."""
    from django.contrib.auth import get_user_model

    from apps.organizations.models import Membership, MembershipRole

    admin = get_user_model().objects.create_user(
        email=f"provider-admin-{uuid.uuid4().hex[:8]}@example.com", password="secret"
    )
    Membership.objects.create(
        user=admin, organization=organization, role=MembershipRole.ADMIN
    )
    return admin


@pytest.fixture
def provider_account_factory(
    organization: Organization,
    provider_account_user: Any,
) -> Callable[..., ProviderConnection]:
    """Create shared provider accounts through the current admin-owned API."""
    from apps.harness.provider_accounts.service import ProviderAccountService

    service = ProviderAccountService()

    def create(provider: str = "openrouter", **payload: Any) -> ProviderConnection:
        defaults = {"api_key": "sk-test"} if provider == "openrouter" else {}
        return service.save_account(
            organization_id=organization.id,
            user=provider_account_user,
            provider=provider,
            payload={**defaults, **payload, "shared": True},
        )

    return create


@pytest.fixture
def fake_accessor() -> FakeAccessor:
    """Default fake accessor with one text file."""
    return FakeAccessor(files={"/workspace/a.txt": b"hello\nworld\n"})


@pytest.fixture
def harness_workspace(db, organization):
    """A running runners.Workspace for harness persistence tests."""
    import uuid as _uuid

    from django.contrib.auth import get_user_model

    from apps.runners.enums import RunnerStatus
    from apps.runners.models.runners import Runner
    from common.utils import hash_token
    from common.workspace_lifecycle import WorkspaceStatus

    user_model = get_user_model()
    user = user_model.objects.create_user(
        email=f"harness-{_uuid.uuid4().hex[:8]}@example.com",
        password="secret",
    )
    from apps.organizations.models import Membership, MembershipRole

    Membership.objects.create(
        user=user, organization=organization, role=MembershipRole.MEMBER
    )
    runner = Runner.objects.create(
        name="harness-runner",
        api_token_hash=hash_token(f"harness-{_uuid.uuid4().hex}"),
        status=RunnerStatus.ONLINE,
        sid=f"harness-sid-{_uuid.uuid4().hex[:8]}",
        organization=organization,
    )
    return create_workspace(
        runner=runner,
        name="Harness Workspace",
        status=WorkspaceStatus.RUNNING,
        created_by=user,
    )


@pytest.fixture
def harness_session(harness_workspace) -> HarnessSession:
    """A persisted session for tools that read or write session state."""
    return HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
        title="Harness Session",
    )


@pytest.fixture
def org_members(db):
    """An org with a member owner and an admin, plus a non-member outsider."""
    user_model = get_user_model()
    org = Organization.objects.create(
        name=f"ComputerUse {uuid.uuid4().hex[:6]}",
        slug=f"computer-use-{uuid.uuid4().hex[:10]}",
    )
    owner = user_model.objects.create_user(
        email=f"as-owner-{uuid.uuid4().hex[:6]}@example.com", password="secret"
    )
    admin = user_model.objects.create_user(
        email=f"as-admin-{uuid.uuid4().hex[:6]}@example.com", password="secret"
    )
    outsider = user_model.objects.create_user(
        email=f"as-out-{uuid.uuid4().hex[:6]}@example.com", password="secret"
    )
    Membership.objects.create(user=owner, organization=org, role=MembershipRole.MEMBER)
    Membership.objects.create(user=admin, organization=org, role=MembershipRole.ADMIN)
    return {"org": org, "owner": owner, "admin": admin, "outsider": outsider}
