"""Publication integrity: a digest mismatch counts only when storage confirms it."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

import pytest
from structlog.testing import capture_logs

from src.runtime.qemu import host
from tests.support.qemu import bare_runtime
from tests.support.waiting import wait_until

MISREAD = "f" * 64


def _published(tmp_path: Path) -> tuple[Path, str]:
    """A publication with a marker that certifies its bytes; returns path, digest."""
    image = tmp_path / "published.qcow2"
    image.write_bytes(b"published image bytes")
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    image.with_suffix(".manifest.json").write_text(
        json.dumps(
            {
                "image_path": str(image.absolute()),
                "size_bytes": image.stat().st_size,
                "sha256": digest,
            }
        )
    )
    return image, digest


class _Reads:
    """Every hash of a publication, and whether its pages were dropped first."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, answer: Callable[[int], str]):
        self.from_storage: list[bool] = []
        self._dropped: set[int] = set()
        self._answer = answer
        real_fadvise = os.posix_fadvise
        real_digest = host.sha256_digest

        def fadvise(fd: int, offset: int, length: int, advice: int) -> None:
            if (offset, length, advice) == (0, 0, os.POSIX_FADV_DONTNEED):
                self._dropped.add(fd)
            real_fadvise(fd, offset, length, advice)

        def digest(stream: BinaryIO) -> str:
            self.from_storage.append(stream.fileno() in self._dropped)
            self._dropped.discard(stream.fileno())
            actual = real_digest(stream)
            return self._answer(len(self.from_storage)) or actual

        monkeypatch.setattr(os, "posix_fadvise", fadvise)
        monkeypatch.setattr(host, "sha256_digest", digest)


def test_a_misread_that_storage_does_not_confirm_keeps_the_image_valid(
    tmp_path, monkeypatch
):
    """E-SMOKE-1: one flipped bit while hashing must not retire a good image."""
    r = bare_runtime(tmp_path)
    image, digest = _published(tmp_path)
    reads = _Reads(monkeypatch, lambda read: MISREAD if read == 1 else "")
    with capture_logs() as logs:
        manifest = r._verify_publication(image, {})
    assert manifest is not None
    assert manifest["sha256"] == digest
    # The confirmation read the bytes storage holds, past the page cache.
    assert reads.from_storage == [False, True]
    cached = r._publication_hash_cache[str(image.absolute())]
    assert (cached.sha256, cached.stored) == (digest, True)
    misreads = [
        entry for entry in logs if entry["event"] == "image_publication_misread"
    ]
    assert misreads == [
        {
            "event": "image_publication_misread",
            "log_level": "warning",
            "path": str(image),
            "misread_sha256": MISREAD,
            "sha256": digest,
        }
    ]
    # The confirmed digest serves the next verification without a read.
    assert r._verify_publication(image, {}) == manifest
    assert reads.from_storage == [False, True]


def test_a_mismatch_that_storage_confirms_fails(tmp_path, monkeypatch):
    r = bare_runtime(tmp_path)
    image, digest = _published(tmp_path)
    reads = _Reads(monkeypatch, lambda _read: MISREAD)
    with capture_logs() as logs, pytest.raises(ValueError, match="differs from"):
        r._verify_publication(image, {})
    assert reads.from_storage == [False, True]
    cached = r._publication_hash_cache[str(image.absolute())]
    assert (cached.sha256, cached.stored) == (MISREAD, True)
    assert not [
        entry for entry in logs if entry["event"] == "image_publication_misread"
    ]
    # A confirmed mismatch is not read again while the file stays unchanged.
    with pytest.raises(ValueError, match=f"sha256 {MISREAD} differs from .* {digest}"):
        r._verify_publication(image, {})
    assert reads.from_storage == [False, True]


def test_a_changed_publication_fails_both_reads(tmp_path, monkeypatch):
    r = bare_runtime(tmp_path)
    image, digest = _published(tmp_path)
    reads = _Reads(monkeypatch, lambda _read: "")
    assert r._verify_publication(image, {}) is not None
    assert reads.from_storage == [False]
    before = image.stat()

    def replaced() -> bool:
        # Same size and mtime, other bytes; the ctime moves once the coarse
        # clock ticks and tells the cache.
        image.write_bytes(b"PUBLISHED image bytes")
        os.utime(image, ns=(before.st_atime_ns, before.st_mtime_ns))
        return image.stat().st_ctime_ns != before.st_ctime_ns

    assert wait_until(replaced, interval=0.001)
    changed = hashlib.sha256(image.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match=f"sha256 {changed} differs from .* {digest}"):
        r._verify_publication(image, {})
    assert reads.from_storage == [False, False, True]


def test_a_matching_publication_is_read_once(tmp_path, monkeypatch):
    r = bare_runtime(tmp_path)
    image, digest = _published(tmp_path)
    reads = _Reads(monkeypatch, lambda _read: "")
    for _verification in range(2):
        manifest = r._verify_publication(image, {})
        assert manifest is not None
        assert manifest["sha256"] == digest
    assert reads.from_storage == [False]
    cached = r._publication_hash_cache[str(image.absolute())]
    assert (cached.sha256, cached.stored) == (digest, False)
