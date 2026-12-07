"""Harness sessions, their messages and the streamed parts of a message."""

from __future__ import annotations

import uuid

import pytest
from django.db import IntegrityError, transaction

from apps.harness.models.sessions import (
    HarnessMessage,
    HarnessPart,
    HarnessPartState,
    HarnessSession,
    HarnessSessionMode,
    HarnessSessionStatus,
)
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db


def _session(workspace, **fields) -> HarnessSession:
    return HarnessSession.objects.create(
        workspace=workspace,
        organization_id=workspace.runner.organization_id,
        **fields,
    )


def test_a_new_session_is_an_idle_native_build_conversation(harness_workspace):
    session = _session(harness_workspace)
    assert (session.mode, session.status, session.agent_name) == (
        HarnessSessionMode.BUILD,
        HarnessSessionStatus.IDLE,
        "build",
    )
    assert (session.harness_id, session.cost, session.engine_state) == ("native", 0, {})
    assert session.last_read_at is None
    assert session.last_message_at is not None
    assert str(session) == f"HarnessSession({str(session.id)[:8]}, build, idle)"


def test_child_sessions_go_with_their_parent_and_owner_is_kept_optional(
    harness_workspace,
):
    owner = create_user(f"session-{uuid.uuid4().hex[:8]}@example.com", "secret")
    parent = _session(harness_workspace, created_by=owner)
    child = _session(harness_workspace, parent=parent)
    assert list(parent.children.all()) == [child]
    owner.delete()
    parent.refresh_from_db()
    assert parent.created_by_id is None
    parent.delete()
    assert not HarnessSession.objects.filter(id=child.id).exists()


def test_message_positions_are_unique_per_session_and_ordered(harness_session):
    late = HarnessMessage.objects.create(
        session=harness_session, role="assistant", position=2
    )
    early = HarnessMessage.objects.create(
        session=harness_session, role="user", position=1
    )
    assert list(harness_session.messages.all()) == [early, late]
    assert (late.content, late.finish, late.harness_id) == ("", "", "native")
    assert (
        str(late) == f"HarnessMessage(assistant, session={str(harness_session.id)[:8]})"
    )
    with transaction.atomic(), pytest.raises(IntegrityError):
        HarnessMessage.objects.create(session=harness_session, role="user", position=1)


def test_part_positions_are_unique_per_message_and_go_with_it(harness_session):
    message = HarnessMessage.objects.create(session=harness_session, role="assistant")
    second = HarnessPart.objects.create(message=message, type="tool", position=1)
    first = HarnessPart.objects.create(message=message, type="text", position=0)
    assert list(message.parts.all()) == [first, second]
    assert first.state == HarnessPartState.PENDING
    assert (first.input, first.meta, first.display) == ({}, {}, {})
    assert str(second) == "HarnessPart(tool, pending)"
    with transaction.atomic(), pytest.raises(IntegrityError):
        HarnessPart.objects.create(message=message, type="text", position=0)
    harness_session.delete()
    assert not HarnessPart.objects.filter(id=first.id).exists()
