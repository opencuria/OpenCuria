"""Tests for release.json."""

import hashlib
import json
from datetime import UTC, datetime, timedelta, timezone

import pytest

from release.manifest import built_images, infrastructure_images, render
from release.registry import IMAGES
from release.tools import ReleaseError
from release.versions import Version
from repo_rules.repository import REPO_ROOT

COMPOSE = (REPO_ROOT / "compose.yml").read_text()


def test_the_infrastructure_comes_from_the_one_place_that_pins_it():
    images = infrastructure_images(COMPOSE)

    assert list(images) == ["postgres", "redis", "caddy"]
    for name, image in images.items():
        assert image.startswith(f"docker.io/library/{name}@sha256:")
        assert image.partition("@")[2] in COMPOSE


@pytest.mark.parametrize(
    "compose",
    ["", COMPOSE.replace("redis:7", "valkey:8"), COMPOSE.replace("@sha256:", ":")],
)
def test_an_image_that_is_not_pinned_stops_the_release(compose):
    with pytest.raises(ReleaseError, match="a release needs postgres, redis, caddy"):
        infrastructure_images(compose)


@pytest.mark.parametrize("version", [Version(1, 43), Version(1, 44, 17)])
def test_the_manifest_describes_the_release(tmp_path, version):
    archive = tmp_path / f"opencuria-{version}.tar.gz"
    archive.write_bytes(b"files")
    images = {name: f"ghcr.io/opencuria/{name}@sha256:1" for name in IMAGES}
    noon = datetime(2026, 12, 25, 12, tzinfo=timezone(timedelta(hours=2)))

    text = render(version, "abc", {**images, "caddy": "x"}, archive, noon)

    assert json.loads(text) == {
        "schema": 1,
        "version": str(version),
        "channel": version.channel,
        "commit": "abc",
        "major": 1,
        "released_at": noon.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "images": {**images, "caddy": "x"},
        "files": {
            archive.name: {"sha256": hashlib.sha256(b"files").hexdigest(), "size": 5}
        },
    }
    assert "2026-12-25T10:00:00Z" in text
    assert built_images(text) == images


def test_a_release_from_before_an_image_existed_does_not_name_it():
    text = json.dumps({"images": {"backend": "one", "postgres": "two"}})

    assert built_images(text) == {"backend": "one"}
