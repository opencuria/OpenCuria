"""When the installation asks for a newer release, and what admins then see."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from django.utils import timezone
from pytest_django import Settings
from structlog.testing import capture_logs
from typing_extensions import override

from apps.accounts.models import User
from apps.instance.models import InstanceUpdateCheck
from apps.instance.releases import Channel, NoPointerError
from apps.instance.repositories import UpdateCheckRepository
from apps.instance.services.updates import UPDATE_COMMAND, InstanceUpdateService
from common.exceptions import AuthenticationError
from common.versions import Version

pytestmark = pytest.mark.django_db


class Releases:
    """The project's releases; notes which channels it was asked for."""

    def __init__(self, newest: str | None) -> None:
        self.newest = newest
        self.asked: list[Channel] = []

    async def __call__(self, channel: Channel) -> Version:
        self.asked.append(channel)
        if self.newest is None:
            raise NoPointerError("ConnectError")
        return Version.parse(self.newest)


@pytest.fixture
def admin() -> User:
    return User.objects.create_superuser("root@example.com", "root@example.com", "x")


@pytest.fixture
def installed(settings: Settings) -> Settings:
    settings.OPENCURIA_VERSION = "1.43"
    return settings


def service(releases: Releases, runs: int = 0) -> InstanceUpdateService:
    return InstanceUpdateService(finishing_runs=lambda: runs, newest=releases)


def a_day_later() -> None:
    checked_at = timezone.now() - timedelta(days=1)
    assert InstanceUpdateCheck.objects.update(checked_at=checked_at) == 1


def test_a_newer_release_comes_with_its_changes_and_the_command(
    admin: User, installed: Settings
) -> None:
    update = service(Releases("1.44"), runs=3).status(admin)

    assert (update.version, update.available) == (Version(1, 43), Version(1, 44))
    assert update.changes_url == (
        "https://github.com/opencuria/OpenCuria/releases/tag/v1.44"
    )
    assert update.command == UPDATE_COMMAND
    assert (update.finishing_runs, update.check_enabled) == (3, True)
    assert update.checked_at is not None


@pytest.mark.parametrize("newest", ["1.43", "1.42"])
def test_the_newest_release_needs_no_hint(
    admin: User, installed: Settings, newest: str
) -> None:
    """After a release was withdrawn the pointer names an older one."""
    update = service(Releases(newest)).status(admin)

    assert (update.available, update.changes_url, update.command) == (None, None, None)


def test_it_asks_once_a_day_for_the_whole_installation(
    admin: User, installed: Settings
) -> None:
    releases = Releases("1.44")

    for _ in range(3):
        assert service(releases).status(admin).available == Version(1, 44)
    assert releases.asked == ["main"]

    a_day_later()
    releases.newest = "1.45"
    assert service(releases).status(admin).available == Version(1, 45)
    assert releases.asked == ["main", "main"]


def test_of_two_admins_who_look_at_once_one_asks(
    admin: User, installed: Settings
) -> None:
    """The other one sees what the first one has learned by then."""
    releases, late = Releases("1.44"), Releases("1.45")

    class BothRead(UpdateCheckRepository):
        """Let the first look happen between the second's read and its claim."""

        @classmethod
        @override
        def claim(cls, check: InstanceUpdateCheck, now: datetime) -> bool:
            service(releases).status(admin)
            return super().claim(check, now)

    second = InstanceUpdateService(
        finishing_runs=lambda: 0, newest=late, checks=BothRead
    )
    assert second.status(admin).available == Version(1, 44)
    assert (releases.asked, late.asked) == (["main"], [])


def test_no_answer_keeps_what_was_known_and_waits_for_the_next_day(
    admin: User, installed: Settings
) -> None:
    releases = Releases("1.44")
    service(releases).status(admin)
    a_day_later()
    releases.newest = None

    with capture_logs() as entries:
        for _ in range(2):
            assert service(releases).status(admin).available == Version(1, 44)

    assert releases.asked == ["main", "main"]
    assert [(entry["log_level"], entry["code"]) for entry in entries] == [
        ("info", "ConnectError")
    ]


def test_a_check_that_never_got_an_answer_shows_nothing(
    admin: User, installed: Settings
) -> None:
    update = service(Releases(None)).status(admin)

    assert update.available is None
    assert update.checked_at is not None


def test_switched_off_it_neither_asks_nor_shows(
    admin: User, installed: Settings
) -> None:
    releases = Releases("1.44")
    updates = service(releases)
    updates.status(admin)
    a_day_later()

    off = updates.set_enabled(admin, enabled=False)
    assert (off.check_enabled, off.available, releases.asked) == (False, None, ["main"])

    on = updates.set_enabled(admin, enabled=True)
    assert (on.check_enabled, on.available) == (True, Version(1, 44))
    assert releases.asked == ["main", "main"]


def test_a_development_version_never_checks(admin: User, settings: Settings) -> None:
    settings.OPENCURIA_VERSION = "0.0-local"
    UpdateCheckRepository.record("1.44")
    releases = Releases("1.44")

    update = service(releases).status(admin)

    assert (update.available, update.checked_at, releases.asked) == (None, None, [])


def test_another_channel_asks_for_its_own_releases(
    admin: User, installed: Settings
) -> None:
    """What the channel before named is no update of this one."""
    releases = Releases("1.44")
    service(releases).status(admin)
    installed.OPENCURIA_VERSION = "1.43-dev.7"

    assert service(releases).status(admin).available is None

    a_day_later()
    releases.newest = "1.44-dev.1"
    assert service(releases).status(admin).available == Version(1, 44, 1)
    assert releases.asked == ["main", "dev"]


def test_only_instance_admins_see_and_change_it(installed: Settings) -> None:
    member = User.objects.create_user("member@example.com", "member@example.com", "x")
    releases = Releases("1.44")

    with pytest.raises(AuthenticationError):
        service(releases).status(member)
    with pytest.raises(AuthenticationError):
        service(releases).set_enabled(member, enabled=False)

    assert releases.asked == []
    assert not InstanceUpdateCheck.objects.exists()
