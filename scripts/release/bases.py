"""The releases a change has to work together with.

Within a major version every release works with the ones before it, so a change is
compared and tested with the last release of main, and with the first one of the major.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import cast

from release.git import Git
from release.pointers import file_name
from release.versions import Version, required

#: What a check says that has nothing to compare with.
NO_BASE = "There is no release of main yet to compare with"


@dataclass(frozen=True)
class Base:
    """A release and the commit it was made from, which the clone has."""

    version: Version
    commit: str


def released_versions(git: Git) -> list[Version]:
    """Return the releases of main, the oldest first.

    A withdrawn release counts: installations run it. A tag beyond the pointer does
    not: its release is not published yet.
    """
    head = git.pointer_head()
    text = git.read(head, file_name("main")) if head else None
    if text is None:
        return []
    pointer = cast("dict[str, object]", json.loads(text))
    withdrawn = cast("list[object]", pointer["withdrawn"])
    newest = max(required(str(name)) for name in [pointer["version"], *withdrawn])
    tagged = [version for version in git.released() if version.channel == "main"]
    return sorted(version for version in tagged if version <= newest)


def last_release(git: Git) -> Base | None:
    """Return the newest release of main, None without one."""
    versions = released_versions(git)
    return _fetched(git, versions[-1]) if versions else None


def partners(git: Git, major: int) -> list[Base]:
    """Return the releases whose runners and workers this code has to work with.

    These are the first release of *major* and the last release of all; none before
    the first release.
    """
    versions = released_versions(git)
    first = [version for version in versions if version.major == major][:1]
    chosen = dict.fromkeys([*first, *versions[-1:]])
    return [_fetched(git, version) for version in chosen]


def migrations(git: Git, base: Base) -> list[str]:
    """Return the migrations of a release as ``app.name``."""
    paths = [PurePosixPath(path) for path in git.files(base.commit, "backend/apps")]
    return [
        f"{path.parts[-3]}.{path.stem}"
        for path in paths
        if path.parent.name == "migrations" and path.name[:4].isdigit()
    ]


def _fetched(git: Git, version: Version) -> Base:
    return Base(version, git.fetch_tag(version))
