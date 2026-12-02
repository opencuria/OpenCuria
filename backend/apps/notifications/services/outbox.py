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
from datetime import datetime
from typing import Any

from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.harness.sessions.activity import (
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
from apps.notifications.services.messages import ALERT_LABELS, activity_row
from apps.organizations.services import OrganizationService
from common.generated import realtime_frontend as frontend_events


def activity_refresh(device: MobileDevice, *, urgent: bool = False) -> dict[str, Any]:
    """An activity job's payload: delivery reads the device's rows itself.

    An urgent refresh shows something the user waits for and is not
    throttled by iOS.
    """
    payload: dict[str, Any] = {"organization_id": str(device.organization_id)}
    if urgent:
        payload["urgent"] = True
    return payload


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
            session,
            self._owner_devices(session),
            f"finished:{message.id}",
            message.phase,
            message_id=str(message.id),
            occurred_at=message.completed_at,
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
        session_id = data.get("root_session_id") or data.get("session_id")
        if not session_id:
            return
        try:
            root_id = self.activity.root_id(uuid.UUID(str(session_id)))
        except (ValueError, TypeError):
            return
        if root_id is None:
            return
        source = self.activity.source(root_id)
        if source is None:
            return
        session, message = source
        if event == frontend_events.HARNESS_SESSION_STATUS:
            if data.get("status") != "busy":
                if message:
                    self.record_finished(message.id)
                return
            phase = "running"
            key = f"running:{message.id if message else session.id}"
        else:
            if not data.get("request_id"):
                return
            resolved = "decision" in data or data.get("status", "pending") != "pending"
            phase = (
                "running"
                if resolved
                else "waiting_for_approval"
                if event == frontend_events.HARNESS_PERMISSION_REQUIRED
                else "waiting_for_input"
            )
            key = f"gate:{data['request_id']}:{phase}"
        self._enqueue(
            session,
            self._owner_devices(session),
            key,
            phase,
            request_id=data.get("request_id", ""),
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
        """The workspace owner's recent registrations while still a member."""
        return self._member_devices(session.organization_id, session.workspace_owner_id)

    def _member_devices(
        self, organization_id: uuid.UUID, user_id: int | None
    ) -> list[MobileDevice]:
        """A user's recent registrations in an organization while a member."""
        if (
            user_id is None
            or self.organizations.get_active_membership(user_id, organization_id)
            is None
        ):
            return []
        return self.repo.devices_for_owner(
            organization_id, user_id, seen_since=registration_cutoff()
        )

    def _enqueue(
        self,
        session: ConversationActivity,
        devices: list[MobileDevice],
        event_key: str,
        phase: str,
        *,
        message_id: str = "",
        request_id: str = "",
        occurred_at: datetime | None = None,
    ) -> None:
        payload = {
            "organization_id": str(session.organization_id),
            "session_id": str(session.id),
            "workspace_id": str(session.workspace_id),
            "phase": phase,
            "message_id": message_id,
            "request_id": request_id,
            "row": activity_row(session, phase),
        }
        for device in devices:
            # Do not replay old completions to newly registered installations.
            if occurred_at and (
                device.created_at > occurred_at
                or (
                    device.notifications_enabled_at is not None
                    and device.notifications_enabled_at > occurred_at
                )
            ):
                continue
            if device.notifications_enabled and phase in ALERT_LABELS:
                self.repo.enqueue(device, event_key, "alert", payload)
            if device.live_activities_enabled and device.encrypted_activity_handle:
                # The run finished or needs the user: show it with the alert.
                refresh = activity_refresh(device, urgent=phase in ALERT_LABELS)
                self.repo.enqueue(device, event_key, "activity", refresh)
