"""Keep pending permission reads scoped, ordered and independent of old history."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.harness.permissions.models import PermissionRequest
from apps.harness.permissions.repositories import PermissionRequestRepository

pytestmark = pytest.mark.django_db


@pytest.fixture
def pending_requests() -> list[PermissionRequest]:
    """Interleave pending/resolved rows, tools and session scopes in time."""
    session_id, other_id = uuid.uuid4(), uuid.uuid4()
    rows = []
    for index, (scope, status, tool) in enumerate(
        [
            (session_id, "pending", "bash"),
            (session_id, "approved", "bash"),
            (other_id, "pending", "bash"),
            (session_id, "pending", "read"),
            (session_id, "rejected", "read"),
            (session_id, "pending", "bash"),
        ]
    ):
        row = PermissionRequest.objects.create(
            organization_id=uuid.uuid4(),
            session_id=scope,
            tool=tool,
            pattern=f"action-{index}",
            status=status,
        )
        # Reverse insertion order to exercise the repository's chronological sort.
        row.created_at = timezone.now() - timedelta(days=index)
        PermissionRequest.objects.filter(pk=row.pk).update(created_at=row.created_at)
        rows.append(row)
    return rows


@pytest.mark.parametrize("multiple", [False, True])
@pytest.mark.parametrize("tool", [None, "bash", "missing"])
def test_pending_scope_status_tool_and_order(
    pending_requests: list[PermissionRequest], multiple: bool, tool: str | None
) -> None:
    """Both query shapes retain scope, status, optional tool and oldest-first order."""
    first, _, other, read, _, last = pending_requests
    if multiple:
        actual = PermissionRequestRepository.list_pending_for_sessions(
            [first.session_id, other.session_id], tool=tool
        )
        expected = [last, read, other, first]
    else:
        actual = PermissionRequestRepository.list_pending_for_session(
            first.session_id, tool=tool
        )
        expected = [last, read, first]
    if tool:
        expected = [row for row in expected if row.tool == tool]
    assert [row.id for row in actual] == [row.id for row in expected]


@pytest.mark.parametrize("approved", [False, True])
def test_resolved_request_leaves_pending_reads(
    pending_requests: list[PermissionRequest], approved: bool
) -> None:
    """Status changes become visible immediately without stale pending entries."""
    first = pending_requests[0]
    PermissionRequestRepository.mark_resolved(first, approved=approved, remember="once")
    assert first.id not in {
        row.id
        for row in PermissionRequestRepository.list_pending_for_session(
            first.session_id
        )
    }
    settled = PermissionRequestRepository.get_by_id(first.id)
    assert settled is not None
    assert settled.status == ("approved" if approved else "rejected")
