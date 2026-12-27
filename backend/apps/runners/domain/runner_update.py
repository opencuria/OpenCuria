"""Which update a runner can get, and how its last one goes.

The backend only offers its own version, and only to runners older than it.
Development versions never get or offer one. How an update goes on is told by
the runner, over every restart; the backend adds two things: that it told the
runner to begin, and that a runner did not come back.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta

from apps.runners.enums import RunnerUpdateState
from common.versions import Version

#: What a runner must support to update itself.
_UPDATING_CAPABILITY = "runner.update"
#: How long a runner has to report an update it was told to begin. It takes the
#: call within seconds and reports every 15 s.
REQUEST_LIFETIME = timedelta(minutes=2)
#: A runner that is away this long during its update does not come back.
RETURN_TIMEOUT = timedelta(minutes=15)
NOT_RETURNED = "The runner did not come back. Look at its host."

#: States of an update that is not over.
ACTIVE_STATES = frozenset(
    {
        RunnerUpdateState.WAITING.value,
        RunnerUpdateState.PREPARING.value,
        RunnerUpdateState.SWITCHING.value,
    }
)


@dataclass(frozen=True)
class ReportedUpdate:
    """Progress or outcome of the last update."""

    state: str = ""
    target: str = ""
    reason: str = ""


NO_UPDATE = ReportedUpdate()


@dataclass(frozen=True)
class RunnerFacts:
    """What is recorded about a runner and matters for its update."""

    #: As the runner said; empty before 1.0 and until it registered.
    version: str
    #: It registered at least once, so an empty version is one before 1.0.
    has_registered: bool
    #: It is connected and updates itself.
    updates_itself: bool
    auto_update: bool
    reported: ReportedUpdate
    #: When it was told to update without having reported since.
    requested_at: datetime | None


@dataclass(frozen=True)
class RunnerUpdateStatus:
    """The update of a runner as those who manage it see it."""

    #: The version to install; None: nothing to update.
    available: str | None
    #: Empty before the first update.
    state: str
    target: str | None
    reason: str | None
    #: Another major version, or before 1.0: only an update makes it reliable.
    too_old: bool
    #: Whether the runner would take an update now.
    can_update: bool
    auto_update: bool

    @property
    def is_active(self) -> bool:
        """Whether an update is not over yet."""
        return self.state in ACTIVE_STATES

    @property
    def is_due(self) -> bool:
        """Whether the runner updates without being told by anybody.

        A version that failed waits for somebody, or for the next version.
        """
        failed = (
            self.state == RunnerUpdateState.FAILED.value
            and self.target == self.available
        )
        return self.auto_update and self.can_update and not failed


def updates_itself(capabilities: Collection[str]) -> bool:
    """Return whether a runner can update itself."""
    return _UPDATING_CAPABILITY in capabilities


def update_status(
    runner: RunnerFacts, backend: Version, *, now: datetime
) -> RunnerUpdateStatus:
    """Return the update of a runner of a *backend* at *now*."""
    # LEGACY(runner-without-capabilities): it does not know its version.
    before_first = not runner.version and runner.has_registered
    version = Version.parse(runner.version)
    behind = not backend.is_development and (
        before_first or (not version.is_development and version < backend)
    )
    available = str(backend) if behind else None
    update = runner.reported
    if runner.requested_at is not None and now - runner.requested_at < REQUEST_LIFETIME:
        update = ReportedUpdate(RunnerUpdateState.PREPARING.value, str(backend))
    is_active = update.state in ACTIVE_STATES
    return RunnerUpdateStatus(
        available=available,
        state=update.state,
        target=update.target or None,
        reason=update.reason or None,
        too_old=behind and (before_first or version.major < backend.major),
        can_update=behind and runner.updates_itself and not is_active,
        auto_update=runner.auto_update,
    )
