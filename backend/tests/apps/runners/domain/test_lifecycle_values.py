"""Realtime workspace lifecycle values are the REST enums, nothing else."""

from __future__ import annotations

import pytest

from apps.runners.domain.lifecycle_values import (
    realtime_operation,
    realtime_sharing,
    realtime_status,
)
from common.workspace_lifecycle import WorkspaceOperation, WorkspaceStatus
from common.workspace_sharing import WorkspaceSharing


@pytest.mark.parametrize("status", WorkspaceStatus.values)
def test_every_stored_status_is_a_contract_value(status: str) -> None:
    assert realtime_status(status) == status


@pytest.mark.parametrize("operation", [*WorkspaceOperation.values, None])
def test_every_stored_operation_is_a_contract_value(operation: str | None) -> None:
    assert realtime_operation(operation) == operation


@pytest.mark.parametrize("sharing", WorkspaceSharing.values)
def test_every_stored_sharing_is_a_contract_value(sharing: str) -> None:
    assert realtime_sharing(sharing) == sharing


def test_values_the_contract_does_not_name_are_refused_before_emitting() -> None:
    with pytest.raises(ValueError, match="Unknown workspace status 'hibernating'"):
        realtime_status("hibernating")
    with pytest.raises(ValueError, match="Unknown workspace operation 'rebooting'"):
        realtime_operation("rebooting")
    with pytest.raises(ValueError, match="Unknown workspace sharing 'owner'"):
        realtime_sharing("owner")
