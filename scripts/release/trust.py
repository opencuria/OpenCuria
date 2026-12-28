"""Which releases an installation accepts.

It checks the next release with the keys of the version it runs. Once a key was
replaced, an older installation needs a release on the way: one that the key before
still signed and that brings the new one along (``pointers``).
"""

from __future__ import annotations

import tempfile
from collections.abc import Iterable, Mapping
from functools import cache
from pathlib import Path

from release.git import Git
from release.github import Release
from release.manifest import MANIFEST
from release.project import Project
from release.signatures import KEYS, signer
from release.tools import ReleaseError
from release.versions import Version


def write_keys(git: Git, commit: str, directory: Path) -> dict[Path, str]:
    """Write the public keys of a commit to *directory*: their files and ids."""
    found: dict[Path, str] = {}
    for name, content in git.files(commit, KEYS).items():
        if name.endswith(".pem"):
            path = directory / Path(name).name
            path.write_text(f"{git.read(commit, name)}\n", encoding="utf-8")
            found[path] = content
    return found


class Trust:
    """Reads the keys of releases from their commits, and who signed them."""

    def __init__(
        self,
        project: Project,
        releases: Mapping[Version, Release],
        tags: Mapping[Version, str],
    ) -> None:
        self._project = project
        self._releases = releases
        if untagged := set(releases) - set(tags):
            raise ReleaseError(
                f"The tag of {min(untagged)} is gone: push it again or delete the release"
            )
        self._commits = {version: tags[version] for version in releases}
        project.git.fetch_commits(self._commits.values())
        self._keys = cache(self._read_keys)
        self._signer = cache(self._find_signer)

    def accepts(self, installed: Version, offered: Version) -> bool:
        """Whether an installation of *installed* can verify *offered*."""
        known = self._keys(installed)
        # Only once keys differ it matters which of them signed.
        return self._keys(offered) <= known or self._signer(offered) in known

    def bringing_keys(self, versions: Iterable[Version]) -> set[Version]:
        """Return those of *versions* that give an older one a key it lacks.

        Only one the older installation can verify does that, and the first of them.
        """
        found: list[Version] = []
        ordered = sorted(versions)
        for position, version in enumerate(ordered):
            if any(
                self._brings(version, before)
                and not any(
                    self._brings(stop, before)
                    and self._keys(version) <= self._keys(stop)
                    for stop in found
                    if before < stop
                )
                for before in ordered[:position]
            ):
                found.append(version)
        return set(found)

    def _brings(self, version: Version, before: Version) -> bool:
        lacking = not self._keys(version) <= self._keys(before)
        return lacking and self.accepts(before, version)

    def _read_keys(self, version: Version) -> frozenset[str]:
        files = self._project.git.files(self._commits[version], KEYS)
        return frozenset(files[name] for name in files if name.endswith(".pem"))

    def _find_signer(self, version: Version) -> str:
        github, release = self._project.github, self._releases[version]
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for name in (MANIFEST, f"{MANIFEST}.sig"):
                (folder / name).write_bytes(github.download(release, name))
            keys = write_keys(self._project.git, self._commits[version], folder)
            found = signer(folder / MANIFEST, folder / f"{MANIFEST}.sig", keys)
        if found is None:
            raise ReleaseError(f"None of the keys of {version} signed it")
        return keys[found]
