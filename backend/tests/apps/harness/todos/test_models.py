"""Todo rows belong to their session and default to a pending medium entry."""

from __future__ import annotations

import pytest

from apps.harness.models.sessions import HarnessSession
from apps.harness.todos.models import Todo, TodoStatus

pytestmark = pytest.mark.django_db


def test_defaults_and_session_cascade(harness_session: HarnessSession):
    todo = Todo.objects.create(session=harness_session, content="write tests")
    assert (todo.status, todo.priority, todo.order) == (TodoStatus.PENDING, "medium", 0)
    harness_session.delete()
    assert not Todo.objects.filter(id=todo.id).exists()


def test_rows_are_ordered_by_position_then_creation(harness_session: HarnessSession):
    second = Todo.objects.create(session=harness_session, content="b", order=1)
    first = Todo.objects.create(session=harness_session, content="a", order=0)
    assert list(Todo.objects.filter(session=harness_session)) == [first, second]
