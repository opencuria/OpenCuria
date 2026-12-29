"""The container images of a release, by digest and by tag."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from release.tools import ReleaseError, run

#: The images CI builds, and where it pushes them.
IMAGES = ("backend", "webapp", "push-proxy")
REGISTRY = "ghcr.io/opencuria"

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_INSPECT = '{"manifest":{{json .Manifest}},"platforms":{{json .Image}}}'
_VERSION_LABEL = "org.opencontainers.image.version"
_REVISION_LABEL = "org.opencontainers.image.revision"


def reference(image: str, digest: str) -> str:
    """Return the only form in which a release names an image.

    Raises:
        ReleaseError: *digest* is none.
    """
    if not _DIGEST.fullmatch(digest):
        raise ReleaseError(f"{digest!r} is not a digest of the image {image}")
    return f"{REGISTRY}/{image}@{digest}"


@dataclass(frozen=True)
class Image:
    """A pushed image: an index over its platforms."""

    digest: str
    #: The manifests of the platforms and their provenance.
    parts: tuple[str, ...]
    #: The version and the commit every platform was built from; empty when the
    #: platforms do not agree or name none.
    version: str
    revision: str


def _label(platforms: Mapping[str, object], label: str) -> str:
    """Return the value every platform of an image has for *label*."""
    # One platform alone is not listed below its name.
    images = [platforms] if "config" in platforms else list(platforms.values())
    values: set[str] = set()
    for image in images:
        config = cast("dict[str, dict[str, object]]", image).get("config") or {}
        labels = cast("dict[str, object]", config.get("Labels") or {})
        values.add(str(labels.get(label, "")))
    return values.pop() if len(values) == 1 else ""


class Registry:
    """The registry of the images, through ``docker buildx imagetools``."""

    def inspect(self, name: str) -> Image | None:
        """Read what a tag or digest names (``backend:dev``); None without it."""
        argv = ["docker", "buildx", "imagetools", "inspect", f"{REGISTRY}/{name}"]
        output = run([*argv, "--format", _INSPECT], repeat=True, absent="not found")
        if not output:
            return None
        document = cast("dict[str, dict[str, object]]", json.loads(output))
        manifest = document["manifest"]
        parts = cast("list[dict[str, object]]", manifest.get("manifests") or [])
        platforms = document["platforms"]
        return Image(
            str(manifest["digest"]),
            tuple(str(part["digest"]) for part in parts),
            _label(platforms, _VERSION_LABEL),
            _label(platforms, _REVISION_LABEL),
        )

    def tag(self, image: str, source: str, names: list[str]) -> None:
        """Let tags of *image* name the pushed image *source* (by digest)."""
        tags = [part for name in names for part in ("-t", f"{REGISTRY}/{image}:{name}")]
        run(["docker", "buildx", "imagetools", "create", *tags, source], repeat=True)
