"""Shared factories, API clients and queries for persisted harness state."""

from __future__ import annotations

import asyncio
import inspect
import os
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from asgiref.sync import sync_to_async
from django.test import Client

from apps.accounts.models import APIKey
from apps.harness.contracts.engine import RunOptions
from apps.harness.contracts.message_skills import NO_MESSAGE_SKILLS, MessageSkills
from apps.harness.contracts.steering import SteerEntry
from apps.harness.models.sessions import HarnessPart
from apps.harness.native.provider_steps import ModelBinding
from apps.harness.native.runner import HarnessRunner
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.state import ActiveRun, RunRegistry
from apps.harness.todos.models import Todo
from apps.harness.tools import default_tool_registry
from apps.plugins.services.skill_documents import SkillFileRef, SkillPackage
from common.utils import generate_api_token, hash_token
from tests.apps.harness.support.fakes import (
    FakeAccessor,
    FakeProvider,
    text_step,
)

if TYPE_CHECKING:
    from apps.harness.models.sessions import HarnessMessage, HarnessSession
    from apps.harness.services import HarnessService


#: A skill the user selected for a message, with a file in its folder.
TERSE = MessageSkills(
    ("s-1",),
    (
        SkillPackage(
            "---\nname: terse\n---\nBe brief.",
            (SkillFileRef("notes.md", "0" * 64, 3),),
        ),
    ),
)


def queued_message(
    content: str, skills: MessageSkills = NO_MESSAGE_SKILLS
) -> SteerEntry:
    """Return a message the user sent into a running turn."""
    return SteerEntry(str(uuid.uuid4()), content, datetime.now(UTC), 7, skills)


def attach_run_context(
    service: HarnessService,
    session: HarnessSession,
    assistant: HarnessMessage,
    **extra: Any,
) -> None:
    """Attach timeline fixtures through the same transition as admitted runs."""
    service.run_registry.attach_context(
        str(session.id),
        {
            "session_id": str(session.id),
            "message_id": str(assistant.id),
            "tool_parts": {},
            "step_parts": {},
            "subtask_parts": {},
            **extra,
        },
    )


def parts_for_session(session_id: uuid.UUID) -> list[HarnessPart]:
    """Return full session parts in their persisted timeline order for assertions."""
    return list(
        HarnessPart.objects.filter(message__session_id=session_id).order_by(
            "message__position",
            "message__created_at",
            "message__id",
            "position",
            "created_at",
            "id",
        )
    )


def stored_todos(session: HarnessSession) -> list[tuple[str, str]]:
    """Return content and status of the session's stored todo list, in order."""
    rows = Todo.objects.filter(session=session).order_by("order")
    return [(row.content, row.status) for row in rows]


def parts_for_message(message_id: uuid.UUID) -> list[HarnessPart]:
    """Return full parts of one message in their persisted timeline order."""
    return list(
        HarnessPart.objects.filter(message_id=message_id).order_by(
            "position", "created_at", "id"
        )
    )


def api_client(user: Any, org: Any, permissions: list[str]) -> Client:
    """Return a test client authenticated by a fresh API key of ``user``."""
    token = generate_api_token()
    APIKey.objects.create(
        user=user,
        name=f"harness-test-{uuid.uuid4().hex[:8]}",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=permissions,
    )
    return Client(HTTP_X_API_KEY=token, HTTP_X_ORGANIZATION_ID=str(org.id))


def create_session(workspace: Any, **fields: Any) -> HarnessSession:
    """Persist a native build session in ``workspace`` (fields override defaults)."""
    defaults: dict[str, Any] = {
        "title": "session",
        "agent_name": "build",
        "mode": "build",
        "model": "fake-model",
    }
    return HarnessSessionRepository.create(
        workspace_id=workspace.id,
        organization_id=workspace.organization_id,
        **{**defaults, **fields},
    )


async def acreate_session(workspace: Any, **fields: Any) -> HarnessSession:
    """Create a session from async test code on the loop's own DB connection."""
    os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
    return create_session(workspace, **fields)


def stored_session(session_id: uuid.UUID) -> HarnessSession:
    """Read a session the test expects to exist."""
    session = HarnessSessionRepository.get_by_id(session_id)
    assert session is not None
    return session


def run_record(registry: RunRegistry, key: str) -> ActiveRun:
    """Return the run record of *key*, which the test expects to exist."""
    record = registry.get(key)
    assert record is not None
    return record


async def finish_run(service: HarnessService, session_id: uuid.UUID | str) -> None:
    """Wait for the session's registered run task to finish."""
    task = service.run_registry.get_task(str(session_id))
    assert task is not None
    await task


def make_service(
    *,
    provider: FakeProvider | None = None,
    events: list[dict[str, Any]] | None = None,
    accessor: FakeAccessor | None = None,
) -> tuple[HarnessService, FakeProvider, list[dict[str, Any]]]:
    """Build an allow-all native service that records every frontend event."""
    from apps.harness.permissions.evaluator import PermissionEvaluator
    from apps.harness.permissions.service import PermissionService
    from apps.harness.services import HarnessService

    collected: list[dict[str, Any]] = events if events is not None else []
    fake = provider or FakeProvider(final=text_step("hello"))

    async def emit(event: str, data: dict[str, Any]) -> None:
        collected.append({"event": event, **data})

    service = HarnessService(
        permissions=PermissionService(
            evaluator=PermissionEvaluator(global_rules={"*": "allow"})
        ),
        emit=emit,
        provider_factory=lambda _org: fake,
        accessor_factory=None if accessor is None else (lambda _ws: accessor),
    )
    return service, fake, collected


def make_runner(
    provider: FakeProvider,
    events: list[dict[str, Any]],
    *,
    agent_rules: dict[str, Any] | None = None,
    permission_timeout: float | None = None,
    auto_approve: bool = False,
    on_permission=None,
    files: dict[str, bytes] | None = None,
) -> tuple[HarnessRunner, RunOptions]:
    """Build a native runner over ``provider`` and a fake workspace, plus options."""

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    return HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=default_tool_registry(),
        evaluator=PermissionEvaluator(global_rules=agent_rules),
        accessor=FakeAccessor(files=files or {"/workspace/a.txt": b"hi"}),
        emit=emit,
    ), RunOptions(
        permission_timeout=permission_timeout,
        auto_approve=auto_approve,
        on_permission=on_permission,
    )


async def poll_until(
    condition: Callable[[], object], *, within: float = 10.0, interval: float = 0.001
) -> None:
    """Wait until *condition* (sync or async) is truthy, else TimeoutError.

    For state another thread, process or the database owns; signals of the
    test's own tasks use an ``asyncio.Event`` instead.
    """
    async with asyncio.timeout(within):
        while True:
            result = condition()
            if inspect.isawaitable(result):
                result = await result
            if result:
                return
            await asyncio.sleep(interval)


async def wait_for_part(
    session_id: uuid.UUID, *, part_type: str, within: float = 2.0
) -> HarnessPart:
    """Poll until a part of ``part_type`` exists for ``session_id``."""
    found: list[HarnessPart] = []

    async def appeared() -> bool:
        parts = await sync_to_async(parts_for_session)(session_id)
        found[:] = [part for part in parts if part.type == part_type]
        return bool(found)

    try:
        await poll_until(appeared, within=within, interval=0.02)
    except TimeoutError as exc:
        raise AssertionError(f"no {part_type} part within {within}s") from exc
    return found[0]


#: The positional and keyword arguments of one recorded call.
Call = tuple[tuple[Any, ...], dict[str, Any]]


def record_calls(owner: type, name: str, monkeypatch: pytest.MonkeyPatch) -> list[Call]:
    """Record every call of the coroutine method ``owner.name``; it still runs.

    Tests named after a run domain module reach it through HarnessService; the
    recorded calls show the scenario really went through that module.
    """
    calls: list[Call] = []
    original = getattr(owner, name)

    async def recording(self: object, *args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(owner, name, recording)
    return calls
