"""The hint for instance admins that a newer OpenCuria is out, and how to get it.

The backend cannot update itself (that takes root on the host); it only shows the
command. It asks when an instance admin looks and the last answer is a day old.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

import structlog
from asgiref.sync import async_to_sync
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.services.admins import require_instance_admin
from apps.instance.models import InstanceUpdateCheck
from apps.instance.releases import Channel, NoPointerError, channel_of, newest_release
from apps.instance.repositories import UpdateCheckRepository
from common.versions import Version, installed_version

logger = structlog.get_logger(__name__)

#: The installer that came with the installation; it puts this command on its host.
UPDATE_COMMAND = "sudo opencuria update"
_CHANGES = "https://github.com/opencuria/OpenCuria/releases/tag/v{version}"


@dataclass(frozen=True)
class InstanceUpdate:
    """What an instance admin sees about the version of the installation."""

    version: Version
    #: The newer release, None while there is none or nobody asks for it.
    available: Version | None
    check_enabled: bool
    checked_at: datetime | None
    #: Runs that execution workers of the release before still finish.
    finishing_runs: int

    @property
    def changes_url(self) -> str | None:
        """Where the changes of the newer release are described."""
        return _CHANGES.format(version=self.available) if self.available else None

    @property
    def command(self) -> str | None:
        """What to run on the host to get the newer release."""
        return UPDATE_COMMAND if self.available else None


class InstanceUpdateService:
    """Version of the installation, and once a day the question for a newer one."""

    def __init__(
        self,
        *,
        finishing_runs: Callable[[], int],
        newest: Callable[[Channel], Awaitable[Version]] = newest_release,
        checks: type[UpdateCheckRepository] = UpdateCheckRepository,
    ) -> None:
        self._finishing_runs = finishing_runs
        self._newest = newest
        self._checks = checks

    def status(self, user: User) -> InstanceUpdate:
        """Return the state for *user*; ask for the newest release if that is due.

        Raises:
            AuthenticationError: *user* does not administer the instance.
        """
        require_instance_admin(user)
        installed = installed_version()
        check = self._checks.get()
        if not installed.is_development and check.is_due(now := timezone.now()):
            check = self._ask(check, channel_of(installed), now)
        return InstanceUpdate(
            version=installed,
            available=_available(check, installed),
            check_enabled=check.is_enabled,
            checked_at=check.checked_at,
            finishing_runs=self._finishing_runs(),
        )

    def set_enabled(self, user: User, *, enabled: bool) -> InstanceUpdate:
        """Switch the daily check on or off.

        Raises:
            AuthenticationError: *user* does not administer the instance.
        """
        require_instance_admin(user)
        self._checks.set_enabled(enabled=enabled)
        return self.status(user)

    def _ask(
        self, check: InstanceUpdateCheck, channel: Channel, now: datetime
    ) -> InstanceUpdateCheck:
        """Ask for the newest release, unless somebody else just did."""
        if self._checks.claim(check, now):
            try:
                newest = async_to_sync(self._newest)(channel)
            except NoPointerError as exc:
                logger.info("newest_release_unknown", code=exc.code)
            else:
                self._checks.record(str(newest))
        return self._checks.get()


def _available(check: InstanceUpdateCheck, installed: Version) -> Version | None:
    """Return the release that is newer than the installed one, if one is known."""
    newest = Version.parse(check.newest_version)
    if (
        not check.is_enabled
        or installed.is_development
        or newest <= installed
        # Known from before the installation changed its channel.
        or channel_of(newest) != channel_of(installed)
    ):
        return None
    return newest
