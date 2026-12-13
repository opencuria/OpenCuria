"""The pinned runtime artifacts: Claude release pins, binary names, shipped manifest."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import TypedDict

import pytest

from src.runtime.artifacts import spec as artifacts
from src.runtime.artifacts.manager import RuntimeArtifactManager
from tests.support.runtime import no_runtime, no_workspace


@pytest.mark.parametrize(
    ("platform", "binary"),
    [
        ("linux-x64", "claude"),
        ("linux-arm64-musl", "claude"),
        ("win32-x64", "claude.exe"),
        ("win32-arm64", "claude.exe"),
        ("darwin-win32", "claude"),
    ],
)
def test_only_native_windows_binaries_carry_the_exe_suffix(platform, binary):
    assert artifacts.claude_binary_name(platform) == binary


def test_every_pinned_platform_has_a_shipped_download_of_its_binary():
    shipped = json.loads(artifacts.ARTIFACT_MANIFEST_PATH.read_text("utf-8"))
    platforms = shipped["artifacts"]["claude-agent"]["platforms"]

    assert set(platforms) == set(artifacts.CLAUDE_PLATFORM_PINS)
    for platform, (digest, size) in artifacts.CLAUDE_PLATFORM_PINS.items():
        entry = platforms[platform]
        assert entry["url"].endswith(
            f"/{platform}/{artifacts.claude_binary_name(platform)}"
        )
        assert (entry["sha256"], entry["size"]) == (digest, size)
        assert size <= artifacts.ARTIFACT_MAX_DOWNLOAD_SIZE


# Entries of the signed 2.1.321 release manifest (sha256 pinned in artifacts.py).
class _ReleaseEntry(TypedDict):
    binary: str
    checksum: str
    size: int


CLAUDE_RELEASE_WIN32_X64: _ReleaseEntry = {
    "binary": "claude.exe",
    "checksum": "e6dae5fc45902b15751f2591a02f51760351c4788c5fd8291b3f1443d40c13a4",
    "size": 346487456,
}


def _canonical_claude_spec_hash(manifest: dict[str, object]) -> str:
    canonical = json.loads(json.dumps(manifest))
    canonical["artifacts"]["claude-agent"]["manifest_sha256"] = "x"
    return hashlib.sha256((json.dumps(canonical, indent=2) + "\n").encode()).hexdigest()


def test_shipped_claude_manifest_pins_win32_x64_release_entry(tmp_path):
    manifest = json.loads(artifacts.ARTIFACT_MANIFEST_PATH.read_text("utf-8"))
    entry = manifest["artifacts"]["claude-agent"]
    assert entry["platforms"]["win32-x64"] == {
        "url": "https://downloads.claude.ai/claude-code-releases/2.1.321/win32-x64/claude.exe",
        "sha256": CLAUDE_RELEASE_WIN32_X64["checksum"],
        "size": CLAUDE_RELEASE_WIN32_X64["size"],
    }
    assert artifacts.CLAUDE_PLATFORM_PINS["win32-x64"] == (
        CLAUDE_RELEASE_WIN32_X64["checksum"],
        CLAUDE_RELEASE_WIN32_X64["size"],
    )
    assert artifacts.claude_binary_name("win32-x64") == "claude.exe"
    assert CLAUDE_RELEASE_WIN32_X64["size"] <= artifacts.ARTIFACT_MAX_DOWNLOAD_SIZE
    assert _canonical_claude_spec_hash(manifest) == entry["manifest_sha256"]
    assert entry["manifest_sha256"] == artifacts.CLAUDE_ARTIFACT_SPEC_SHA256
    RuntimeArtifactManager(
        no_workspace, no_runtime, tmp_path / "state"
    )  # The shipped manifest passes the integrity check.


@pytest.mark.skipif(
    not os.environ.get("CLAUDE_TEST_RELEASE_MANIFEST"),
    reason="set CLAUDE_TEST_RELEASE_MANIFEST to the downloaded 2.1.321 manifest.json",
)
def test_claude_pins_match_downloaded_release_manifest():
    raw = Path(os.environ["CLAUDE_TEST_RELEASE_MANIFEST"]).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == artifacts.CLAUDE_RELEASE_MANIFEST_SHA256
    release = json.loads(raw)["platforms"]
    shipped = json.loads(artifacts.ARTIFACT_MANIFEST_PATH.read_text("utf-8"))
    for platform, (digest, size) in artifacts.CLAUDE_PLATFORM_PINS.items():
        binary = artifacts.claude_binary_name(platform)
        assert release[platform] == {
            "binary": binary,
            "checksum": digest,
            "size": size,
        }
        assert shipped["artifacts"]["claude-agent"]["platforms"][platform]["url"] == (
            f"https://downloads.claude.ai/claude-code-releases/2.1.321/{platform}/{binary}"
        )
