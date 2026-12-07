"""Tests for the value objects shared by the credential services."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from apps.credentials.domain import WorkspaceScope
from tests.apps.runners.factories import (
    create_member,
    create_org,
    create_runner,
    create_workspace,
)


@pytest.mark.django_db
def test_scope_of_a_workspace_row_names_its_owner_and_runner_organization() -> None:
    """The runners app's model is read through its fields only."""
    organization = create_org()
    owner = create_member(organization)
    workspace = create_workspace(
        runner=create_runner(organization), name="ws", created_by=owner
    )

    assert WorkspaceScope.of(workspace) == WorkspaceScope(
        id=workspace.id, owner_id=owner.id, organization_id=organization.id
    )


def test_text_ids_are_parsed() -> None:
    """An id given as text becomes a UUID."""
    workspace_id = uuid.uuid4()

    scope = WorkspaceScope.of(SimpleNamespace(id=str(workspace_id)))

    assert scope == WorkspaceScope(id=workspace_id, owner_id=None, organization_id=None)


def test_missing_or_mistyped_owner_and_organization_read_as_none() -> None:
    """Values of the wrong type never become an owner or organization."""
    workspace = SimpleNamespace(
        id=uuid.uuid4(),
        created_by_id="7",
        runner=SimpleNamespace(organization_id=str(uuid.uuid4())),
    )

    scope = WorkspaceScope.of(workspace)

    assert scope is not None
    assert (scope.owner_id, scope.organization_id) == (None, None)


@pytest.mark.parametrize(
    "workspace", [None, SimpleNamespace(), SimpleNamespace(id=None)]
)
def test_no_workspace_has_no_scope(workspace: object) -> None:
    """Without an id there is no scope."""
    assert WorkspaceScope.of(workspace) is None


def test_an_invalid_text_id_is_an_error() -> None:
    """A malformed id fails loudly instead of naming another workspace."""
    with pytest.raises(ValueError, match="badly formed"):
        WorkspaceScope.of(SimpleNamespace(id="not-a-uuid"))
