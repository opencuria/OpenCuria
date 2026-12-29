"""Fixtures of the web previews: an owner, a workspace and its web app."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from django.test import Client

from apps.organizations.models import Organization
from apps.runners.models.workspaces import Workspace, WorkspaceProcess
from apps.runners.services.composition import get_runner_service
from common.tickets import EntryGrant
from common.workspace_lifecycle import WorkspaceStatus
from common.workspace_sharing import WorkspaceSharing
from tests.apps.accounts.factories import login_grant
from tests.apps.gateway.upstream_fixtures import workspace_process
from tests.apps.runners.factories import (
    api_client,
    create_member,
    create_org,
    create_runner,
    create_workspace,
)

__all__ = ["workspace_process"]

PUBLIC_URL = "https://oc.test"
PREVIEW_DOMAIN = "preview.oc.test"


@dataclass
class PreviewWorld:
    """An owner's workspace with a persistent web app and its preview."""

    org: Organization
    owner: Any
    stranger: Any
    workspace: Workspace
    web: WorkspaceProcess
    #: A login session of the owner and of the stranger, by user ID.
    grants: dict[int, EntryGrant] = field(default_factory=dict[int, EntryGrant])

    def grant(self, user: Any = None) -> EntryGrant:
        """The login of *user* (default: the owner) that tickets and cookies name."""
        return self.grants[(user or self.owner).id]

    @property
    def key(self) -> str:
        return self.web.preview_key or ""

    @property
    def host(self) -> str:
        return f"{self.key}.{PREVIEW_DOMAIN}"

    def client(self, user: Any = None, permissions: Any = None) -> Client:
        return api_client(user or self.owner, self.org, permissions)


def build_preview_world() -> PreviewWorld:
    """Create the world; previews must be configured (see ``previews_on``)."""
    org = create_org("previews")
    owner = create_member(org)
    stranger = create_member(org)
    runner = create_runner(org)
    workspace = create_workspace(
        runner=runner, created_by=owner, status=WorkspaceStatus.RUNNING
    )
    web = WorkspaceProcess.objects.create(
        workspace=workspace, name="web", command="npm run dev", kind="persistent"
    )
    web = get_runner_service().previews.ensure(web)
    grants = {user.id: login_grant(user) for user in (owner, stranger)}
    return PreviewWorld(org, owner, stranger, workspace, web, grants)


def share(world: PreviewWorld, sharing: WorkspaceSharing) -> None:
    """Share the world's workspace with the organization's members."""
    Workspace.objects.filter(id=world.workspace.id).update(sharing=sharing)


@pytest.fixture(autouse=True)
def previews_on(settings):
    """Previews on a domain of the web app's host (the "one domain" mode)."""
    settings.PUBLIC_URL = PUBLIC_URL
    settings.PREVIEW_DOMAIN = PREVIEW_DOMAIN
    settings.PREVIEW_PORTS = ""


@pytest.fixture
def preview_world(db) -> PreviewWorld:
    return build_preview_world()
