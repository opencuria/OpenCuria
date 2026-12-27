"""GitHub's side of a release, through ``gh api``: releases, files and packages."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property
from pathlib import Path
from typing import cast

from release.tools import ReleaseError, run
from release.versions import Version

_PAGE = "per_page=100"


def _record(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ReleaseError(f"GitHub answered something unexpected: {value!r:.200}")
    return cast("dict[str, object]", value)


def _records(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        raise ReleaseError(f"GitHub answered something unexpected: {value!r:.200}")
    return [_record(item) for item in cast("list[object]", value)]


@dataclass(frozen=True)
class Asset:
    """A file of a release."""

    number: int
    name: str
    size: int
    #: ``sha256:...`` as GitHub computed it; empty while it did not.
    digest: str
    uploaded: bool


@dataclass(frozen=True)
class Release:
    """A release or, invisible to everybody else, its draft."""

    number: int
    version: Version
    draft: bool
    notes: str
    assets: tuple[Asset, ...]


@dataclass(frozen=True)
class PackageVersion:
    """A manifest in the container registry with the tags that name it."""

    number: int
    digest: str
    tags: frozenset[str]
    changed_at: datetime


def _asset(data: Mapping[str, object]) -> Asset:
    return Asset(
        cast("int", data["id"]),
        str(data["name"]),
        cast("int", data["size"]),
        str(data.get("digest") or ""),
        data["state"] == "uploaded",
    )


def _release(data: Mapping[str, object]) -> Release | None:
    """Read a release; None for one whose tag is no version."""
    version = Version.of_tag(str(data["tag_name"]))
    if version is None:
        return None
    assets = tuple(_asset(item) for item in _records(data["assets"]))
    number = cast("int", data["id"])
    return Release(
        number, version, bool(data["draft"]), str(data["body"] or ""), assets
    )


@dataclass(frozen=True)
class GitHub:
    """The repository ``owner/name`` and the packages of its owner."""

    repository: str

    @property
    def _releases(self) -> str:
        return f"repos/{self.repository}/releases"

    def _get(self, path: str) -> list[dict[str, object]]:
        """Read every page of a list."""
        arguments = ["gh", "api", "--paginate", "--slurp", path]
        pages: object = json.loads(run(arguments, repeat=True))
        if not isinstance(pages, list):
            raise ReleaseError(f"GitHub answered no list for {path}")
        return [item for page in cast("list[object]", pages) for item in _records(page)]

    def _send(
        self, method: str, path: str, body: Mapping[str, object], *, repeat: bool
    ) -> dict[str, object]:
        """Create or change something and return its new state."""
        header = "Content-Type: application/json"
        arguments = [
            "gh",
            "api",
            "--method",
            method,
            "-H",
            header,
            "--input",
            "-",
            path,
        ]
        answer = run(arguments, stdin=json.dumps(body).encode(), repeat=repeat)
        return _record(json.loads(answer))

    def _delete(self, path: str) -> None:
        """Delete something; what is gone already is fine."""
        arguments = ["gh", "api", "--method", "DELETE", path]
        run(arguments, repeat=True, absent="HTTP 404")

    # -- releases ----------------------------------------------------------------

    def releases(self) -> list[Release]:
        """Return every release and draft, the first one created first."""
        found = (_release(item) for item in self._get(f"{self._releases}?{_PAGE}"))
        return sorted(
            (release for release in found if release is not None),
            key=lambda release: release.number,
        )

    def published(self, version: Version) -> Release | None:
        """Return a published release, also one the list of all still lacks."""
        path = f"{self._releases}/tags/{version.tag}"
        answer = run(["gh", "api", path], repeat=True, absent="HTTP 404")
        return _release(_record(json.loads(answer))) if answer else None

    def refresh(self, release: Release) -> Release:
        """Read the current state of a release or draft."""
        path = f"{self._releases}/{release.number}"
        current = _release(_record(json.loads(run(["gh", "api", path], repeat=True))))
        if current is None:
            raise ReleaseError(f"The release {release.version} has another tag now")
        return current

    def create_draft(self, version: Version, notes: str) -> Release:
        """Create a draft. It names no commit: the tag does, once it is published."""
        fields = {
            "tag_name": version.tag,
            "name": f"OpenCuria {version}",
            "body": notes,
            "draft": True,
            "prerelease": version.channel == "dev",
        }
        # Not repeated: a lost answer would leave a second draft.
        created = _release(self._send("POST", self._releases, fields, repeat=False))
        if created is None:
            raise ReleaseError(f"GitHub created no draft for {version}")
        return created

    def change(self, release: Release, **fields: object) -> None:
        """Change fields of a release, such as its notes."""
        path = f"{self._releases}/{release.number}"
        self._send("PATCH", path, fields, repeat=True)

    def publish(self, release: Release) -> None:
        """Make a draft visible. Its tag has to exist, or GitHub creates one on main."""
        latest = "true" if release.version.channel == "main" else "false"
        self.change(
            release,
            draft=False,
            prerelease=release.version.channel == "dev",
            make_latest=latest,
        )

    def delete(self, release: Release) -> None:
        """Delete a release or a draft with its files; the tag stays."""
        self._delete(f"{self._releases}/{release.number}")

    # -- files -------------------------------------------------------------------

    def replace_files(self, draft: Release, files: Mapping[str, Path]) -> None:
        """Make *files* the files of a draft."""
        for asset in draft.assets:
            self._delete(f"{self._releases}/assets/{asset.number}")
        for name, path in files.items():
            url = (
                f"https://uploads.github.com/{self._releases}/{draft.number}/assets"
                f"?name={name}"
            )
            header = "Content-Type: application/octet-stream"
            # Not repeated: an interrupted upload keeps the name, and only a new run
            # removes it.
            run(
                [
                    "gh",
                    "api",
                    "--method",
                    "POST",
                    "-H",
                    header,
                    "--input",
                    str(path),
                    url,
                ]
            )

    def download(self, release: Release, name: str) -> bytes:
        """Return a file of a release."""
        number = next((a.number for a in release.assets if a.name == name), None)
        if number is None:
            raise ReleaseError(f"The release {release.version} has no {name}")
        header = "Accept: application/octet-stream"
        path = f"{self._releases}/assets/{number}"
        return run(["gh", "api", "-H", header, path], repeat=True)

    # -- container packages ----------------------------------------------------------

    @cached_property
    def _packages(self) -> str:
        """Where the owner's packages are; a user has them elsewhere."""
        owner = self.repository.partition("/")[0]
        account = _record(json.loads(run(["gh", "api", f"users/{owner}"], repeat=True)))
        kind = "orgs" if account["type"] == "Organization" else "users"
        return f"{kind}/{owner}/packages/container"

    def package_versions(self, name: str) -> list[PackageVersion]:
        """Return every manifest of a container package."""
        found: list[PackageVersion] = []
        for item in self._get(f"{self._packages}/{name}/versions?{_PAGE}"):
            container = _record(_record(item["metadata"])["container"])
            tags = frozenset(
                str(tag) for tag in cast("list[object]", container["tags"])
            )
            number = cast("int", item["id"])
            changed_at = datetime.fromisoformat(str(item["updated_at"]))
            found.append(PackageVersion(number, str(item["name"]), tags, changed_at))
        return found

    def delete_package_version(self, name: str, number: int) -> None:
        """Delete one manifest of a container package."""
        self._delete(f"{self._packages}/{name}/versions/{number}")
