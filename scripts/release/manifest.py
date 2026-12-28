"""``release.json``: the signed description of a release."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from release.registry import IMAGES
from release.tools import ReleaseError
from release.versions import Version

MANIFEST = "release.json"
SCHEMA = 1

#: The services of compose.yml whose images a release brings along.
INFRASTRUCTURE = ("postgres", "redis", "caddy")
_PINNED = re.compile(r"^\s+image: ([a-z]+):[\w.-]+@(sha256:[0-9a-f]{64})$", re.M)


def infrastructure_images(compose: str) -> dict[str, str]:
    """Read the pinned images of ``compose.yml``, the one place that names them.

    Raises:
        ReleaseError: One of them is missing or not pinned by digest.
    """
    found = dict(cast("list[tuple[str, str]]", _PINNED.findall(compose)))
    if set(found) != set(INFRASTRUCTURE):
        raise ReleaseError(
            f"compose.yml pins {', '.join(sorted(found)) or 'nothing'} by digest, "
            f"a release needs {', '.join(INFRASTRUCTURE)}"
        )
    return {name: f"docker.io/library/{name}@{found[name]}" for name in INFRASTRUCTURE}


def render(
    version: Version,
    commit: str,
    images: Mapping[str, str],
    archive: Path,
    released_at: datetime,
) -> str:
    """Return the text of ``release.json``."""
    content = archive.read_bytes()
    document = {
        "schema": SCHEMA,
        "version": str(version),
        "channel": version.channel,
        "commit": commit,
        "major": version.major,
        "released_at": released_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "images": dict(images),
        "files": {
            archive.name: {
                "sha256": hashlib.sha256(content).hexdigest(),
                "size": len(content),
            }
        },
    }
    return json.dumps(document, indent=2) + "\n"


def built_images(text: str) -> dict[str, str]:
    """Return the images of ``release.json`` that CI built.

    A release from before an image existed does not name it.
    """
    images = cast("dict[str, dict[str, str]]", json.loads(text))["images"]
    return {name: images[name] for name in IMAGES if name in images}
