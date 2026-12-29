"""Tests for reading and tagging images."""

import json

import pytest

from release import tools
from release.registry import Registry, reference
from release.tests.fakes import FakeGitHub, FakeRegistry, Programs, digest_of
from release.tools import ReleaseError


@pytest.fixture
def programs(monkeypatch, tmp_path):
    programs = Programs(FakeGitHub(tmp_path), FakeRegistry())
    monkeypatch.setattr(tools, "run_program", programs)
    monkeypatch.setattr(tools.shutil, "which", lambda name: name)
    monkeypatch.setattr(tools, "PAUSES", (0.0,))
    return programs


def test_a_release_names_images_by_digest_only():
    digest = digest_of("x")

    assert reference("webapp", digest) == f"ghcr.io/opencuria/webapp@{digest}"
    for wrong in ("latest", digest[:-1], f"{digest}\n", ""):
        with pytest.raises(ReleaseError, match="is not a digest of the image webapp"):
            reference("webapp", wrong)


def test_an_image_tells_its_parts_version_and_commit(programs):
    digest = programs.registry.push("backend", "1.43", "abc")

    image = Registry().inspect(f"backend@{digest}")

    assert image is not None
    assert (image.digest, image.version, image.revision) == (digest, "1.43", "abc")
    assert len(image.parts) == 2


def test_an_image_nobody_pushed_is_none_but_an_outage_is_an_error(programs):
    assert Registry().inspect("backend:dev") is None

    programs.failing["imagetools inspect"] = 9
    with pytest.raises(ReleaseError, match="connection reset"):
        Registry().inspect("backend:dev")


@pytest.mark.parametrize(
    ("platforms", "version"),
    [
        ({"config": {"Labels": {"org.opencontainers.image.version": "1.2"}}}, "1.2"),
        ({"linux/amd64": {"config": {"Labels": None}}}, ""),
        ({"linux/amd64": {"architecture": "amd64"}}, ""),
        (
            {
                "linux/amd64": {
                    "config": {"Labels": {"org.opencontainers.image.version": "1.2"}}
                },
                "linux/arm64": {"config": {}},
            },
            "",
        ),
    ],
)
def test_a_version_counts_only_when_every_platform_has_it(
    programs, monkeypatch, platforms, version
):
    document = json.dumps({"manifest": {"digest": "d"}, "platforms": platforms})
    monkeypatch.setattr(programs.registry, "inspect", lambda _: document)

    image = Registry().inspect("backend:dev")

    assert image is not None
    assert (image.version, image.parts) == (version, ())


def test_tags_move_to_a_pushed_image(programs):
    old = programs.registry.push("backend", "1.0", "a")
    new = programs.registry.push("backend", "1.1", "b")

    for digest in (old, new):
        Registry().tag("backend", reference("backend", digest), ["latest", "main"])

    assert programs.registry.tags == {"backend:latest": new, "backend:main": new}
    with pytest.raises(ReleaseError, match="not found"):
        Registry().tag("backend", reference("backend", digest_of("?")), ["latest"])
