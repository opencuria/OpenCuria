"""Codex package downloads: trust, size caps, redirects and atomic publication."""

from __future__ import annotations

import hashlib

import pytest

from src.runtime.artifacts import codex_artifact as codex
from src.runtime.artifacts import spec as artifacts
from src.runtime.artifacts.manager import RuntimeArtifactManager
from src.runtime.artifacts.spec import ArtifactProvisionError
from tests.runtime.artifacts.codex_fixtures import TARGET, WINDOWS_TARGET
from tests.support.runtime import no_runtime, no_workspace


class DownloadResponse:
    def __init__(self, status, *, headers=None, payload=b"release"):
        self.status = status
        self.headers = headers or {}
        self.payload = payload
        self.content = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def iter_chunked(self, _size):
        yield self.payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", ["digest", "size", "oversize", "redirect", "source"]
)
async def test_codex_download_trust_caps_and_atomic_failure(
    setup_codex, tmp_path, monkeypatch, failure
):
    manager, _, _ = setup_codex
    url = codex.manifest_entry()["platforms"]["linux-x64"]["url"]
    destination = tmp_path / "download.tar.gz"
    payload = b"release"
    size = len(payload)
    digest = hashlib.sha256(payload).hexdigest()
    responses = [DownloadResponse(200, payload=payload)]
    if failure == "digest":
        digest = "0" * 64
    elif failure == "size":
        size -= 1
    elif failure == "oversize":
        size = codex.TARGETS[TARGET].max_archive_size + 1
    elif failure == "redirect":
        responses = [
            DownloadResponse(
                302, headers={"Location": "https://attacker.invalid/asset"}
            )
        ]
    elif failure == "source":
        url = (
            "https://github.com/attacker/codex/releases/download/latest/package.tar.gz"
        )

    class Session:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def get(self, url, *, allow_redirects):
            assert not allow_redirects
            return responses.pop(0)

    monkeypatch.setattr(artifacts.aiohttp, "ClientSession", Session)
    with pytest.raises(ArtifactProvisionError):
        await RuntimeArtifactManager._download(manager, url, size, digest, destination)
    assert not destination.exists()
    assert not list(tmp_path.glob(".download-*"))


@pytest.mark.asyncio
async def test_codex_download_official_redirect_and_verified_atomic_publish(
    setup_codex, tmp_path, monkeypatch
):
    manager, _, _ = setup_codex
    url = codex.manifest_entry()["platforms"]["linux-x64"]["url"]
    asset = "https://release-assets.githubusercontent.com/github-production-release-asset/asset?signature=pinned"
    payload = b"verified official asset fixture"
    responses = [
        DownloadResponse(302, headers={"Location": asset}),
        DownloadResponse(200, payload=payload),
    ]
    seen = []

    class Session:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def get(self, source, *, allow_redirects):
            assert not allow_redirects
            seen.append(source)
            return responses.pop(0)

    monkeypatch.setattr(artifacts.aiohttp, "ClientSession", Session)
    destination = tmp_path / "download.tar.gz"
    await RuntimeArtifactManager._download(
        manager, url, len(payload), hashlib.sha256(payload).hexdigest(), destination
    )
    assert seen == [url, asset]
    assert destination.read_bytes() == payload
    assert destination.stat().st_mode & 0o777 == 0o600


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url_target", "size_target", "allowed"),
    [
        (WINDOWS_TARGET, WINDOWS_TARGET, True),
        (WINDOWS_TARGET, "limit", False),
        (TARGET, WINDOWS_TARGET, False),
    ],
)
async def test_codex_download_cap_is_per_target(
    tmp_path, monkeypatch, url_target, size_target, allowed
):
    url = codex.package_url(url_target)
    size = (
        codex.TARGETS[WINDOWS_TARGET].max_archive_size + 1
        if size_target == "limit"
        else codex.TARGETS[size_target].size
    )
    manager = RuntimeArtifactManager(no_workspace, no_runtime, tmp_path / "state")
    reached = []

    def session(**_kwargs):
        reached.append(True)
        raise RuntimeError("network not available in tests")

    monkeypatch.setattr(artifacts.aiohttp, "ClientSession", session)
    with pytest.raises(ArtifactProvisionError) as failure:
        await manager._download(url, size, "0" * 64, tmp_path / "download")
    assert bool(reached) is allowed
    if not allowed:
        assert "outside the allowed limit" in str(failure.value)
