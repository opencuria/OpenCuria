"""Version numbers: ``MAJOR.MINOR`` on main, ``MAJOR.MINOR-dev.N`` on dev.

Nobody enters a number. The major version stands in ``compatibility.toml``; the
next minor and the next dev number follow from the numbers that were ever taken.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import total_ordering
from typing import Literal

from release.tools import ReleaseError

Channel = Literal["main", "dev"]
CHANNELS: tuple[Channel, ...] = ("main", "dev")

#: What a build without a release calls itself.
LOCAL_VERSION = "0.0-local"

# As in install.sh (VERSION_PATTERN), which has to understand every number.
_VERSION = re.compile(
    r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})(?:-dev\.([1-9][0-9]{0,8}))?"
)


@total_ordering
@dataclass(frozen=True)
class Version:
    """The number of a release; a dev release precedes the release it leads to."""

    major: int
    minor: int
    #: The number of a dev release; None: a release of main.
    preview: int | None = None

    @classmethod
    def parse(cls, text: str) -> Version | None:
        """Read a version; None for anything else."""
        match = _VERSION.fullmatch(text)
        if match is None:
            return None
        major, minor, preview = match.groups()
        return cls(int(major), int(minor), None if preview is None else int(preview))

    @classmethod
    def of_tag(cls, tag: str) -> Version | None:
        """Read the version of a git tag such as ``v1.43``; None for other tags."""
        return cls.parse(tag.removeprefix("v")) if tag.startswith("v") else None

    @property
    def channel(self) -> Channel:
        """The channel that publishes it."""
        return "main" if self.preview is None else "dev"

    @property
    def tag(self) -> str:
        """The git tag of the release."""
        return f"v{self}"

    def __str__(self) -> str:
        preview = "" if self.preview is None else f"-dev.{self.preview}"
        return f"{self.major}.{self.minor}{preview}"

    def __lt__(self, other: Version) -> bool:
        return self._order() < other._order()

    def _order(self) -> tuple[int, int, bool, int]:
        return self.major, self.minor, self.preview is None, self.preview or 0


def required(text: str) -> Version:
    """Read a version somebody entered.

    Raises:
        ReleaseError: It is none.
    """
    version = Version.parse(text)
    if version is None:
        raise ReleaseError(f"{text!r} is not a version such as 1.43 or 1.44-dev.17")
    return version


def next_version(
    channel: Channel,
    major: int,
    taken: Iterable[Version],
    published: Iterable[Version],
) -> Version:
    """Return the number after every one that was ever *taken*.

    main counts the minor version up and starts a new major at ``.0``; dev counts
    the builds that lead to main's next release. The major follows the *published*
    releases, for main its own ones only: main still releases while dev prepares the
    next major version, and a tag somebody pushed decides nothing.

    Raises:
        ReleaseError: *major* goes back or skips a major version.
    """
    releases = set(published)
    last = max((v.major for v in releases if v.channel == "main"), default=major)
    if major > last + 1:
        raise ReleaseError(f"The major version {major} does not follow {last}")
    before = [v.major for v in releases if channel == "dev" or v.channel == "main"]
    if major < (newest := max(before, default=major)):
        raise ReleaseError(f"The major version went back from {newest} to {major}")
    numbers = [version for version in taken if version.major == major]
    minor = max((v.minor for v in numbers if v.channel == "main"), default=-1) + 1
    if channel == "main":
        return Version(major, minor)
    builds = [version.preview or 0 for version in numbers if version.minor == minor]
    return Version(major, minor, max(builds, default=0) + 1)
