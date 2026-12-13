"""Real subagent trees: a recording service, scripted providers and tree checks."""

from __future__ import annotations

import asyncio
from typing import Any

from asgiref.sync import sync_to_async

from apps.harness.contracts.engine import RunOptions
from apps.harness.contracts.runs import StartRunOptions
from apps.harness.models.sessions import HarnessSession
from apps.harness.native.runner import HarnessRunner
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.service import PermissionService
from apps.harness.providers.base import Delta, ProviderError
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.services import EmitFn, HarnessService
from tests.apps.harness.support.fakes import (
    FakeAccessor,
    FakeProvider,
    message_text,
    tool_step,
)
from tests.apps.harness.support.helpers import parts_for_session


def recording_service(provider: FakeProvider):
    """Build the real service with only network/workspace I/O faked."""
    runs: list[RunOptions] = []
    events: list[dict[str, Any]] = []

    class RecordingRunner(HarnessRunner):
        async def _send(self, event: dict[str, Any]) -> None:
            events.append(event)
            await super()._send(event)

        async def run(self, prompt, agent_name, model, mode="build", opts=None):
            assert opts is not None
            runs.append(opts)
            return await super().run(prompt, agent_name, model, mode, opts)

    async def emit(event: str, data: dict[str, Any]) -> None:
        pass

    async def accessor(workspace_id: str) -> FakeAccessor:
        return FakeAccessor(workspace_id)

    async def no_title(**kwargs: Any) -> None:
        pass

    service = HarnessService(
        permissions=PermissionService(
            evaluator=PermissionEvaluator(global_rules={"*": "allow"})
        ),
        emit=emit,
        provider_factory=lambda org: provider,
        runner_factory=RecordingRunner,
        accessor_factory=accessor,
    )
    service.metadata.generate_title = no_title
    return service, runs, events


async def subagent_session(workspace, *, parent_id=None) -> HarnessSession:
    """Create a persisted root or child session."""
    return await sync_to_async(HarnessSessionRepository.create)(
        workspace_id=workspace.id,
        organization_id=workspace.runner.organization_id,
        title="depth regression",
        agent_name="general" if parent_id else "build",
        mode="build",
        model="fake-model",
        parent_id=parent_id,
    )


TIMEOUT = 10


async def start(service, session):
    """Start a real background turn and retain its handle before finalization."""
    assistant = await service.start_run(
        session,
        "parent",
        StartRunOptions(
            organization_id=session.organization_id,
            workspace_id=str(session.workspace_id),
        ),
    )
    return assistant, run_task(service, session)


def run_task(service: HarnessService, session: HarnessSession) -> asyncio.Task[object]:
    """Return the registered run task of *session*, which the test expects."""
    task = service.run_registry.get_task(str(session.id))
    assert task is not None
    return task


def frontend_emitter(service: HarnessService) -> EmitFn:
    """Return the service's frontend emitter, which tests wrap to observe events."""
    assert service._emit is not None
    return service._emit


async def checkpoint(event: asyncio.Event) -> None:
    await asyncio.wait_for(event.wait(), TIMEOUT)


async def finish(task: asyncio.Task[Any]) -> None:
    await asyncio.wait_for(asyncio.shield(task), TIMEOUT)


def children(session):
    return list(HarnessSession.objects.filter(parent_id=session.id))


def assistant_for(session):
    return HarnessMessageRepository.list_for_session(session.id)[-1]


def assert_settled(service, sessions) -> None:
    for session in sessions:
        session.refresh_from_db()
        assert session.status == "idle"
        key = str(session.id)
        assert service.run_registry.get(key) is None


def task_parts(session, part_type="tool"):
    return [p for p in parts_for_session(session.id) if p.type == part_type]


class NestedProvider(FakeProvider):
    """Root and general child delegate once; only the grandchild can fail."""

    def __init__(self, agent: str = "general", *, failure: bool = False) -> None:
        super().__init__([])
        self.agent = agent
        self.failure = failure
        self.child_entered = asyncio.Event()
        self.spawn = asyncio.Event()
        self.spawn.set()
        self.grandchild_entered = asyncio.Event()
        self.release = asyncio.Event()
        self.histories: dict[str, list[list[Any]]] = {}

    async def chat_stream(self, model, messages, tools, opts=None):
        prompt = next(message_text(m) for m in reversed(messages) if m.role == "user")
        self.histories.setdefault(prompt, []).append(list(messages))
        if prompt == "grandchild":
            self.grandchild_entered.set()
            await self.release.wait()
            if self.failure:
                raise ProviderError("grandchild provider failed")
            yield Delta(text="grandchild finished")
            return
        if any(m.role == "tool" for m in messages):
            yield Delta(text=f"{prompt} continued")
            return
        target = "child" if prompt == "parent" else "grandchild"
        if prompt == "child":
            self.child_entered.set()
            await self.spawn.wait()
        for delta in tool_step(
            "task",
            {
                "description": target,
                "prompt": target,
                "subagent_type": "general" if target == "child" else self.agent,
            },
            call_id=f"call-{target}",
        ):
            yield delta


def tree(root):
    child = children(root)[0]
    return [root, child, children(child)[0]]


def assert_tree_settled(service, sessions) -> None:
    assert_settled(service, sessions)
    assert not service.run_registry.records


def assert_user_abort(service, sessions) -> None:
    for session in sessions:
        message = assistant_for(session)
        assert (message.finish, message.error) == (
            "aborted",
            "aborted by user",
        ), f"session={session.id}, parent={session.parent_id}"
        for kind in ("tool", "subtask"):
            assert all(p.state == "error" for p in task_parts(session, kind))
    assert_tree_settled(service, sessions)
