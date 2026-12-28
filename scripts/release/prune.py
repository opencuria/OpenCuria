"""Removes the dev releases nobody needs: all but the newest 50, with their images.

Releases of main stay. A release goes first, then its tag, then its images: what an
interrupted run leaves is found again by the version in tag and image. An image is
only deleted when its own label says that it belongs to the expired version.

The images of a run that failed have no tag, nor have the parts of an image that is
gone. They go once nobody can repeat that run, unless a release names them.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from release import pointers
from release.github import PackageVersion
from release.project import Project, State
from release.publish import CHANNEL_TAGS, release_images
from release.registry import IMAGES
from release.tools import say, warning
from release.trust import Trust
from release.versions import CHANNELS, Version

KEPT = 50
#: The images of a run have no tag until its last job, and GitHub allows to repeat a
#: run for 30 days.
UNTAGGED_FOR = timedelta(days=35)


@dataclass(frozen=True)
class Kept:
    """What a run leaves alone."""

    versions: frozenset[Version]
    #: The newest dev release; whatever is newer is being built.
    newest: Version

    def expired(self, version: Version | None) -> bool:
        """Whether *version* is a dev release that may go."""
        return (
            version is not None
            and version.channel == "dev"
            and version < self.newest
            and version not in self.versions
        )


def _prune_drafts(project: Project, state: State) -> None:
    """Delete the drafts of runs that failed and were overtaken."""
    for draft in state.drafts:
        newest = state.newest(draft.version.channel)
        if newest is None or draft.version > newest:
            continue
        say(f"Deleting the draft of {draft.version}")
        if draft.version in state.tags and draft.version not in state.published:
            project.git.delete_tag(draft.version)
        project.github.delete(draft)


def _named_without_tag(
    project: Project, state: State, present: Iterable[PackageVersion]
) -> set[str]:
    """Return the images of releases whose job failed before it tagged them."""
    tags = {tag for version in present for tag in version.tags}
    return {
        image.partition("@")[2]
        for version, release in state.published.items()
        if str(version) not in tags
        for image in release_images(project, release).values()
    }


def _prune_untagged(project: Project, name: str, state: State) -> None:
    """Delete the images without a tag that no run and no release can use any more.

    The parts of an image that stays have no tag either. With one of them unknown
    nothing is deleted.
    """
    limit = datetime.now(UTC) - UNTAGGED_FOR
    present = project.github.package_versions(name)
    old = {v.digest: v for v in present if not v.tags and v.changed_at < limit}
    named = _named_without_tag(project, state, present) if old else set[str]()
    for entry in present:
        if not old:
            return
        if entry.tags or entry.digest in named:
            image = project.registry.inspect(f"{name}@{entry.digest}")
            if image is None:
                warning(f"{name}@{entry.digest} is gone: no untagged image is deleted")
                return
            for digest in (entry.digest, *image.parts):
                old.pop(digest, None)
    if old:
        say(f"Deleting {len(old)} untagged images of {name}")
    for version in old.values():
        project.github.delete_package_version(name, version.number)


def _prune_image(project: Project, name: str, kept: Kept) -> None:
    """Delete the images of expired versions.

    An image goes before its parts: nobody can read it any more without one of them,
    but parts alone are images without a tag.
    """
    present = project.github.package_versions(name)
    numbers = {version.digest: version.number for version in present}
    channel_tags = {tag for channel in CHANNELS for tag in CHANNEL_TAGS[channel]}
    for entry in present:
        versions = [v for v in map(Version.parse, entry.tags) if v is not None]
        if (
            not versions
            or entry.tags & channel_tags
            or not all(kept.expired(version) for version in versions)
        ):
            continue
        image = project.registry.inspect(f"{name}@{entry.digest}")
        if image is None or image.version not in {str(v) for v in versions}:
            warning(f"{name}@{entry.digest} is not the image of {versions[0]}: kept")
            continue
        say(f"Deleting {name}:{versions[0]}")
        for digest in (entry.digest, *image.parts):
            if digest in numbers:
                project.github.delete_package_version(name, numbers[digest])


def _lacking_first_key(project: Project, state: State) -> set[Version]:
    """Return the last release before the first one of main if that brought a key.

    With it published the pointers lead older installations through the first one. Who
    lacks a key of a later one shows in the releases of main before it: they stay.
    """
    published = state.published
    first = min((v for v in published if v.channel == "main"), default=None)
    before = max((v for v in published if first and v < first), default=None)
    if first is None or before is None:
        return set()
    pair = {before: published[before], first: published[first]}
    brings = Trust(project, pair, state.tags).bringing_keys(pair)
    return {before} if brings else set()


def _prune_releases(project: Project, state: State) -> None:
    """Delete what is older than the newest ``KEPT`` dev releases."""
    newest = state.newest("dev")
    if newest is None:
        return
    published = sorted(v for v in state.published if v.channel == "dev")
    # The pointer may name older ones: a stop, or the newest one not withdrawn.
    head = project.git.pointer_head()
    versions = {*published[-KEPT:]}
    versions |= pointers.named(project.git, head, "version")
    versions |= pointers.named(project.git, head, "stops")
    versions |= _lacking_first_key(project, state)
    kept = Kept(frozenset(versions), newest)
    for version in sorted(set(published) | set(state.tags)):
        if not kept.expired(version):
            continue
        say(f"Deleting {version}")
        if version in state.published:
            project.github.delete(state.published[version])
        project.git.delete_tag(version)
    for name in IMAGES:
        _prune_image(project, name, kept)


def prune(project: Project) -> None:
    """Delete old dev releases and what failed runs left."""
    state = State.read(project)
    _prune_drafts(project, state)
    # While every release of the state is still there to tell its images.
    for name in IMAGES:
        _prune_untagged(project, name, state)
    _prune_releases(project, state)
