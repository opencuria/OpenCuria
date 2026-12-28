"""The last job of CI: completes the draft of a release and publishes it.

It runs once every image and every test is done, never beside another one. Until
the draft is published nothing of the release is visible except, for seconds, its
tag. What follows (the tags of the images and the pointer of the channel) can be
repeated: running the job again for a published release finishes it.
"""

from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from release import pointers
from release.archive import write_archive
from release.github import Release
from release.manifest import MANIFEST, built_images, infrastructure_images, render
from release.project import Project, State
from release.registry import IMAGES, REGISTRY, reference
from release.signatures import KEY_VARIABLE, KEYS, sign, signer, trusted_keys
from release.tools import ReleaseError, notice, say
from release.trust import write_keys
from release.versions import Channel, Version

#: The image tags of a channel; installers from before releases follow them.
CHANNEL_TAGS: Mapping[Channel, list[str]] = {"main": ["latest", "main"], "dev": ["dev"]}
_TRIES = 5


@dataclass(frozen=True)
class Build:
    """What the jobs before this one built from a commit."""

    channel: Channel
    commit: str
    #: The number the images carry; None: they belong to no release.
    version: Version | None
    #: The digest of every image.
    digests: Mapping[str, str]

    @property
    def images(self) -> dict[str, str]:
        """The images by digest.

        Raises:
            ReleaseError: One is missing.
        """
        if set(self.digests) != set(IMAGES):
            raise ReleaseError(
                f"Built {sorted(self.digests)}, but a release needs {sorted(IMAGES)}"
            )
        return {name: reference(name, self.digests[name]) for name in IMAGES}

    @property
    def commit_tag(self) -> str:
        """The image tag of the commit."""
        return self.commit[:7]


def read_digests(directory: Path) -> dict[str, str]:
    """Read the digests the image jobs wrote, one file per image."""
    return {
        path.name: path.read_text(encoding="utf-8").strip()
        for path in directory.iterdir()
    }


def _check_images(project: Project, build: Build) -> None:
    """Make sure the registry has the images, built for this version and commit."""
    for name, image in build.images.items():
        found = project.registry.inspect(image.removeprefix(f"{REGISTRY}/"))
        expected = (str(build.version), build.commit)
        if found is None or (found.version, found.revision) != expected:
            raise ReleaseError(
                f"{image} is not the {name} image of {build.version} ({build.commit})"
            )


def _check_signer(
    project: Project, state: State, version: Version, files: Mapping[str, Path]
) -> None:
    """Make sure that the installations of the release before accept this one.

    For a release of main also those of the one of main before: they get no dev release.

    Raises:
        ReleaseError: They do not trust the key: it became the signing key before a
            release brought it along.
    """
    older = [v for v in state.published if v < version]
    main = [v for v in older if v.channel == version.channel == "main"]
    for before in sorted({max(versions) for versions in (older, main) if versions}):
        commit = state.tags[before]
        project.git.fetch_commits([commit])
        with tempfile.TemporaryDirectory() as directory:
            keys = write_keys(project.git, commit, Path(directory))
            accepted = signer(files[MANIFEST], files[f"{MANIFEST}.sig"], keys)
        if accepted is None:
            raise ReleaseError(
                f"No installation of {before} would accept {version}: {before} does "
                f"not contain the key of the secret {KEY_VARIABLE}. Set the secret to "
                f"a key that {before} contains ({KEYS}/README.md)"
            )


def _write_files(
    project: Project, build: Build, version: Version, key: str, directory: Path
) -> dict[str, Path]:
    """Write the files of the release and return them by name."""
    root = project.git.root
    compose = project.git.read(build.commit, "compose.yml") or ""
    archive = write_archive(version, build.commit, directory, root)
    images = {**build.images, **infrastructure_images(compose)}
    manifest = directory / MANIFEST
    manifest.write_text(
        render(version, build.commit, images, archive, datetime.now(UTC)),
        encoding="utf-8",
    )
    signature = sign(manifest, key, trusted_keys(root))
    return {path.name: path for path in (archive, manifest, signature)}


def _upload(project: Project, draft: Release, files: Mapping[str, Path]) -> Release:
    """Make *files* the files of the draft and return its new state.

    Raises:
        ReleaseError: GitHub holds something else afterwards.
    """
    project.github.replace_files(draft, files)
    current = project.github.refresh(draft)
    held = {asset.name: asset for asset in current.assets}
    for name, path in files.items():
        content = path.read_bytes()
        digest = f"sha256:{hashlib.sha256(content).hexdigest()}"
        asset = held.pop(name, None)
        if (
            asset is None
            or not asset.uploaded
            or asset.size != len(content)
            or asset.digest not in {"", digest}
        ):
            raise ReleaseError(
                f"The upload of {name} is incomplete; run this job again"
            )
    if held:
        raise ReleaseError(
            f"The draft holds unexpected files: {', '.join(sorted(held))}"
        )
    return current


def _publish(
    project: Project, build: Build, state: State, draft: Release, key: str
) -> Release:
    """Complete the draft and make it visible."""
    _check_images(project, build)
    with tempfile.TemporaryDirectory() as directory:
        files = _write_files(project, build, draft.version, key, Path(directory))
        _check_signer(project, state, draft.version, files)
        complete = _upload(project, draft, files)
    project.git.push_tag(draft.version, build.commit)
    project.github.publish(draft)
    say(f"Published {draft.version}")
    return replace(complete, draft=False)


def release_images(project: Project, release: Release) -> dict[str, str]:
    """Return the images of a published release, as it names them."""
    return built_images(project.github.download(release, MANIFEST).decode())


def move_channel(project: Project, release: Release) -> Release:
    """Let the pointer and the image tags of a channel name its newest release.

    *release* was just published or withdrawn. Another job may change the channel
    meanwhile: the tags follow the pointer until both agree. Returns the release the
    channel has now.
    """
    channel = release.version.channel
    for _ in range(_TRIES):
        pointers.update(project, release)
        version = pointers.pointed(project.git, channel)
        current = project.github.published(version) if version else None
        if current is None:
            raise ReleaseError(f"The pointer of {channel} names no release: {version}")
        for name, image in release_images(project, current).items():
            project.registry.tag(name, image, CHANNEL_TAGS[channel])
        if pointers.pointed(project.git, channel) == version:
            say(f"{channel} is {version}")
            return current
    raise ReleaseError(f"The pointer of {channel} changes all the time; run this again")


def _is_overtaken(project: Project, build: Build) -> bool:
    """Whether the tags of the channel name images of a newer commit."""
    tag = CHANNEL_TAGS[build.channel][0]
    found = [project.registry.inspect(f"{name}:{tag}") for name in IMAGES]
    revisions = {image.revision for image in found if image} - {"", build.commit}
    return any(project.git.is_ancestor(build.commit, newer) for newer in revisions)


def _tag_unreleased(project: Project, build: Build, state: State) -> None:
    """Tag the images as before releases existed.

    A channel with a release follows its pointer, and no tag goes back.
    """
    names = [build.commit_tag]
    if state.newest(build.channel) is None and not _is_overtaken(project, build):
        names += CHANNEL_TAGS[build.channel]
    for name, image in build.images.items():
        project.registry.tag(name, image, names)
    say(f"Tagged the images of {build.commit} as {', '.join(names)}")


def publish(project: Project, build: Build, key: str) -> None:
    """Publish the release of *build*, or only move the image tags without one.

    Raises:
        ReleaseError: A step failed; running the job again goes on from there.
    """
    version = build.version
    state = State.read(project)
    if version is None:
        _tag_unreleased(project, build, state)
        return
    release = state.published.get(version)
    if release is None:
        if state.is_superseded(project.git, build.channel, build.commit):
            notice(f"{build.channel} has a newer release: {version} stays unpublished")
            return
        drafts = [d for d in state.drafts if d.version == version]
        if not drafts or state.commit_of(drafts[0]) != build.commit:
            raise ReleaseError(
                f"The draft of {version} for {build.commit} is gone; "
                "run the whole workflow again"
            )
        release = _publish(project, build, state, drafts[0], key)
    for name, image in release_images(project, release).items():
        project.registry.tag(name, image, [str(version), build.commit_tag])
    move_channel(project, release)
