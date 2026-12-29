"""Updates of the runners to the version of this backend.

A runner updates itself; the backend tells it to begin and shows how it goes.
What it shows is the runner's own word, with every registration and change. The
runner alone decides whether it begins, so asking twice does no harm.
"""

from __future__ import annotations

import time
import uuid
from typing import TYPE_CHECKING

import structlog
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.runners.domain.runner_presence import RunnerPresence
from apps.runners.domain.runner_update import (
    REQUEST_LIFETIME,
    RETURN_TIMEOUT,
    ReportedUpdate,
    RunnerUpdateStatus,
)
from apps.runners.exceptions import (
    RunnerCallTimeoutError,
    RunnerNotFoundError,
    RunnerOfflineError,
)
from apps.runners.services.runner_access import RunnerAccess
from common.exceptions import ConflictError
from common.generated import realtime_frontend as frontend_events
from common.generated import realtime_runner as runner_events
from common.utils import generate_uuid
from common.versions import installed_version

if TYPE_CHECKING:
    from apps.runners.models.runners import Runner
    from apps.runners.services.infra.context import RunnerInfra
    from apps.runners.services.ports import RunnerRepositories

logger = structlog.get_logger(__name__)

#: Seconds a runner has to answer that it begins; it downloads after that.
_ANSWER_TIMEOUT = 15.0
#: Seconds until a runner that did not begin by itself is asked again, for
#: example because somebody runs the installer on its host.
_RETRY_SECONDS = 600.0


class RunnerUpdateService:
    """Offer, start and follow the updates of the runners."""

    def __init__(self, repositories: RunnerRepositories, infra: RunnerInfra) -> None:
        """Compose this service from explicit collaborators."""
        self.runners = repositories.runners
        self.updates = repositories.runner_updates
        self.runner_transport = infra.runner_transport
        self.frontend_bus = infra.frontend_bus
        #: When a runner may be asked again, by its id (monotonic).
        self._retry_at: dict[uuid.UUID, float] = {}

    @staticmethod
    def status(runner: Runner) -> RunnerUpdateStatus:
        """Return the update of a runner as those who manage it see it."""
        return runner.update_status(installed_version(), now=timezone.now())

    async def start(self, runner_id: uuid.UUID) -> Runner:
        """Let a runner update to the version of this backend; return it.

        An update that is under way goes on, whoever began it.

        Raises:
            RunnerNotFoundError: There is no such runner.
            RunnerOfflineError: It is not connected.
            ConflictError: It has nothing to update or did not begin.
        """
        runner = await self._runner(runner_id)
        status = self.status(runner)
        if status.is_active:
            return runner
        if status.available is None:
            raise ConflictError(
                "There is no update for this runner", code="runner_up_to_date"
            )
        if runner.presence(now=timezone.now()) is not RunnerPresence.CONNECTED:
            raise RunnerOfflineError(str(runner_id))
        if not status.can_update:
            raise ConflictError(
                "This runner cannot update itself. Update it on its host.",
                code="runner_update_unsupported",
            )
        await self._begin(runner, status.available)
        return await self._runner(runner_id)

    async def _runner(self, runner_id: uuid.UUID) -> Runner:
        runner = await sync_to_async(self.runners.get_by_id)(runner_id)
        if runner is None:
            raise RunnerNotFoundError(str(runner_id))
        return runner

    async def _begin(self, runner: Runner, version: str) -> None:
        """Tell the runner to update; what it says from then on is recorded.

        The request stands on the runner's row meanwhile, for everybody who
        looks and against a second one. It expires if this process ends here.
        """
        now = timezone.now()
        if not await sync_to_async(self.updates.request)(
            runner.id, now=now, expired_before=now - REQUEST_LIFETIME
        ):
            return
        await sync_to_async(self._announce)(runner)
        try:
            await self._tell(runner, version)
        except ConflictError as exc:
            await sync_to_async(self.updates.withdraw_request)(runner.id, now)
            await sync_to_async(self._announce)(runner)
            logger.warning(
                "runner_update_not_begun",
                runner_id=str(runner.id),
                version=version,
                reason=str(exc),
            )
            raise
        logger.info("runner_update_begun", runner_id=str(runner.id), version=version)

    async def _tell(self, runner: Runner, version: str) -> None:
        """Tell the runner to begin; return once it has.

        Raises:
            ConflictError: It is offline, refused or did not answer.
        """
        try:
            answer = await self.runner_transport.call_runner(
                runner,
                runner_events.RUNNER_UPDATE,
                {"request_id": str(generate_uuid()), "version": version},
                ack_timeout=_ANSWER_TIMEOUT,
            )
        except RunnerCallTimeoutError:
            answer = {}
        if not answer.get("ok"):
            reason = str(answer.get("error") or "The runner did not answer")
            raise ConflictError(reason, code="runner_update_refused")

    async def follow_up(self, runner: Runner) -> None:
        """Update a runner that shall do so by itself, if it is behind.

        Called with every sign of life. A version that failed is left alone.
        """
        status = self.status(runner)
        if status.available is None or not status.is_due:
            self._retry_at.pop(runner.id, None)
            return
        if time.monotonic() < self._retry_at.get(runner.id, 0.0):
            return
        self._retry_at[runner.id] = time.monotonic() + _RETRY_SECONDS
        try:
            await self._begin(runner, status.available)
        except ConflictError:
            # It is asked again later; why it did not begin is logged.
            return

    def record(self, runner_id: uuid.UUID, update: ReportedUpdate) -> None:
        """Store what a runner says about its update and show it."""
        if self.updates.record(runner_id, update):
            logger.info(
                "runner_update_reported",
                runner_id=str(runner_id),
                state=update.state,
                version=update.target,
                reason=update.reason,
            )
            self.announce(runner_id)

    def set_automatic(self, runner_id: uuid.UUID, *, enabled: bool) -> None:
        """Let a runner update by itself, or not; it begins within seconds."""
        if self.updates.set_automatic(runner_id, enabled=enabled):
            self.announce(runner_id)

    def fail_unreturned(self) -> None:
        """Fail the updates of runners that did not come back from them."""
        for runner in self.updates.fail_unreturned(timezone.now() - RETURN_TIMEOUT):
            logger.warning(
                "runner_did_not_return_from_update",
                runner_id=str(runner.id),
                version=runner.update_target,
            )
            self._announce(runner)

    def announce(self, runner_id: uuid.UUID) -> None:
        """Tell the clients of those who manage a runner to read it again."""
        runner = self.runners.get_by_id(runner_id)
        if runner is not None:
            self._announce(runner)

    def _announce(self, runner: Runner) -> None:
        self.frontend_bus.forward_to_users(
            frontend_events.RUNNER_UPDATE_CHANGED,
            {"runner_id": str(runner.id)},
            RunnerAccess.managers(runner),
        )
