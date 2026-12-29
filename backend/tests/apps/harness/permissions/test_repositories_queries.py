"""Keep pending permission reads scoped, ordered and independent of old history."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.harness.permissions.models import PermissionRequest
from apps.harness.permissions.repositories import (
    AllowlistRepository,
    PermissionRequestRepository,
)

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
    first, approved, other, *_ = pending_requests

    assert PermissionRequestRepository.pending_session_ids(
        [first.organization_id, approved.organization_id]
    ) == {first.session_id}
    assert (
        PermissionRequestRepository.pending_session_ids([approved.organization_id])
        == set()
    )
    assert PermissionRequestRepository.pending_session_ids(
        [first.organization_id, other.organization_id]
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


def test_the_first_answer_counts_and_is_used_once(
    pending_requests: list[PermissionRequest],
) -> None:
    """A second answer changes nothing, not even the grants."""
    request = pending_requests[0]
    assert not PermissionRequestRepository.consume(request.id, timezone.now())
    assert PermissionRequestRepository.mark_resolved(
        request, approved=False, remember="once"
    )
    assert not PermissionRequestRepository.mark_resolved(
        request, approved=True, remember="always", grant=True
    )
    request.refresh_from_db()
    assert (request.status, request.remember) == ("rejected", "once")
    assert not AllowlistRepository.patterns_for(
        organization_id=request.organization_id,
        tool=request.tool,
        workspace_id=request.workspace_id,
    )
    assert PermissionRequestRepository.consume(request.id, timezone.now())
    assert not PermissionRequestRepository.consume(request.id, timezone.now())


def test_a_request_with_a_chosen_id_is_created_once() -> None:
    """Whoever lost the answer of the database to an outage asks again."""
    asked: dict[str, Any] = {
        "id": uuid.uuid4(),
        "organization_id": uuid.uuid4(),
        "session_id": uuid.uuid4(),
        "tool": "bash",
        "pattern": "ls",
    }
    first = PermissionRequestRepository.create(**asked)
    assert first.id == asked["id"]
    PermissionRequestRepository.mark_resolved(first, approved=True, remember="once")
    again = PermissionRequestRepository.create(**asked)
    assert (again, again.status) == (first, "approved")
    asked["id"] = uuid.uuid4()
    assert PermissionRequestRepository.create(**asked) != first


def test_a_repeated_call_finds_its_unused_request() -> None:
    """By its ID; an engine that repeats it under a new one by what it does."""
    scope: dict[str, Any] = {"session_id": uuid.uuid4(), "message_id": uuid.uuid4()}
    rows = [
        PermissionRequestRepository.create(
            organization_id=uuid.uuid4(),
            call_id=call_id,
            tool="bash",
            pattern=pattern,
            **scope,
        )
        for call_id, pattern in (("a", "ls"), ("b", "ls"), ("", "pwd"))
    ]

    def find(call_id: str, pattern: str) -> list[PermissionRequest]:
        return PermissionRequestRepository.list_asked(
            call_id=call_id, tool="bash", pattern=pattern, **scope
        )

    assert find("b", "ls") == [rows[1], rows[0]]
    assert find("new", "ls") == [rows[0], rows[1]]
    assert find("", "ls") == [rows[0], rows[1]]
    assert find("b", "whoami") == [rows[1]]
    assert find("new", "whoami") == find("", "whoami") == []
    PermissionRequestRepository.mark_resolved(rows[1], approved=True, remember="once")
    assert find("b", "ls") == [rows[1], rows[0]]
    PermissionRequestRepository.consume(rows[1].id, timezone.now())
    assert find("b", "ls") == [rows[0]]


@pytest.mark.parametrize(
    "other",
    [
        {"session_id": uuid.uuid4()},
        {"message_id": uuid.uuid4()},
        {"tool": "read"},
        {"pattern": "pwd"},
    ],
    ids=["session", "message", "tool", "pattern"],
)
def test_a_repeated_call_never_finds_what_another_one_asked(
    other: dict[str, Any],
) -> None:
    asked: dict[str, Any] = {
        "session_id": uuid.uuid4(),
        "message_id": uuid.uuid4(),
        "tool": "bash",
        "pattern": "ls",
    }
    row = PermissionRequestRepository.create(organization_id=uuid.uuid4(), **asked)

    assert PermissionRequestRepository.list_asked(call_id="", **asked) == [row]
    assert PermissionRequestRepository.list_asked(call_id="", **asked | other) == []
