"""Execution workers that share one database, for runs that move between them.

Every worker is the real :class:`HarnessService` with a row of its own; only
the model and the workspace are scripted. The model answers by the conversation
alone, so it does not matter which worker asks.
"""

from __future__ import annotations

import asyncio
import collections
import json
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

from asgiref.sync import sync_to_async
from django.utils import timezone
from typing_extensions import override

from apps.harness.access.base import ExecResult
from apps.harness.contracts.runs import StartRunOptions
from apps.harness.engines.runs import HarnessRunService
from apps.harness.models.commands import ExecutionWorkerState, HarnessExecutionHeartbeat
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.permissions.models import PermissionRequest
from apps.harness.providers.base import (
    ChatOptions,
    Delta,
    LLMMessage,
    ProviderAdapter,
    ToolSchema,
    Usage,
)
from apps.harness.services import HarnessService
from tests.apps.harness.support import helpers
from tests.apps.harness.support.fakes import FakeAccessor
from tests.apps.harness.support.helpers import acreate_session, parts_for_session

#: Model name of the title generator; every other model follows the script.
TITLE_MODEL = "title-model"
#: What takes a moment takes many times as long on a loaded machine.
PATIENCE = 20.0
#: What the model offers in one step: ``(tool, arguments)`` in order.
Calls = list[tuple[str, dict[str, Any]]]


def work(name: str) -> tuple[str, dict[str, Any]]:
    """Return a call whose effect the workspace counts under *name*."""
    return "bash", {"command": f"work {name}"}


def ask(name: str) -> tuple[str, dict[str, Any]]:
    """Return a counted call the user has to allow."""
    return "bash", {"command": f"work {name} #ask"}


def question(text: str) -> tuple[str, dict[str, Any]]:
    """Return a call that asks the user *text*."""
    return "question", {"questions": [{"question": text}]}


def subagent(prompt: str) -> tuple[str, dict[str, Any]]:
    """Return a call that starts a subagent with *prompt*."""
    return "task", {
        "description": prompt,
        "prompt": prompt,
        "subagent_type": "general",
    }


async def poll_until(condition: Callable[[], object]) -> None:
    """Wait until *condition* (sync or async) is truthy, else TimeoutError."""
    await helpers.poll_until(condition, within=PATIENCE, interval=0.005)


class ScriptedModel(ProviderAdapter):
    """Follows the script named by the first message of the conversation."""

    name = "fake"

    def __init__(self) -> None:
        self.scripts: dict[str, list[Calls]] = {}
        self.asked: collections.Counter[tuple[str, int]] = collections.Counter()
        self.seen: dict[str, list[LLMMessage]] = {}
        #: The model that was asked for the latest step.
        self.used: dict[str, str] = {}
        #: Set while the model of titles may answer.
        self.titles = asyncio.Event()

    @override
    async def chat_stream(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions | None = None,
    ) -> AsyncIterator[Delta]:
        """Yield the calls of the next step, or the answer after the last one."""
        if model == TITLE_MODEL:
            self.asked[TITLE_MODEL, 0] += 1
            await self.titles.wait()
            yield Delta(text="A title", usage=Usage(1, 1, 2))
            return
        name = next(str(m.content) for m in messages if m.role == "user")
        step = sum(message.role == "assistant" for message in messages)
        self.asked[name, step] += 1
        self.seen[name], self.used[name] = list(messages), model
        script = self.scripts.get(name, [])
        calls = script[step] if step < len(script) else []
        yield Delta(text=f"step {step}. " if calls else f"{name} done")
        yield Delta(
            tool_calls=tuple(
                {
                    "index": index,
                    "id": f"{name}-{step}-{index}",
                    "name": tool,
                    "arguments": json.dumps(arguments),
                }
                for index, (tool, arguments) in enumerate(calls)
            ),
            usage=Usage(10, 5, 15, 0.01),
        )


class Workplace(FakeAccessor):
    """A workspace that counts what is done in it."""

    def __init__(self) -> None:
        super().__init__()
        self.begun: collections.Counter[str] = collections.Counter()
        self.done: collections.Counter[str] = collections.Counter()
        #: Work that takes until its event is set.
        self.held: dict[str, asyncio.Event] = {}

    @override
    async def _exec(self, command: list[str] | str, workdir: str) -> ExecResult:
        words = str(command).split()
        if words[:1] != ["work"]:
            return await super()._exec(command, workdir)
        name = words[1]
        self.begun[name] += 1
        if name in self.held:
            await self.held[name].wait()
        self.done[name] += 1
        return ExecResult(exit_code=0, stdout=f"did {name}")

    def hold(self, name: str) -> asyncio.Event:
        """Let *name* take until the returned event is set."""
        self.held[name] = asyncio.Event()
        return self.held[name]


class Worker:
    """One execution worker and what its frontend saw."""

    def __init__(self, office: Office) -> None:
        self.id = uuid.uuid4()
        self.events: list[dict[str, Any]] = []
        runs = HarnessRunService()
        runs.worker_id = self.id

        async def emit(event: str, data: dict[str, Any]) -> None:
            self.events.append({"event": event, **data})

        async def accessor(_workspace_id: str) -> Workplace:
            return office.place

        seams: dict[str, Any] = {
            "emit": emit,
            "provider_factory": lambda _organization: office.model,
            "accessor_factory": accessor,
            "run_service": runs,
        }
        self.service = HarnessService(**{**seams, **office.seams})
        self.handovers = self.service.handovers

    async def send_away(self, *, delay: float = 0) -> None:
        """Ask the runs to leave; with no delay wait until they have."""
        self.handovers.request(delay=delay)
        if delay <= 0:
            await asyncio.wait_for(self.handovers.join(), PATIENCE)

    async def allow(self, request: PermissionRequest) -> None:
        """Allow what the user was asked for, once."""
        await self.service.interactions.resolve_permission(
            session=await HarnessSession.objects.aget(id=request.session_id),
            request_id=request.id,
            response="once",
        )

    async def reply(self, request: QuestionRequest, text: str) -> None:
        """Answer the question with *text*."""
        await self.service.interactions.resolve_question(
            session=await HarnessSession.objects.aget(id=request.session_id),
            question_id=request.id,
            answers=[[text]],
        )

    async def finished(self, session: HarnessSession) -> HarnessMessage:
        """Wait until the chat's run ended here; return its answer."""
        await poll_until(
            lambda: self.service.run_registry.get_task(str(session.id)) is None
        )
        return await answer_of(session)


class Office:
    """The workers of one installation, their model and their workspace."""

    def __init__(self, workspace: Any) -> None:
        self.workspace = workspace
        self.model = ScriptedModel()
        self.place = Workplace()
        #: Collaborators of every worker's service, instead of the scripted ones.
        self.seams: dict[str, Any] = {}
        self.workers: list[Worker] = []

    async def open(self) -> Worker:
        """Start a worker that replaces the ones before it."""
        await HarnessExecutionHeartbeat.objects.aupdate(
            state=ExecutionWorkerState.DRAINING
        )
        worker = Worker(self)
        await HarnessExecutionHeartbeat.objects.acreate(
            owner_id=worker.id,
            beat_at=timezone.now(),
            state=ExecutionWorkerState.ACTIVE,
        )
        self.workers.append(worker)
        return worker

    async def begin(
        self, worker: Worker, prompt: str, *steps: Calls, **options: Any
    ) -> HarnessSession:
        """Start a run that follows *steps* and return its chat."""
        self.model.scripts[prompt] = list(steps)
        session = await acreate_session(self.workspace, title=prompt)
        await worker.service.start_run(
            session, prompt, self.options(session, **options)
        )
        return session

    def options(self, session: HarnessSession, **options: Any) -> StartRunOptions:
        """Return what a run of the chat is started with by its user."""
        return StartRunOptions(
            organization_id=session.organization_id,
            user_id=self.workspace.created_by_id,
            **options,
        )

    async def close(self) -> None:
        """End every worker."""
        for event in self.place.held.values():
            event.set()
        self.model.titles.set()
        for worker in self.workers:
            await worker.service.shutdown_runs()


async def answer_of(session: HarnessSession) -> HarnessMessage:
    """Return the chat's latest answer."""
    answer = (
        await HarnessMessage.objects.select_related("session")
        .filter(session=session, role="assistant")
        .order_by("-position")
        .afirst()
    )
    assert answer is not None
    return answer


async def run_of(session: HarnessSession) -> HarnessRun:
    """Return the chat's latest run."""
    run = (
        await HarnessRun.objects.filter(session=session)
        .order_by("-created_at")
        .afirst()
    )
    assert run is not None
    return run


async def is_ready(session: HarnessSession) -> bool:
    """Tell whether the chat's run waits for the next worker."""
    return (await run_of(session)).handover_status == "ready"


async def pending_permission(session: HarnessSession) -> PermissionRequest:
    """Return the permission the chat waits for."""
    await poll_until(
        PermissionRequest.objects.filter(
            session_id=session.id, status="pending"
        ).aexists
    )
    return await PermissionRequest.objects.aget(session_id=session.id, status="pending")


async def pending_question(session: HarnessSession) -> QuestionRequest:
    """Return the question the chat waits for."""
    await poll_until(
        QuestionRequest.objects.filter(session_id=session.id, status="pending").aexists
    )
    return await QuestionRequest.objects.aget(session_id=session.id, status="pending")


async def subagent_of(session: HarnessSession) -> HarnessSession:
    """Return the chat of the subagent once it exists."""
    await poll_until(HarnessSession.objects.filter(parent=session).aexists)
    return await HarnessSession.objects.aget(parent=session)


async def transcript(session: HarnessSession) -> list[tuple[str, str, str]]:
    """Return type, state and output of every part of the chat, in order."""
    parts = await sync_to_async(parts_for_session)(session.id)
    return [(part.type, part.state, part.output) for part in parts]
