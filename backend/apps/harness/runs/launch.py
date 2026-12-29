"""Hand an admitted or adopted turn to the task that executes it."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from asgiref.sync import sync_to_async

from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.sessions.metadata import SessionMetadataService
from common.task_stops import cancel_once

from .state import AdmittedTurn, RunRegistry


@dataclass(frozen=True)
class RunLaunchPorts:
    """Explicit collaborators of a run's own task and its title task."""

    execute_run: Callable[..., Any]
    finalize_unstarted_run: Callable[..., Awaitable[None]]
    finish_provider_hold: Callable[..., Awaitable[None]]
    on_run_task_done: Callable[[asyncio.Task[None], str], None]
    run_registry: RunRegistry
    spawn_background: Callable[[Awaitable[None]], asyncio.Task[None]]
    watch_provider_followup: Callable[..., None]
    messages: type[HarnessMessageRepository]
    metadata: SessionMetadataService


class RunLaunch:
    """Start a turn's execution, and the task that names its chat."""

    def __init__(self, ports: RunLaunchPorts) -> None:
        self.ports = ports

    def execute(self, turn: AdmittedTurn) -> asyncio.Task[None]:
        """Start the turn's task; it owns the run from here on."""
        session, assistant = turn["session"], turn["assistant"]
        key, registry = str(session.id), self.ports.run_registry
        active_run = registry.ensure(key)
        run_coro = self.ports.execute_run(**turn)
        spawned = self.ports.spawn_background(run_coro)
        registry.start_execution(key, spawned)
        registry.release_admission(key)

        def run_done(task: asyncio.Task[None]) -> None:
            # A cancelled task may never execute its first instruction, so
            # neither the run's except nor finally would finalize its shell.
            if task.cancelled() and not active_run.execution_started:
                run_coro.close()
                active_run.begin_finalization()
                finalizer = self.ports.spawn_background(
                    self.ports.finalize_unstarted_run(session, assistant)
                )
                registry.start_execution(key, finalizer)
                finalizer.add_done_callback(
                    lambda done: self.ports.on_run_task_done(done, key)
                )
            self.ports.on_run_task_done(task, key)

        spawned.add_done_callback(run_done)
        return spawned

    def spawn_title(self, context: dict[str, Any], prompt: str, holder: str) -> None:
        """Name the chat after *prompt*; *holder* keeps its provider turn open."""
        self._follow_title(context, self._name_chat(context, prompt), holder)

    def stop_title(self, context: dict[str, Any]) -> str:
        """Stop the title task for a departure; return the hold it leaves behind.

        Empty when the hold is released. A title that is stored although its
        hold is not is left alone by the next worker, which releases the hold.
        """
        task, holder = context.get("title") or (None, "")
        if task is None:
            return ""
        context["title"] = None
        cancel_once(task)
        return holder

    def resume_title(self, context: dict[str, Any], holder: str) -> None:
        """Start the title task again that a departure stopped."""
        self._follow_title(context, self._name_chat_again(context), holder)

    def _follow_title(
        self, context: dict[str, Any], work: Awaitable[None], holder: str
    ) -> None:
        """Run *work* and release *holder* after it, unless it was stopped."""
        task = self.ports.spawn_background(work)
        context["title"] = (task, holder)
        self.ports.watch_provider_followup(context, task, holder)

        def is_current(done: asyncio.Task[None]) -> bool:
            return (context["title"] or (None,))[0] is done

        def released(done: asyncio.Task[None]) -> None:
            ended_well = not done.cancelled() and done.exception() is None
            if is_current(done) and ended_well:
                context["title"] = None

        def named(done: asyncio.Task[None]) -> None:
            if is_current(done):
                release = self.ports.spawn_background(
                    self.ports.finish_provider_hold(context["provider_turn_id"], holder)
                )
                context["title"] = (release, holder)
                release.add_done_callback(released)

        task.add_done_callback(named)

    async def _name_chat(self, context: dict[str, Any], prompt: str) -> None:
        await self.ports.metadata.generate_title(
            session_id=uuid.UUID(str(context["session_id"])),
            prompt=prompt,
            organization_id=uuid.UUID(str(context["organization_id"])),
            provider_turn_id=context["provider_turn_id"],
            account_ids=dict(context.get("account_ids") or {}),
            initiated_by_id=context.get("initiated_by_id"),
        )

    async def _name_chat_again(self, context: dict[str, Any]) -> None:
        prompt = await sync_to_async(self.ports.messages.get_by_id)(
            uuid.UUID(str(context["user_message_id"]))
        )
        if prompt is not None:
            await self._name_chat(context, prompt.content)
