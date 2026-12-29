"""A runner whose connection tests control, seen through real runner links."""

from __future__ import annotations

import copy
import time
import uuid
from collections.abc import Collection
from datetime import timedelta
from typing import Any, cast

from django.utils import timezone

from apps.runners.domain.runner_presence import RESUMING_CAPABILITIES
from apps.runners.enums import RunnerStatus
from apps.runners.models.runners import Runner
from apps.runners.services.infra.runner_links import RunnerLinks


class RunnerRow:
    """The row of one runner, as every backend process reads it."""

    def __init__(self, *, resumes: bool = True) -> None:
        """Start connected; *resumes* tells whether its work outlives that."""
        self.row = Runner(
            id=uuid.uuid4(),
            capabilities=sorted(RESUMING_CAPABILITIES) if resumes else [],
        )
        self.deleted = False
        self.reads = 0
        #: Raised by the next reads, as a database that is away does.
        self.outage: Exception | None = None
        self.acknowledged: list[str] = []
        #: What passed for whoever follows the runner, beside the real time.
        self.passed = 0.0
        self.links = RunnerLinks(
            runners=cast(Any, self),
            acknowledge=self._acknowledge,
            clock=lambda: time.monotonic() + self.passed,
        )
        self.connect()

    async def _acknowledge(self, runner: Runner, request_ids: list[str]) -> None:
        assert runner.id == self.row.id
        self.acknowledged += request_ids

    def list_by_ids(self, runner_ids: Collection[uuid.UUID]) -> list[Runner]:
        """Read the row like the repository."""
        self.reads += 1
        if self.outage is not None:
            raise self.outage
        found = not self.deleted and self.row.id in runner_ids
        return [self.read()] if found else []

    def read(self) -> Runner:
        """Return the row as of now."""
        return copy.copy(self.row)

    def connect(self, process: str = "process-1") -> None:
        """Connect and register on a new session."""
        self.row.status = RunnerStatus.ONLINE
        self.row.sid = uuid.uuid4().hex
        self.row.process_epoch = process
        self.row.connected_at = self.row.last_heartbeat_at = timezone.now()
        self.row.disconnected_at = None
        self.links.refresh()

    def disconnect(self, *, seconds_ago: float = 0) -> None:
        """Lose the connection, which others noticed *seconds_ago*."""
        self.passed += seconds_ago
        self.row.status = RunnerStatus.OFFLINE
        self.row.sid = ""
        self.row.disconnected_at = timezone.now() - timedelta(seconds=seconds_ago)
        self.links.refresh()
