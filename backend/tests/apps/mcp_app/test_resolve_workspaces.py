"""Workspace references resolve to the caller's own and shared workspaces."""

from __future__ import annotations

import pytest

from apps.accounts.models import User
from apps.mcp_app import resolve
from apps.mcp_app.errors import ToolError
from apps.runners.models.workspaces import Workspace
from common.workspace_lifecycle import WorkspaceStatus
from common.workspace_sharing import WorkspaceAccess, WorkspaceSharing
from tests.apps.mcp_app.conftest import World, _build_world
from tests.apps.runners.factories import create_member, create_workspace

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(db) -> World:
    return _build_world()


def colleague(world: World, name: str = "Ada Lovelace") -> User:
    """Another member of the world's organization, with a display name."""
    first, last = name.split(" ")
    member = create_member(world.org)
    User.objects.filter(id=member.id).update(first_name=first, last_name=last)
    member.refresh_from_db()
    return member


def share(workspace: Workspace, sharing: WorkspaceSharing) -> None:
    Workspace.objects.filter(id=workspace.id).update(sharing=sharing)


def test_lists_own_and_shared_workspaces_with_owner_and_access(world):
    ada = colleague(world)
    shared = create_workspace(
        runner=world.runner,
        created_by=ada,
        name="ada-docs",
        status=WorkspaceStatus.RUNNING,
    )
    private = create_workspace(runner=world.runner, created_by=ada, name="ada-own")
    gone = create_workspace(
        runner=world.runner,
        created_by=ada,
        name="ada-gone",
        status=WorkspaceStatus.DELETED,
    )
    for workspace in (shared, gone):
        share(workspace, WorkspaceSharing.USE)

    listed = {w.name: w for w in resolve.list_workspaces(world.ctx())}

    assert set(listed) == {"billing-api", "ada-docs"}
    assert private.name not in listed
    mine, theirs = listed["billing-api"], listed["ada-docs"]
    assert (mine.access, mine.sharing) == (
        WorkspaceAccess.OWNER,
        WorkspaceSharing.PRIVATE,
    )
    assert (theirs.access, theirs.sharing, theirs.owner) == (
        WorkspaceAccess.USE,
        WorkspaceSharing.USE,
        "Ada Lovelace",
    )
    # Ada sees the world's workspace only once it is shared with her.
    assert {w.name for w in resolve.list_workspaces(world.ctx(user=ada))} == {
        "ada-docs",
        "ada-own",
    }
    share(world.workspace, WorkspaceSharing.PREVIEWS)
    hers = {w.name: w for w in resolve.list_workspaces(world.ctx(user=ada))}
    assert hers["billing-api"].access == WorkspaceAccess.PREVIEWS


@pytest.mark.parametrize(
    ("sharing", "required", "message"),
    [
        (
            WorkspaceSharing.PREVIEWS,
            WorkspaceAccess.USE,
            (
                "for previews only; this needs use (chats, Git, desktop, "
                "terminal and files)."
            ),
        ),
        (
            WorkspaceSharing.USE,
            WorkspaceAccess.MANAGE,
            (
                "for use (chats, Git, desktop, terminal and files) only; this "
                "needs management (start, stop, edit and delete)."
            ),
        ),
        (
            WorkspaceSharing.MANAGE,
            WorkspaceAccess.OWNER,
            (
                "for management (start, stop, edit and delete) only; this needs "
                "its owner."
            ),
        ),
    ],
)
def test_too_little_access_names_the_owner_and_what_is_missing(
    world, sharing, required, message
):
    member = colleague(world, "Grace Hopper")
    share(world.workspace, sharing)
    ctx = world.ctx(user=member)

    with pytest.raises(ToolError) as refused:
        resolve.workspace(ctx, "billing-api", access=required)

    owner = resolve.workspace(ctx, "billing-api", access=WorkspaceAccess.PREVIEWS)
    assert str(refused.value) == (
        f"Workspace 'billing-api' belongs to {owner.owner}, who shares it with "
        f"you {message}"
    )


def test_enough_access_resolves_by_id_or_name(world):
    member = colleague(world)
    share(world.workspace, WorkspaceSharing.MANAGE)
    ctx = world.ctx(user=member)

    by_name = resolve.workspace(ctx, "BILLING-api", access=WorkspaceAccess.MANAGE)
    by_id = resolve.workspace(ctx, str(world.workspace.id), access=WorkspaceAccess.USE)

    assert by_name.id == by_id.id == world.workspace.id
    assert by_name.access == WorkspaceAccess.MANAGE
    # The owner reaches everything in their own workspace.
    assert (
        resolve.workspace(world.ctx(), "billing-api", access=WorkspaceAccess.OWNER).id
        == world.workspace.id
    )


def test_private_workspaces_of_others_are_unknown(world):
    member = colleague(world)

    with pytest.raises(ToolError, match="No workspace 'billing-api' found"):
        resolve.workspace(
            world.ctx(user=member), "billing-api", access=WorkspaceAccess.PREVIEWS
        )
