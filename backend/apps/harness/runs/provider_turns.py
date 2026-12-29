"""Provider-account scope, revocation monitoring and answer holders."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import anyio
import structlog

from apps.harness.interactions.service import InteractionService
from apps.harness.models.sessions import HarnessSession
from apps.harness.provider_accounts.events import (
    register_revocation_listener,
    unregister_revocation_listener,
)
from apps.harness.provider_turns.service import ProviderTurnService
from apps.harness.runs.state import RunRegistry
from common.database_outages import outlast_outage_sync
from common.task_stops import cancel_once

log = structlog.get_logger(__name__)

REVOKED_MESSAGE = (
    "This response was stopped because its selected provider account "
    "was removed or is no longer shared."
)


async def _settle(task: asyncio.Task[object]) -> None:
    """Wait until *task* is done; its outcome is its supervisor's to report.

    Cancelling the waiter while it waits ends only the wait, as before.
    """
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait({task})


@dataclass(frozen=True)
class ProviderTurnLifecyclePorts:
    """Explicit domain collaborators; no facade or sibling private state."""

    cancel_owned_task: Callable[..., Any]
    descendant_keys: Callable[..., Any]
    owned_run_task: Callable[..., Any]
    provider_turn_roots: dict[str, dict[str, Any]]
    provider_turn_service: ProviderTurnService
    spawn_background: Callable[[Awaitable[None]], asyncio.Task[None]]
    interactions: InteractionService
    run_registry: RunRegistry


class ProviderTurnLifecycle:
    """ProviderTurnLifecycle domain service.

    Every call of the turn service is safe to repeat and outlasts a restart of
    the database: the monitor asks twice a second, so a restart always hits one.
    """

    def __init__(self, ports: ProviderTurnLifecyclePorts) -> None:
        self.ports = ports

    def _background_contexts(self) -> tuple[dict[str, Any], ...]:
        """Include detached metadata roots and still-admitting child contexts."""
        contexts = list(self.ports.provider_turn_roots.values())
        contexts.extend(
            run.context
            for run in self.ports.run_registry.records.values()
            if run.context is not None
        )
        return tuple({id(context): context for context in contexts}.values())

    def cancel_background_work(self) -> tuple[dict[str, Any], ...]:
        """Stop metadata/monitors before core teardown can publish new results."""
        contexts = self._background_contexts()
        for context in contexts:
            tasks = [context.get("provider_monitor_task")]
            tasks.extend(context.get("provider_followup_tasks", {}).values())
            for task in tasks:
                if task is not None:
                    cancel_once(task)
        return contexts

    async def shutdown(self, contexts: tuple[dict[str, Any], ...]) -> None:
        """Join provider tasks and release each named holder after core teardown."""
        current = self.cancel_background_work()
        contexts = tuple({id(item): item for item in (*contexts, *current)}.values())
        followers = [
            (context, token, task)
            for context in contexts
            for token, task in tuple(context.get("provider_followup_tasks", {}).items())
        ]
        tasks = {task for _, _, task in followers}
        tasks.update(
            context["provider_monitor_task"]
            for context in contexts
            if context.get("provider_monitor_task") is not None
        )
        for task in tasks:
            cancel_once(task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        # Registration precedes monitor task entry. Even a never-started monitor
        # has a subscription that this process must explicitly relinquish.
        for context in contexts:
            watched = context.get("provider_revocation_accounts")
            event = context.get("provider_revocation_event")
            if watched and event is not None:
                unregister_revocation_listener(watched, event=event)
        # Callbacks may release the same holder concurrently. finish_once is
        # intentionally the single idempotent persistence boundary for both.
        for context, holder, _ in followers:
            turn_id = context.get("provider_turn_id")
            if turn_id:
                await self.finish_hold(turn_id, holder)
        for context in contexts:
            await self._release_at_shutdown(context)

    async def _release_at_shutdown(self, context: dict[str, Any]) -> None:
        """Release a context's answer holder and settle its monitor obligation.

        An external process whose cleanup is unconfirmed still owns its durable
        answer snapshot. Recovery, not process shutdown, releases that holder
        after the runner confirms the lease is closed.
        """
        if context.get("cleanup_confirmed", True):
            await self.finish_turn(context)
        turn_id = context.get("provider_turn_id")
        if not turn_id:
            return
        state = await outlast_outage_sync(self.ports.provider_turn_service.get, turn_id)
        if state is not None and state.active and not state.holder_tokens:
            await outlast_outage_sync(
                self.ports.provider_turn_service.clear_monitor_required, turn_id
            )
        await self.maybe_finish_monitor(context)

    def context(self, session: HarnessSession) -> dict[str, Any]:
        """Find the snapshot context at this session or its live ancestor."""
        key = str(session.id)
        seen: set[str] = set()
        parent = str(session.parent_id) if session.parent_id else None
        while key and key not in seen:
            seen.add(key)
            context = self.ports.run_registry.get_context(key)
            if context.get("provider_turn_id"):
                return context
            parent = self.ports.run_registry.get_parent(key, parent)
            if parent is None:
                return {}
            key, parent = parent, self.ports.run_registry.get_parent(parent)
        return {}

    async def register_use(
        self, turn_id: uuid.UUID | str | None, account_id: uuid.UUID | str | None
    ) -> None:
        """Fence a provider request just before its async network operation."""
        if turn_id is not None and account_id is not None:
            await outlast_outage_sync(
                self.ports.provider_turn_service.register_use, turn_id, account_id
            )

    async def revocation_message(self, session: HarnessSession) -> str:
        """Read durable revocation only at run control/terminal boundaries."""
        with anyio.CancelScope(shield=True):
            context = self.context(session)
            if context.get("provider_revocation_message"):
                return str(context["provider_revocation_message"])
            turn_id = context.get("provider_turn_id")
            if turn_id and await outlast_outage_sync(
                self.ports.provider_turn_service.cancellation_reason, turn_id
            ):
                return REVOKED_MESSAGE
        return ""

    async def finish_turn(self, context: dict[str, Any]) -> None:
        """Idempotently release this run's named answer holder."""
        turn_id = context.get("provider_turn_id")
        holder = context.get("provider_turn_holder")
        if turn_id and context.get("provider_revocation_message"):
            root = self.ports.provider_turn_roots.get(str(turn_id), context)
            followers = tuple(root.get("provider_followup_tasks", {}).items())
            for _, task in followers:
                if task is not asyncio.current_task():
                    cancel_once(task)
            for token, task in followers:
                if task is asyncio.current_task():
                    continue
                await _settle(task)
                await outlast_outage_sync(
                    self.ports.provider_turn_service.finish_once, turn_id, token
                )
        if turn_id and holder and not context.get("provider_turn_finished"):
            context["provider_turn_finished"] = True
            await outlast_outage_sync(
                self.ports.provider_turn_service.finish_once, turn_id, holder
            )

    async def finish_hold(self, turn_id: uuid.UUID | str, holder: str) -> None:
        """Idempotently release a named title/summary holder."""
        await outlast_outage_sync(
            self.ports.provider_turn_service.finish_once, turn_id, holder
        )
        root = self.ports.provider_turn_roots.get(str(turn_id))
        if root is not None:
            root.setdefault("provider_followup_tasks", {}).pop(holder, None)
            await self.maybe_finish_monitor(root)

    async def maybe_finish_monitor(self, root: dict[str, Any]) -> None:
        """Stop the root monitor only after the durable answer has no holders."""
        turn_id = root.get("provider_turn_id")
        if not turn_id:
            return
        state = await outlast_outage_sync(self.ports.provider_turn_service.get, turn_id)
        if (
            state is None
            or not state.active
            or (not state.monitor_required and not state.holder_tokens)
        ):
            monitor = root.get("provider_monitor_task")
            if monitor is not None and monitor is not asyncio.current_task():
                cancel_once(monitor)
            watched = root.get("provider_revocation_accounts")
            event = root.get("provider_revocation_event")
            if watched and event is not None:
                unregister_revocation_listener(watched, event=event)
            self.ports.provider_turn_roots.pop(str(turn_id), None)

    def forget_turn(self, context: dict[str, Any]) -> None:
        """Stop following a turn that another worker continues or has settled."""
        turn_id = str(context.get("provider_turn_id"))
        if self.ports.provider_turn_roots.get(turn_id) is not context:
            return  # A subagent's: its root still follows the turn.
        monitor = context.get("provider_monitor_task")
        followers = context.get("provider_followup_tasks", {}).values()
        for task in (monitor, *followers):
            if task is not None:
                cancel_once(task)
        watched = context.get("provider_revocation_accounts")
        event = context.get("provider_revocation_event")
        if watched and event is not None:
            unregister_revocation_listener(watched, event=event)
        del self.ports.provider_turn_roots[turn_id]

    def watch_followup(
        self, context: dict[str, Any], task: asyncio.Task[object], holder: str
    ) -> None:
        """Keep follow-up tasks visible to revocation after root cleanup."""
        tasks = context.setdefault("provider_followup_tasks", {})
        tasks[holder] = task

    def follow(self, session: HarnessSession, context: dict[str, Any]) -> None:
        """Watch the turn of a root run for revoked accounts until it ends."""
        event = asyncio.Event()
        watched_accounts = register_revocation_listener(
            context["account_ids"].values(),
            loop=asyncio.get_running_loop(),
            event=event,
        )
        context.update(
            provider_revocation_event=event,
            provider_revocation_accounts=watched_accounts,
            provider_session=session,
            provider_followup_tasks={},
        )
        self.ports.provider_turn_roots[str(context["provider_turn_id"])] = context
        context["provider_monitor_task"] = self.ports.spawn_background(
            self.monitor_turn(
                session=session,
                context=context,
                event=event,
                watched_accounts=watched_accounts,
            )
        )

    async def monitor_turn(
        self,
        *,
        session: HarnessSession,
        context: dict[str, Any],
        event: asyncio.Event,
        watched_accounts: set[uuid.UUID],
    ) -> None:
        """Poll revocation and abort the root tree, then cancel its followers."""
        turn_id = context.get("provider_turn_id")
        try:
            while turn_id:
                state = await outlast_outage_sync(
                    self.ports.provider_turn_service.get, turn_id
                )
                if state is None or not state.active:
                    return
                if await outlast_outage_sync(
                    self.ports.provider_turn_service.cancellation_reason, turn_id
                ):
                    await self._revoke(session, context, turn_id)
                    return
                event.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(event.wait(), timeout=0.5)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Monitor boundary: a broken monitor must not leave a revoked
            # answer running, so it stops every run of the turn.
            log.exception(
                "provider_turn_monitor_failed",
                session_id=str(session.id),
                secret_safe=True,
            )
            for key, run in tuple(self.ports.run_registry.records.items()):
                if (run.context or {}).get("provider_turn_id") == turn_id:
                    self.ports.cancel_owned_task(key)
        finally:
            unregister_revocation_listener(watched_accounts, event=event)
            if turn_id:
                await self.maybe_finish_monitor(context)
                state = await outlast_outage_sync(
                    self.ports.provider_turn_service.get, turn_id
                )
                if state is None or not state.active:
                    self.ports.provider_turn_roots.pop(str(turn_id), None)

    def _turn_keys(
        self, session: HarnessSession, turn_id: uuid.UUID | str
    ) -> list[str]:
        """Return the run keys under *session* that answer the same turn."""
        return [
            key
            for key in self.ports.descendant_keys(str(session.id))
            if self.ports.run_registry.get_context(key).get("provider_turn_id")
            == turn_id
        ]

    async def _revoke(
        self,
        session: HarnessSession,
        context: dict[str, Any],
        turn_id: uuid.UUID | str,
    ) -> None:
        """Stop the turn's runs, reject their gates, cancel and join followers."""
        context["provider_revocation_message"] = REVOKED_MESSAGE
        await outlast_outage_sync(
            self.ports.provider_turn_service.set_monitor_required, turn_id
        )
        for key in self._turn_keys(session, turn_id):
            self.ports.run_registry.get_context(key)["provider_revocation_message"] = (
                REVOKED_MESSAGE
            )
            task = self.ports.owned_run_task(key)
            if task is not None:
                cancel_once(task)
        await self.ports.interactions.reject_sessions(
            set(self._turn_keys(session, turn_id))
        )
        root = self.ports.provider_turn_roots.get(str(turn_id), context)
        root["provider_revocation_message"] = REVOKED_MESSAGE
        await outlast_outage_sync(
            self.ports.provider_turn_service.set_monitor_required, turn_id
        )
        followers = tuple(root.get("provider_followup_tasks", {}).values())
        for task in followers:
            cancel_once(task)
        for task in followers:
            if task is not asyncio.current_task() and not task.done():
                await _settle(task)
        await self._await_released(turn_id)

    async def _await_released(self, turn_id: uuid.UUID | str) -> None:
        """Wait until no holder keeps the revoked answer, then clear the monitor."""
        while True:
            state = await outlast_outage_sync(
                self.ports.provider_turn_service.get, turn_id
            )
            if state is None or not state.active or not state.holder_tokens:
                await outlast_outage_sync(
                    self.ports.provider_turn_service.clear_monitor_required, turn_id
                )
                return
            await asyncio.sleep(0.1)
