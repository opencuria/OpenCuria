"""Live steering: messages a user sends into a running turn.

The run owns its ``SteeringChannel`` (see ``runs.steering``); this service
queues and withdraws entries, delivers consumed ones as timeline parts,
publishes the reconnect snapshot and turns late leftovers into a follow-up run.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import structlog
from asgiref.sync import sync_to_async

from apps.harness.contracts.runs import StartRunOptions
from apps.harness.contracts.steering import (
    NO_ACTIVE_RUN_CODE,
    SteerEntry,
    SteeringChannel,
)
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.commands import SteeringSnapshotRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.runs.skill_selection import resolve_message_skills
from apps.harness.runs.state import RunRegistry
from apps.harness.runs.timeline import FRONTEND_EVENT_PART, RunTimeline
from apps.harness.sessions.access import SessionAccessService
from apps.harness.sessions.conversations import ConversationService
from apps.plugins.services.skills import PluginSkillService
from common.exceptions import ConflictError, NotFoundError
from common.generated import realtime_frontend as frontend_events

log = structlog.get_logger(__name__)

FRONTEND_EVENT_STEER_QUEUE = frontend_events.HARNESS_STEER_QUEUE


@dataclass(frozen=True)
class SteeringPorts:
    """Run ownership, persistence and emission collaborators."""

    closing: Callable[[], bool]
    conversations: ConversationService
    emit_frontend: Callable[
        [frontend_events.ServerEvent[Any], dict[str, Any], str], Awaitable[None]
    ]
    is_running: Callable[[uuid.UUID], bool]
    parts: type[HarnessPartRepository]
    run_registry: RunRegistry
    skills: PluginSkillService
    spawn_background: Callable[..., Any]
    start_run: Callable[..., Awaitable[Any]]
    timeline: RunTimeline
    user_abort_requested: Callable[[HarnessSession], bool]


class SteeringService:
    """Queue, deliver and persist live steering messages of active runs."""

    def __init__(self, ports: SteeringPorts) -> None:
        self.ports = ports

    def channel(self, session_id: uuid.UUID | str) -> SteeringChannel | None:
        """Return the open steering channel of an active run, if any."""
        channel = self.ports.run_registry.get_context(str(session_id)).get("steering")
        return channel if isinstance(channel, SteeringChannel) else None

    def pending(self, session_id: uuid.UUID) -> list[SteerEntry]:
        """Return queued steers a running turn has not picked up yet."""
        channel = self.channel(session_id)
        return channel.pending() if channel is not None else []

    async def submit(
        self,
        session: HarnessSession,
        prompt: str,
        *,
        user_id: int | None = None,
        skill_ids: list[str] | None = None,
    ) -> SteerEntry:
        """Queue *prompt* so the active run receives it at its next boundary.

        Raises:
            ConflictError: ``no_active_run`` when nothing can take the message
                (idle, stopping, or already settled).
            ValueError: For empty/oversized prompts, unusable skills and
                subagent sessions.
        """
        SessionAccessService.require_user_promptable(session.parent_id)
        skills = await sync_to_async(resolve_message_skills)(
            self.ports.skills,
            skill_ids or [],
            user_id=user_id,
            organization_id=session.organization_id,
        )
        channel = self.channel(session.id)
        if (
            self.ports.closing()
            or channel is None
            or channel.closed
            or not self.ports.is_running(session.id)
            or self.ports.user_abort_requested(session)
        ):
            raise ConflictError(
                f"Harness session '{session.id}' has no active run to steer",
                code=NO_ACTIVE_RUN_CODE,
            )
        entry = channel.submit(prompt, user_id=user_id, skills=skills)
        await self.emit_queue(session)
        log.info("harness_steer_queued", session_id=str(session.id), steer_id=entry.id)
        return entry

    async def withdraw(self, session: HarnessSession, steer_id: str) -> SteerEntry:
        """Remove a queued steer the run has not consumed yet."""
        channel = self.channel(session.id)
        entry = channel.withdraw(steer_id) if channel is not None else None
        if entry is None:
            raise NotFoundError("Steer", steer_id)
        await self.emit_queue(session)
        return entry

    async def discard(self, session: HarnessSession) -> None:
        """Drop queued steers (user stop) and publish the empty queue."""
        channel = self.channel(session.id)
        if channel is not None and channel.discard():
            await self.emit_queue(session)

    async def emit_queue(self, session: HarnessSession) -> None:
        """Commit and publish the owner's replaceable reconnect projection."""
        entries = [entry.to_payload() for entry in self.pending(session.id)]
        await sync_to_async(SteeringSnapshotRepository.set)(session.id, entries)
        await self.ports.emit_frontend(
            FRONTEND_EVENT_STEER_QUEUE,
            {
                "workspace_id": str(session.workspace_id),
                "session_id": str(session.id),
                "steers": entries,
            },
            str(session.workspace_id),
        )

    async def emit_empty_queue(self, session_id: str, workspace_id: str) -> None:
        """Clear the saved queue before telling connected clients it is empty."""
        await sync_to_async(SteeringSnapshotRepository.set)(uuid.UUID(session_id), [])
        await self.ports.emit_frontend(
            FRONTEND_EVENT_STEER_QUEUE,
            {"workspace_id": workspace_id, "session_id": session_id, "steers": []},
            workspace_id,
        )

    async def deliver(
        self,
        session: HarnessSession,
        assistant: HarnessMessage,
        entries: list[SteerEntry],
    ) -> None:
        """Persist steers the engine took as ordered parts of the live turn.

        The part is created where the engine actually received the message so
        the transcript reads exactly as the model saw it. Running text streams
        are closed first: the answer continues in a fresh part after it.
        """
        workspace_id = str(session.workspace_id)
        session_id = str(session.id)
        async with self.ports.run_registry.event_lock(session_id):
            await self.ports.timeline.close_stream_parts(session)
            for entry in entries:
                part = await sync_to_async(self.ports.parts.create)(
                    message_id=assistant.id,
                    type="steer",
                    state="completed",
                    call_id=entry.id,
                    output=entry.content,
                    meta={
                        "steer_id": entry.id,
                        "skill_ids": list(entry.skills.ids),
                        "skill_context": entry.skills.context,
                    },
                )
                await self.ports.emit_frontend(
                    FRONTEND_EVENT_PART,
                    {
                        "workspace_id": workspace_id,
                        "session_id": session_id,
                        "message_id": str(assistant.id),
                        "delta": {
                            "steer": entry.content,
                            "steer_id": entry.id,
                            "skill_ids": list(entry.skills.ids),
                        },
                        "part_id": str(part.id),
                    },
                    workspace_id,
                )
        await self.emit_queue(session)

    def close(self, key: str) -> list[SteerEntry]:
        """Close the run's channel; return entries nobody consumed."""
        channel = self.ports.run_registry.get_context(key).pop("steering", None)
        return channel.close() if isinstance(channel, SteeringChannel) else []

    def schedule_followup(
        self, session: HarnessSession, entries: list[SteerEntry]
    ) -> None:
        """Turn steers left over after a settled run into the next run."""
        if not entries or self.ports.closing():
            return
        self.ports.spawn_background(self._start_followup(session, entries))

    async def _followup_skill_ids(
        self, session: HarnessSession, entries: list[SteerEntry], user_id: int | None
    ) -> list[str]:
        """Return the entries' skills; one deleted meanwhile must not lose them."""
        selected = [skill_id for entry in entries for skill_id in entry.skills.ids]
        if not selected or user_id is None:
            return []
        return await sync_to_async(self.ports.skills.filter_available_ids)(
            selected, user_id=user_id, organization_id=session.organization_id
        )

    async def _start_followup(
        self, session: HarnessSession, entries: list[SteerEntry]
    ) -> None:
        """Start a normal run with steers that arrived too late to flow in."""
        try:
            fresh = await sync_to_async(self.ports.conversations.get_session)(
                session.id
            )
            user_id = entries[-1].user_id
            await self.ports.start_run(
                fresh,
                "\n\n".join(entry.content for entry in entries),
                StartRunOptions(
                    organization_id=fresh.organization_id,
                    workspace_id=str(fresh.workspace_id),
                    user_id=user_id,
                    skill_ids=await self._followup_skill_ids(fresh, entries, user_id),
                ),
            )
        except Exception:
            log.exception(
                "harness_steer_followup_failed",
                session_id=str(session.id),
                secret_safe=True,
            )
        finally:
            await self.emit_queue(session)
