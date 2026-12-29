"""The update of a runner, as recorded on its row."""

from __future__ import annotations

import uuid
from datetime import datetime

from django.db.models import Q

from apps.runners.domain.runner_update import (
    ACTIVE_STATES,
    NOT_RETURNED,
    ReportedUpdate,
)
from apps.runners.enums import RunnerUpdateState
from apps.runners.models.runners import Runner

_REASON_LENGTH = 500
_TARGET_LENGTH = 64


class RunnerUpdateRepository:
    """Changes of a runner's update; each is one conditional statement."""

    @staticmethod
    def request(
        runner_id: uuid.UUID, *, now: datetime, expired_before: datetime
    ) -> bool:
        """Note that the runner is told to update, unless that is already so."""
        idle = Q(update_requested_at=None) | Q(update_requested_at__lt=expired_before)
        return bool(
            Runner.objects.filter(idle, pk=runner_id)
            .exclude(update_state__in=ACTIVE_STATES)
            .update(update_requested_at=now)
        )

    @staticmethod
    def withdraw_request(runner_id: uuid.UUID, requested_at: datetime) -> None:
        """Take back a request that the runner did not accept."""
        Runner.objects.filter(pk=runner_id, update_requested_at=requested_at).update(
            update_requested_at=None
        )

    @staticmethod
    def record(runner_id: uuid.UUID, update: ReportedUpdate) -> bool:
        """Store what the runner says about its update; return if it is new."""
        fields = {
            "update_state": update.state,
            "update_target": update.target[:_TARGET_LENGTH],
            "update_reason": update.reason[:_REASON_LENGTH],
            "update_requested_at": None,
        }
        return bool(
            Runner.objects.filter(pk=runner_id).exclude(**fields).update(**fields)
        )

    @staticmethod
    def set_automatic(runner_id: uuid.UUID, *, enabled: bool) -> bool:
        """Store whether the runner updates by itself; return if that is new."""
        return bool(
            Runner.objects.filter(pk=runner_id, auto_update=not enabled).update(
                auto_update=enabled
            )
        )

    @staticmethod
    def fail_unreturned(silent_since: datetime) -> list[Runner]:
        """Fail the updates of runners not heard of since; return the runners.

        The runner's own report replaces this if it comes back after all.
        """
        unreturned = Q(
            update_state__in=ACTIVE_STATES, last_heartbeat_at__lt=silent_since
        )
        return [
            runner
            for runner in Runner.objects.filter(unreturned)
            if Runner.objects.filter(unreturned, pk=runner.pk).update(
                update_state=RunnerUpdateState.FAILED, update_reason=NOT_RETURNED
            )
        ]
