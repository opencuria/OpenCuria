"""Workspace sharing levels, the access they grant and who hears about chats."""

from __future__ import annotations

import pytest

from common.workspace_sharing import (
    WorkspaceAccess,
    WorkspaceSharing,
    access_level,
    chat_recipient,
    shared_with_members,
)

OWNER = 1
MEMBER = 2


@pytest.mark.parametrize(
    ("held", "required", "allowed"),
    [
        (WorkspaceAccess.PREVIEWS, WorkspaceAccess.PREVIEWS, True),
        (WorkspaceAccess.PREVIEWS, WorkspaceAccess.USE, False),
        (WorkspaceAccess.USE, WorkspaceAccess.PREVIEWS, True),
        (WorkspaceAccess.USE, WorkspaceAccess.MANAGE, False),
        (WorkspaceAccess.MANAGE, WorkspaceAccess.USE, True),
        (WorkspaceAccess.MANAGE, WorkspaceAccess.OWNER, False),
        (WorkspaceAccess.OWNER, WorkspaceAccess.MANAGE, True),
        (WorkspaceAccess.OWNER, WorkspaceAccess.OWNER, True),
    ],
)
def test_each_access_includes_the_ones_before(held, required, allowed):
    assert held.allows(required) is allowed


@pytest.mark.parametrize("sharing", list(WorkspaceSharing))
def test_the_owner_has_owner_access_at_every_sharing(sharing):
    assert (
        access_level(sharing=sharing, owner_id=OWNER, user_id=OWNER)
        == WorkspaceAccess.OWNER
    )


def test_owner_ids_compare_as_strings():
    """Socket sessions carry user ids as strings, the ORM as integers."""
    assert (
        access_level(sharing="private", owner_id=OWNER, user_id=str(OWNER))
        == WorkspaceAccess.OWNER
    )


@pytest.mark.parametrize(
    ("sharing", "expected"),
    [
        (WorkspaceSharing.PRIVATE, None),
        (WorkspaceSharing.PREVIEWS, WorkspaceAccess.PREVIEWS),
        (WorkspaceSharing.USE, WorkspaceAccess.USE),
        (WorkspaceSharing.MANAGE, WorkspaceAccess.MANAGE),
    ],
)
def test_members_get_what_the_sharing_names(sharing, expected):
    assert access_level(sharing=sharing, owner_id=OWNER, user_id=MEMBER) == expected


def test_an_unknown_sharing_grants_members_nothing():
    """A corrupt row never widens access; the owner keeps theirs."""
    assert access_level(sharing="owner", owner_id=OWNER, user_id=MEMBER) is None
    assert access_level(sharing="", owner_id=OWNER, user_id=MEMBER) is None
    assert (
        access_level(sharing="owner", owner_id=OWNER, user_id=OWNER)
        == WorkspaceAccess.OWNER
    )


def test_a_workspace_without_owner_is_nobodys():
    assert access_level(sharing="private", owner_id=None, user_id=None) is None


@pytest.mark.parametrize(
    ("sharing", "required", "shared"),
    [
        (WorkspaceSharing.PRIVATE, WorkspaceAccess.PREVIEWS, False),
        (WorkspaceSharing.PREVIEWS, WorkspaceAccess.PREVIEWS, True),
        (WorkspaceSharing.PREVIEWS, WorkspaceAccess.USE, False),
        (WorkspaceSharing.USE, WorkspaceAccess.USE, True),
        (WorkspaceSharing.USE, WorkspaceAccess.MANAGE, False),
        (WorkspaceSharing.MANAGE, WorkspaceAccess.MANAGE, True),
        (WorkspaceSharing.MANAGE, WorkspaceAccess.OWNER, False),
    ],
)
def test_shared_with_members_never_grants_ownership(sharing, required, shared):
    assert shared_with_members(sharing, required) is shared


@pytest.mark.parametrize(
    ("starter", "sharing", "recipient"),
    [
        (None, WorkspaceSharing.MANAGE, OWNER),
        (OWNER, WorkspaceSharing.PRIVATE, OWNER),
        (MEMBER, WorkspaceSharing.USE, MEMBER),
        (MEMBER, WorkspaceSharing.MANAGE, MEMBER),
        # Once the share no longer covers use, the owner hears about it.
        (MEMBER, WorkspaceSharing.PREVIEWS, OWNER),
        (MEMBER, WorkspaceSharing.PRIVATE, OWNER),
    ],
)
def test_chats_notify_their_starter_while_they_may_use_the_workspace(
    starter, sharing, recipient
):
    assert (
        chat_recipient(starter_id=starter, owner_id=OWNER, sharing=sharing) == recipient
    )
