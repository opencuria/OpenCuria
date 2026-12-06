"""Workspace repository locking."""

from __future__ import annotations

import pytest
from django.db import connection, transaction

from apps.runners.repositories.workspaces import WorkspaceRepository


@pytest.mark.django_db(transaction=True)
def test_locked_get_by_id_locks_workspace_with_nullable_related_rows(workspace):
    """Locking the workspace must not try to lock nullable related rows."""
    if not connection.features.has_select_for_update:
        pytest.skip("Row locking is unsupported by this database")

    with transaction.atomic():
        locked = WorkspaceRepository.get_by_id(workspace.id, lock=True)

    assert locked is not None
    assert (locked.runner_id, locked.created_by_id) == (
        workspace.runner_id,
        workspace.created_by_id,
    )
