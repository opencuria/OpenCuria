"""Turn harness lifecycle events into alerts and Live Activity refreshes.

Receivers only write rows; network I/O happens in the delivery worker. Only
the devices of the conversation's recipient are alerted (the member who
started it while they may use its workspace, else the workspace owner), while
they are an active member of the conversation's organization. An alert is
recorded once per event. A Live Activity has no events: its device comes due,
and the worker reads the runs its user may see.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.harness.sessions.activity import (
    AssistantActivity,
    ConversationActivity,
)
from apps.notifications.configuration import get_push_settings
from apps.notifications.models import MobileDevice
from apps.notifications.policy import (
    ALERT_GRACE,
    OUTBOX_RETENTION,
    SIGN_OUT_GRACE,
    registration_cutoff,
)
from apps.notifications.services.messages import ALERT_LABELS, JsonObject, alert_row
from apps.notifications.services.stores import NotificationStores
from common.generated import realtime_frontend as frontend_events


@dataclass(frozen=True)
class ConversationEvent:
    """A conversation turn that alerts its recipient.

    ``event_key`` makes the alerts repeat-safe; ``occurred_at`` keeps an old
    event away from installations registered after it.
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
            "row": alert_row(session),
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


class NotificationOutbox(NotificationStores):
    """Record completions, running state, gates, reads, titles and deletions."""

    def _active(self) -> bool:
        """Keep unused mobile delivery off the harness's database hot path."""
        return get_push_settings().enabled and self.repo.has_devices()

    def record_finished(self, message_id: uuid.UUID) -> None:
        """Alert a finished run once, also when restart repair finds it again."""
        if not self._active():
            return
        source = self.activity.message_source(message_id)
        if source is None:
            return
        session, message = source
        if message.completed_at is None:
            return
        self._announce(
            ConversationEvent(
                session,
                f"finished:{message.id}",
                message.phase,
                message_id=str(message.id),
                occurred_at=message.completed_at,
            )
        )

    def record_changed(self, session_id: uuid.UUID) -> None:
        """Show that a conversation was read or got another title."""
        if not self._active():
            return
        source = self.activity.source(session_id)
        if source is not None:
            self._refresh(source[0])

    def record_deleted(self, organization_id: uuid.UUID, recipient_id: int) -> None:
        """Take a deleted conversation off its recipient's Live Activity."""
        if self._active():
            self._refresh_member(organization_id, recipient_id)

    def record_signed_out(self, session_ids: list[uuid.UUID]) -> None:
        """Clear the phones of ended login sessions; they may be lost.

        A moment later, so that the phone the user changed the password on
        can register again with its new session.
        """
        if self._active():
            devices = self.repo.devices_of_sessions(session_ids)
            self.repo.request_activity(devices, timezone.now() + SIGN_OUT_GRACE)

    def record_activity(self, event: str, data: dict[str, Any]) -> None:
        """Consume low-frequency status, to-do and gate events, also of children."""
        if not self._active():
            return
        source = self._root_source(data)
        if source is None:
            return
        session, message = source
        if event == frontend_events.HARNESS_TODO_UPDATED:
            self._refresh(session)
        elif event != frontend_events.HARNESS_SESSION_STATUS:
            self._record_gate(session, event, data)
        elif data.get("status") == "busy" or message is None:
            self._refresh(session)
        else:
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
        if "decision" in data or data.get("status", "pending") != "pending":
            self._refresh(session)
            return
        phase = (
            "waiting_for_approval"
            if event == frontend_events.HARNESS_PERMISSION_REQUIRED
            else "waiting_for_input"
        )
        self._announce(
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

    def _announce(self, event: ConversationEvent) -> None:
        """Queue the event's alert for the recipient and refresh Live Activities."""
        session = event.session
        due_at = timezone.now() + ALERT_GRACE
        for device in self._member_devices(
            session.organization_id, session.recipient_id
        ):
            # Do not replay old completions to newly registered installations.
            if (
                event.phase in ALERT_LABELS
                and device.notifications_enabled
                and not event.predates(device)
            ):
                self.repo.enqueue(device, event.event_key, event.payload(), due_at)
        self._refresh(session)

    def _refresh(self, session: ConversationActivity) -> None:
        """Refresh the Live Activities that show the conversation, or did.

        It may have moved from its starter to the workspace owner or back,
        when the share changed.
        """
        for user_id in session.party_ids:
            self._refresh_member(session.organization_id, user_id)

    def _refresh_member(self, organization_id: uuid.UUID, user_id: int) -> None:
        """Have the worker compare a user's Live Activities with the runs."""
        devices = self._member_devices(organization_id, user_id)
        self.repo.request_activity([device.id for device in devices], timezone.now())
