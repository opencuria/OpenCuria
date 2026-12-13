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


def test_created_requests_keep_their_call_message_and_title() -> None:
    message_id, session_id = uuid.uuid4(), uuid.uuid4()
    full = PermissionRequestRepository.create(
        organization_id=uuid.uuid4(),
        session_id=session_id,
        tool="bash",
        pattern="ls",
        message_id=message_id,
        call_id="call-1",
        title="List files",
    )
    bare = PermissionRequestRepository.create(
        organization_id=uuid.uuid4(), session_id=session_id, tool="bash", pattern="pwd"
    )

    stored = PermissionRequest.objects.get(id=full.id)
    assert (stored.message_id, stored.call_id, stored.title) == (
        message_id,
        "call-1",
        "List files",
    )
    assert (bare.message_id, bare.call_id, bare.title) == (None, "", "")


def test_get_pending_returns_the_requested_pending_row_only(
    pending_requests: list[PermissionRequest],
) -> None:
    pending = [row for row in pending_requests if row.status == "pending"]

    for row in pending:
        found = PermissionRequestRepository.get_pending(row.id)
        assert found is not None
        assert found.id == row.id
    assert PermissionRequestRepository.get_pending(pending_requests[1].id) is None
    assert PermissionRequestRepository.get_pending(uuid.uuid4()) is None


def test_pending_session_ids_name_sessions_with_open_requests(
    pending_requests: list[PermissionRequest],
) -> None:
    first, _, other, *_ = pending_requests
    resolved_only = uuid.uuid4()
    PermissionRequest.objects.create(
        organization_id=uuid.uuid4(),
        session_id=resolved_only,
        tool="bash",
        pattern="done",
        status="approved",
    )

    assert PermissionRequestRepository.pending_session_ids(
        [first.session_id, resolved_only]
    ) == {first.session_id}
    assert PermissionRequestRepository.pending_session_ids(
        [first.session_id, other.session_id]
    ) == {first.session_id, other.session_id}
    assert PermissionRequestRepository.pending_session_ids([]) == set()


def test_resolving_keeps_fields_changed_meanwhile(
    pending_requests: list[PermissionRequest],
) -> None:
    """Only the resolution is written, never the rest of a stale row."""
    first = pending_requests[0]
    PermissionRequest.objects.filter(pk=first.pk).update(title="Renamed meanwhile")

    PermissionRequestRepository.mark_resolved(first, approved=True, remember="always")

    stored = PermissionRequest.objects.get(pk=first.pk)
    assert (stored.title, stored.status, stored.remember) == (
        "Renamed meanwhile",
        "approved",
        "always",
    )
    assert stored.resolved_at is not None


def test_pending_reads_of_some_sessions_leave_other_sessions_out(
    pending_requests: list[PermissionRequest],
) -> None:
    first, _, other, *_ = pending_requests

    listed = PermissionRequestRepository.list_pending_for_sessions([first.session_id])

    assert listed
    assert other.id not in {row.id for row in listed}
    assert PermissionRequestRepository.list_pending_for_sessions([]) == []
