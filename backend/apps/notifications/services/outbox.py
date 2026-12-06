"""Turn harness lifecycle events into durable, idempotent push deliveries.

Receivers only write outbox rows; network I/O happens in the delivery worker.
Only the workspace owner's devices are selected, while the owner is an active
member of the conversation's organization. Activity jobs only say when to
refresh a device's Live Activity; delivery reads its rows at send time and
schedules the refresh that takes the next checked-off run off.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.harness.sessions.activity import (
    AssistantActivity,
    ConversationActivity,
    ConversationActivityService,
)
from apps.notifications.configuration import get_push_settings
from apps.notifications.models import MobileDevice
from apps.notifications.policy import (
    HEARTBEAT_SECONDS,
    OUTBOX_RETENTION,
    activity_cutoff,
    registration_cutoff,
)
from apps.notifications.repositories import NotificationRepository
from apps.notifications.services.messages import ALERT_LABELS, JsonObject, activity_row
from apps.organizations.services import OrganizationService
from common.generated import realtime_frontend as frontend_events


def activity_refresh(device: MobileDevice, *, urgent: bool = False) -> JsonObject:
    """Return an activity job's payload; delivery reads the device's rows itself.

    An urgent refresh shows something the user waits for and is not
    throttled by iOS.
    """
    payload: JsonObject = {"organization_id": str(device.organization_id)}
    if urgent:
        payload["urgent"] = True
    return payload


@dataclass(frozen=True)
class ConversationEvent:
    """A conversation turn that alerts the owner and refreshes their activity.

    ``event_key`` makes the deliveries repeat-safe; ``occurred_at`` keeps an
    old event away from installations registered after it.
    """

    session: ConversationActivity
    event_key: str
    phase: str
    message_id: str = ""
    request_id: str = ""
    occurred_at: datetime | None = None

    def payload(self) -> JsonObject:
        """Return the alert job's payload."""
        session = self.session
        return {
            "organization_id": str(session.organization_id),
            "session_id": str(session.id),
            "workspace_id": str(session.workspace_id),
            "phase": self.phase,
            "message_id": self.message_id,
            "request_id": self.request_id,
            "row": activity_row(session, self.phase),
        }

    def predates(self, device: MobileDevice) -> bool:
        """Whether the event happened before *device* registered or opted in."""
        occurred_at = self.occurred_at
        if occurred_at is None:
            return False
        enabled_at = device.notifications_enabled_at
        return device.created_at > occurred_at or (
            enabled_at is not None and enabled_at > occurred_at
        )


class NotificationOutbox:
    """Record completions, running state, gates, reads and deleted chats."""

    def __init__(
        self,
        *,
        repository: type[NotificationRepository] | None = None,
        activity: ConversationActivityService | None = None,
        organizations: OrganizationService | None = None,
    ) -> None:
        self.repo = repository or NotificationRepository
        self.activity = activity or ConversationActivityService()
        self.organizations = organizations or OrganizationService()

    def _active(self) -> bool:
        """Keep unused mobile delivery off the harness's database hot path."""
        return get_push_settings().enabled and self.repo.has_devices()

    def record_finished(self, message_id: uuid.UUID) -> None:
        """Completion signals and restart repair share the same idempotency key."""
        if not self._active():
            return
        source = self.activity.message_source(message_id)
        if source is None:
            return
        session, message = source
        if message.completed_at is None:
            return
        self._enqueue(
            ConversationEvent(
                session,
                f"finished:{message.id}",
                message.phase,
                message_id=str(message.id),
                occurred_at=message.completed_at,
            )
        )

    def record_read(self, session_id: uuid.UUID) -> None:
        """Take a read conversation's finished run off the owner's Live Activity."""
        if not self._active():
            return
        source = self.activity.source(session_id)
        if source is None:
            return
        session, message = source
        if (
            message is None
            or message.completed_at is None
            or message.completed_at <= activity_cutoff()
        ):
            return
        for device in self._owner_devices(session):
            if device.live_activities_enabled and device.encrypted_activity_handle:
                self.repo.enqueue(
                    device, f"read:{message.id}", "activity", activity_refresh(device)
                )

    def record_deleted(
        self, session_id: uuid.UUID, organization_id: uuid.UUID, owner_id: int
    ) -> None:
        """Take a deleted conversation off the owner's Live Activity."""
        if not self._active():
            return
        for device in self._member_devices(organization_id, owner_id):
            if device.live_activities_enabled and device.encrypted_activity_handle:
                self.repo.enqueue(
                    device,
                    f"deleted:{session_id}",
                    "activity",
                    activity_refresh(device),
                )

    def record_activity(self, event: str, data: dict[str, Any]) -> None:
        """Consume low-frequency harness status/gate events, including child gates."""
        if not self._active():
            return
        source = self._root_source(data)
        if source is None:
            return
        session, message = source
        if event != frontend_events.HARNESS_SESSION_STATUS:
            self._record_gate(session, event, data)
        elif data.get("status") == "busy":
            key = f"running:{message.id if message else session.id}"
            request_id = data.get("request_id", "")
            self._enqueue(
                ConversationEvent(session, key, "running", request_id=request_id)
            )
        elif message:
            self.record_finished(message.id)

    def _root_source(
        self, data: dict[str, Any]
    ) -> tuple[ConversationActivity, AssistantActivity | None] | None:
        """Return the root conversation of an event and its latest turn."""
        session_id = data.get("root_session_id") or data.get("session_id")
        if not session_id:
            return None
        try:
            root_id = self.activity.root_id(uuid.UUID(str(session_id)))
        except (ValueError, TypeError):
            return None
        return None if root_id is None else self.activity.source(root_id)

    def _record_gate(
        self, session: ConversationActivity, event: str, data: dict[str, Any]
    ) -> None:
        """Alert an opened permission or question gate; a decided one runs on."""
        request_id = data.get("request_id")
        if not request_id:
            return
        resolved = "decision" in data or data.get("status", "pending") != "pending"
        if resolved:
            phase = "running"
        elif event == frontend_events.HARNESS_PERMISSION_REQUIRED:
            phase = "waiting_for_approval"
        else:
            phase = "waiting_for_input"
        self._enqueue(
            ConversationEvent(
                session, f"gate:{request_id}:{phase}", phase, request_id=request_id
            )
        )

    async def repair(self) -> None:
        """Recover missed lifecycle events and enforce notification retention."""
        for message_id in await sync_to_async(self.activity.recent_completions)():
            await sync_to_async(self.record_finished)(message_id)
        now = timezone.now()
        await sync_to_async(self.repo.prune)(
            deliveries_before=now - OUTBOX_RETENTION,
            devices_before=registration_cutoff(now),
        )
        for event, data in await sync_to_async(self.activity.recent_attention_events)():
            await sync_to_async(self.record_activity)(event, data)

    async def record_heartbeat(self) -> None:
        """Refresh recent iOS activities with repeat-safe time-bucket keys."""
        if not get_push_settings().enabled:
            return
        bucket = int(time.time()) // HEARTBEAT_SECONDS
        for device in await sync_to_async(self.repo.activity_devices)(
            seen_since=registration_cutoff()
        ):
            await sync_to_async(self.repo.enqueue)(
                device, f"heartbeat:{bucket}", "activity", activity_refresh(device)
            )

    def _owner_devices(self, session: ConversationActivity) -> list[MobileDevice]:
        """Return the workspace owner's recent registrations while a member."""
        return self._member_devices(session.organization_id, session.workspace_owner_id)

    def _member_devices(
        self, organization_id: uuid.UUID, user_id: int | None
    ) -> list[MobileDevice]:
        """Return a user's recent registrations in an organization while a member."""
        if (
            user_id is None
            or self.organizations.get_active_membership(user_id, organization_id)
            is None
        ):
            return []
        return self.repo.devices_for_owner(
            organization_id, user_id, seen_since=registration_cutoff()
        )

    def _enqueue(self, event: ConversationEvent) -> None:
        """Queue the event's alert and activity refresh for the owner's devices."""
        payload = event.payload()
        alerts = event.phase in ALERT_LABELS
        for device in self._owner_devices(event.session):
            # Do not replay old completions to newly registered installations.
            if event.predates(device):
                continue
            if device.notifications_enabled and alerts:
                self.repo.enqueue(device, event.event_key, "alert", payload)
            if device.live_activities_enabled and device.encrypted_activity_handle:
                # The run finished or needs the user: show it with the alert.
                refresh = activity_refresh(device, urgent=alerts)
                self.repo.enqueue(device, event.event_key, "activity", refresh)
