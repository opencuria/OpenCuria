"""Live steering: messages a user sends into a running turn.

The run owns its ``SteeringChannel`` (see ``runs.steering``); this service
queues and withdraws entries, delivers consumed ones as timeline parts,
publishes the reconnect snapshot and turns late leftovers into a follow-up run.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from functools import partial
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
from apps.harness.repositories.run_fence import RunOwnershipLostError
from apps.harness.runs.skill_selection import (
    resolve_message_skills,
    usable_skill_ids,
)
from apps.harness.runs.state import RunRegistry
from apps.harness.runs.timeline import FRONTEND_EVENT_PART, RunTimeline
from apps.harness.sessions.access import SessionAccessService
from apps.harness.sessions.conversations import ConversationService
from apps.plugins.services.skills import PluginSkillService
from common.database_outages import outlast_outage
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
    leave_message: Callable[[HarnessSession, str, StartRunOptions], Awaitable[object]]
    parts: type[HarnessPartRepository]
    run_registry: RunRegistry
    skills: PluginSkillService
    spawn_background: Callable[..., Any]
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
        client_message_ids: Sequence[str] = (),
    ) -> SteerEntry:
        """Queue *prompt* so the active run receives it at its next boundary.

        Raises:
            ConflictError: ``no_active_run`` when nothing can take the message
                (idle, stopping, or already settled).
            RunOwnershipLostError: When the run is another worker's, which has to
                get the message.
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
        entry = channel.submit(
            prompt,
            user_id=user_id,
            skills=skills,
            client_message_ids=tuple(client_message_ids),
        )
        await self._publish_change(session, entry)
        log.info("harness_steer_queued", session_id=str(session.id), steer_id=entry.id)
        return entry

    async def withdraw(self, session: HarnessSession, steer_id: str) -> SteerEntry:
        """Remove a queued steer the run has not consumed yet."""
        channel = self.channel(session.id)
        entry = channel.withdraw(steer_id) if channel is not None else None
        if entry is None:
            raise NotFoundError("Steer", steer_id)
        await self._publish_change(session, entry)
        return entry

    async def _publish_change(self, session: HarnessSession, entry: SteerEntry) -> None:
        """Publish the queue after the run took *entry* or gave it back.

        That stands also when nobody hears of it: told of a failure, the client would
        send the message again, or miss the text it withdrew.

        Raises:
            RunOwnershipLostError: When the run is another worker's by now.
        """
        try:
            await self.emit_queue(session)
        except RunOwnershipLostError:
            raise
        except Exception:
            log.exception(
                "harness_steer_queue_not_published",
                session_id=str(session.id),
                steer_id=entry.id,
                secret_safe=True,
            )

    async def discard(self, session: HarnessSession) -> None:
        """Drop queued steers (user stop) and publish the empty queue."""
        channel = self.channel(session.id)
        if channel is not None and channel.discard():
            await self.emit_queue(session)

    async def emit_queue(self, session: HarnessSession) -> None:
        """Commit and publish the owner's replaceable reconnect projection."""
        entries = [entry.to_payload() for entry in self.pending(session.id)]
        await outlast_outage(
            partial(sync_to_async(SteeringSnapshotRepository.set), session.id, entries)
        )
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
                # One part per message, even if its delivery is repeated.
                store = sync_to_async(
                    partial(
                        self.ports.parts.create,
                        id=entry.id,
                        message_id=assistant.id,
                        type="steer",
                        state="completed",
                        call_id=entry.id,
                        output=entry.content,
                        meta={
                            "steer_id": entry.id,
                            "skill_ids": list(entry.skills.ids),
                            "skill_context": entry.skills.context,
                            "client_message_ids": list(entry.client_message_ids),
                        },
                    )
                )
                part = await outlast_outage(store)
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
                            "client_message_ids": list(entry.client_message_ids),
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
        """Turn steers left over after a settled run into the next run.

        They were accepted, so this also happens while the worker stops.
        """
        if entries:
            self.ports.spawn_background(self._leave_followup(session, entries))

    async def _leave_followup(
        self, session: HarnessSession, entries: list[SteerEntry]
    ) -> None:
        """Leave steers the run did not take as one normal message per sender."""
        senders = dict.fromkeys(entry.user_id for entry in entries)
        try:
            for user_id in senders:
                await self._leave_message_of(
                    session, user_id, [e for e in entries if e.user_id == user_id]
                )
        finally:
            await self.emit_queue(session)

    async def _leave_message_of(
        self, session: HarnessSession, user_id: int | None, entries: list[SteerEntry]
    ) -> None:
        try:
            fresh = await outlast_outage(
                partial(sync_to_async(self.ports.conversations.get_session), session.id)
            )
            skill_ids = await outlast_outage(
                partial(
                    sync_to_async(usable_skill_ids),
                    self.ports.skills,
                    [skill_id for entry in entries for skill_id in entry.skills.ids],
                    user_id=user_id,
                    organization_id=fresh.organization_id,
                )
            )
            await self.ports.leave_message(
                fresh,
                "\n\n".join(entry.content for entry in entries),
                StartRunOptions(
                    organization_id=fresh.organization_id,
                    workspace_id=str(fresh.workspace_id),
                    user_id=user_id,
                    skill_ids=skill_ids,
                    client_message_ids=[
                        chosen
                        for entry in entries
                        for chosen in entry.client_message_ids or (entry.id,)
                    ],
                ),
            )
        except Exception:
            log.exception(
                "harness_steer_followup_failed",
                session_id=str(session.id),
                secret_safe=True,
            )
