"""Tests for the deployment bootstrap management command."""

from __future__ import annotations

from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from apps.accounts.models import User
from apps.credentials.models import CredentialService, OrgCredentialServiceActivation
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.runners.models.images import (
    ImageBuildJob,
    ImageDefinition,
    ImageInstance,
)
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import (
    LifecycleCommand,
    Task,
)
from common.utils import hash_token


def _bootstrap(*, email: str, org: str, runner: str, token: str, **kwargs) -> None:
    call_command(
        "bootstrap_deployment",
        "--admin-email",
        email,
        "--admin-password",
        "admin",
        "--organization-name",
        org,
        "--runner-name",
        runner,
        "--runner-token",
        token,
        **kwargs,
    )


def _assert_no_images() -> None:
    """Installation seeds no org recipe and requests no build.

    Only the global recipe templates from migrations remain; they stay unbuilt.
    """
    assert not ImageDefinition.objects.filter(organization__isnull=False).exists()
    assert ImageBuildJob.objects.count() == 0
    assert ImageInstance.objects.count() == 0
    assert Task.objects.count() == 0
    assert LifecycleCommand.objects.count() == 0


def test_bootstrap_creates_admin_org_and_runner_without_images(db) -> None:
    """Fresh bootstrap creates the control-plane records only.

    The runner is an instance runner: it serves every organization.
    """
    out = StringIO()
    services_before = set(CredentialService.objects.values_list("id", flat=True))

    _bootstrap(
        email="local-admin@example.com",
        org="Local Dev",
        runner="local-runner",
        token="runner-secret",
        stdout=out,
    )

    user = User.objects.get(email="local-admin@example.com")
    org = Organization.objects.get(slug="local-dev")
    runner = Runner.objects.get(name="local-runner", organization__isnull=True)
    membership = Membership.objects.get(user=user, organization=org)

    assert user.is_superuser is True
    assert membership.role == MembershipRole.ADMIN
    assert runner.api_token_hash == hash_token("runner-secret")
    # Global services come from migrations; the new org gets them activated.
    assert set(CredentialService.objects.values_list("id", flat=True)) == (
        services_before
    )
    assert OrgCredentialServiceActivation.objects.filter(
        organization=org, credential_service__slug="github"
    ).exists()
    _assert_no_images()
    assert "Deployment bootstrap complete" in out.getvalue()


def test_bootstrap_is_idempotent(db) -> None:
    """Running bootstrap twice should not create duplicate records."""
    _bootstrap(
        email="repeat@example.com",
        org="Repeat Org",
        runner="repeat-runner",
        token="runner-secret",
    )
    org = Organization.objects.get(slug="repeat-org")
    OrgCredentialServiceActivation.objects.filter(
        organization=org, credential_service__slug="github"
    ).delete()
    _bootstrap(
        email="repeat@example.com",
        org="Repeat Org",
        runner="repeat-runner",
        token="new-token",
    )

    runner = Runner.objects.get(name="repeat-runner", organization__isnull=True)

    assert Organization.objects.count() == 1
    assert Runner.objects.count() == 1
    assert runner.api_token_hash == hash_token("new-token")
    # Re-running keeps services the admin deactivated switched off.
    assert not OrgCredentialServiceActivation.objects.filter(
        organization=org, credential_service__slug="github"
    ).exists()
    _assert_no_images()


def test_bootstrap_without_runner_creates_admin_and_org_only(db) -> None:
    """``--no-runner`` prepares a control plane whose runners register later."""
    out = StringIO()
    call_command(
        "bootstrap_deployment",
        "--admin-email",
        "server-admin@example.com",
        "--admin-password",
        "admin",
        "--organization-name",
        "Server Org",
        "--no-runner",
        stdout=out,
    )

    user = User.objects.get(email="server-admin@example.com")
    org = Organization.objects.get(slug="server-org")

    assert user.check_password("admin")
    assert Membership.objects.get(user=user, organization=org).role == (
        MembershipRole.ADMIN
    )
    assert Runner.objects.count() == 0
    assert "runner=-" in out.getvalue()
    _assert_no_images()


def test_bootstrap_requires_runner_token(db) -> None:
    """A blank runner token fails before any record is written."""
    with pytest.raises(CommandError, match="--runner-token is required"):
        _bootstrap(
            email="blank@example.com",
            org="Blank Org",
            runner="blank-runner",
            token="  ",
        )
    assert Runner.objects.count() == 0


def test_bootstrap_reads_secrets_from_environment(db, monkeypatch) -> None:
    """install.sh passes secrets as variables so they never appear in ``ps``."""
    monkeypatch.setenv("OPENCURIA_ADMIN_PASSWORD", "env-password")
    monkeypatch.setenv("OPENCURIA_RUNNER_TOKEN", "env-runner-token")

    call_command("bootstrap_deployment", "--admin-email", "env@example.com")

    user = User.objects.get(email="env@example.com")
    assert user.check_password("env-password")
    assert Runner.objects.get(name="local").api_token_hash == hash_token(
        "env-runner-token"
    )


def test_bootstrap_requires_password_for_new_admin_only(db, monkeypatch) -> None:
    """A new admin never gets a blank password; reruns keep the existing one."""
    monkeypatch.delenv("OPENCURIA_ADMIN_PASSWORD", raising=False)
    with pytest.raises(CommandError, match="--admin-password is required"):
        call_command(
            "bootstrap_deployment", "--admin-email", "new@example.com", "--no-runner"
        )
    assert not User.objects.filter(email="new@example.com").exists()

    _bootstrap(email="kept@example.com", org="Kept", runner="r", token="runner-secret")
    call_command(
        "bootstrap_deployment", "--admin-email", "kept@example.com", "--no-runner"
    )
    assert User.objects.get(email="kept@example.com").check_password("admin")
