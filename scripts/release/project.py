"""What the steps of a release share: the services and the state of all releases."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from release.git import Git
from release.github import GitHub, Release
from release.registry import Registry
from release.versions import Channel, Version

# The first line of the notes; a draft has no tag that could name its commit.
_COMMIT_LINE = re.compile(r"<!-- commit ([0-9a-f]{40}) -->")


@dataclass(frozen=True)
class Project:
    """Where releases are read and written."""

    git: Git
    github: GitHub
    registry: Registry


def commit_line(commit: str) -> str:
    """Return the line that starts the notes of a release."""
    return f"<!-- commit {commit} -->"


@dataclass(frozen=True)
class State:
    """Every release and draft with the commits of the version tags."""

    releases: tuple[Release, ...]
    tags: Mapping[Version, str]

    @classmethod
    def read(cls, project: Project) -> State:
        """Read the state from GitHub and the remote repository.

        ``prune`` may remove a release and its tag after GitHub listed them: one
        without a tag only counts when it is still there.
        """
        listed, tags = project.github.releases(), project.git.released()
        releases = tuple(
            release
            for release in listed
            if release.draft
            or release.version in tags
            or project.github.published(release.version) is not None
        )
        return cls(releases, tags)

    @property
    def published(self) -> dict[Version, Release]:
        """The releases everybody sees."""
        return {
            release.version: release for release in self.releases if not release.draft
        }

    @property
    def drafts(self) -> tuple[Release, ...]:
        """The drafts, the first one created first."""
        return tuple(release for release in self.releases if release.draft)

    @property
    def taken(self) -> set[Version]:
        """Every number that was used or claimed."""
        return {release.version for release in self.releases} | set(self.tags)

    def commit_of(self, release: Release) -> str | None:
        """Return the commit a release or draft is made from."""
        if not release.draft:
            return self.tags.get(release.version)
        match = _COMMIT_LINE.match(release.notes)
        return match[1] if match else None

    def newest(self, channel: Channel) -> Version | None:
        """Return the newest published version of a channel."""
        versions = (v for v in self.published if v.channel == channel)
        return max(versions, default=None)

    def is_superseded(self, git: Git, channel: Channel, commit: str) -> bool:
        """Whether the channel already published something that contains *commit*."""
        newest = self.newest(channel)
        released = self.tags.get(newest) if newest else None
        return (
            released is not None
            and released != commit
            and git.is_ancestor(commit, released)
        )
