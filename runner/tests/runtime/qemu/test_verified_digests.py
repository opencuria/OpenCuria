"""Digests of intact images: known to the runner's next process, never trusted blindly."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from src.runtime.qemu import verified_digests
from src.runtime.qemu.verified_digests import PublicationDigest, VerifiedDigests

DIGEST = PublicationDigest((1, 2, 3, 4, 5), "a" * 64, stored=True)
OTHER = PublicationDigest((1, 7, 3, 4, 5), "b" * 64, stored=False)


@pytest.fixture
def image(tmp_path: Path) -> str:
    path = tmp_path / "image.qcow2"
    path.touch()
    return str(path)


def _file(state: Path) -> Path:
    return state / "image_digests.json"


def test_the_next_process_knows_what_was_verified(tmp_path, image):
    digests = VerifiedDigests(tmp_path)
    assert digests.known() == {}
    digests.keep(image, DIGEST)
    assert digests.known() == {image: DIGEST}
    assert VerifiedDigests(tmp_path).known() == {image: DIGEST}
    assert _file(tmp_path).stat().st_mode & 0o777 == 0o600


def test_images_that_are_gone_are_forgotten(tmp_path, image):
    digests = VerifiedDigests(tmp_path)
    digests.keep(image, DIGEST)
    other = tmp_path / "other.qcow2"
    other.touch()
    Path(image).unlink()
    digests.keep(str(other), OTHER)
    assert VerifiedDigests(tmp_path).known() == {str(other): OTHER}


def test_a_known_digest_is_not_written_again(tmp_path, image):
    digests = VerifiedDigests(tmp_path)
    digests.keep(image, DIGEST)
    _file(tmp_path).unlink()
    digests.keep(image, DIGEST)
    assert not _file(tmp_path).exists()
    digests.keep(image, OTHER)
    assert VerifiedDigests(tmp_path).known() == {image: OTHER}


def test_another_boot_of_the_host_verifies_again(tmp_path, image, monkeypatch):
    VerifiedDigests(tmp_path).keep(image, DIGEST)
    boot = tmp_path / "boot_id"
    boot.write_text("another boot\n")
    monkeypatch.setattr(verified_digests, "_BOOT_ID", boot)
    digests = VerifiedDigests(tmp_path)
    assert digests.known() == {}
    digests.keep(image, OTHER)
    assert VerifiedDigests(tmp_path).known() == {image: OTHER}


@pytest.mark.parametrize("text", ["", "{", "[]", '{"boot_id": 1}', "\udcff"])
def test_a_damaged_file_only_costs_time(tmp_path, image, text):
    _file(tmp_path).write_text(text, errors="surrogateescape")
    digests = VerifiedDigests(tmp_path)
    assert digests.known() == {}
    digests.keep(image, DIGEST)
    assert VerifiedDigests(tmp_path).known() == {image: DIGEST}


def test_entries_that_are_no_digests_are_left_out(tmp_path, image):
    """Also what a later version adds to the file or an entry is no obstacle."""
    VerifiedDigests(tmp_path).keep(image, DIGEST)
    document = json.loads(_file(tmp_path).read_text())
    entry = document["digests"][image]
    document |= {"schema": 7, "later": True}
    document["digests"] |= {
        image: entry | {"later": 1},
        "/no-object": "x",
        "/no-signature": {"sha256": "c" * 64},
        "/no-digest": {"signature": [1]},
        "/no-numbers": {"signature": ["1"], "sha256": "c" * 64},
    }
    _file(tmp_path).write_text(json.dumps(document))
    assert VerifiedDigests(tmp_path).known() == {image: DIGEST}
    document["digests"] = []
    _file(tmp_path).write_text(json.dumps(document))
    assert VerifiedDigests(tmp_path).known() == {}


def test_a_full_disk_does_not_disturb_the_work(tmp_path, image, monkeypatch):
    digests = VerifiedDigests(tmp_path)

    def full(_source: object, _target: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", full)
    with capture_logs() as logs:
        digests.keep(image, DIGEST)
    assert [entry["event"] for entry in logs] == ["image_digests_not_written"]
    assert digests.known() == {image: DIGEST}
    assert not _file(tmp_path).exists()
