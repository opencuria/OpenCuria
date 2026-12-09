#!/usr/bin/env python3
"""Install/reverify the pinned optional Codex test runtime using only stdlib."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import platform
import runpy
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO

ROOT = Path(__file__).resolve().parents[1]
DESTINATION = ROOT / ".opencuria/codex-test-runtime"
#: The runner's stdlib Codex artifact module: pins, package checks, publication.
Codex = dict[str, Any]
#: Hosts of the pinned download URL and of the release assets it redirects to.
DOWNLOAD_HOSTS = frozenset({"github.com"})
RELEASE_ASSET_HOSTS = frozenset(
    {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
)
#: The Linux packages' app-server; it runs from the package root, so argv holds
#: no runtime path.
APP_SERVER = "bin/codex-app-server"


def check_https_url(url: str, hosts: frozenset[str]) -> None:
    """Refuse *url* unless it is plain HTTPS to one of *hosts*."""
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in hosts
        or parsed.username
        or parsed.password
        or parsed.port not in {None, 443}
    ):
        raise ValueError("Unexpected Codex download URL")


class ReleaseHosts(urllib.request.BaseHandler):
    """Permit the download URL and HTTPS redirects to GitHub release asset hosts.

    urllib passes every request, the first and each redirect, through this
    check before it connects.
    """

    def __init__(self, url: str) -> None:
        """Allow *url* itself; every other request must be a release asset."""
        self.url = url

    def https_request(self, request: urllib.request.Request) -> urllib.request.Request:
        """Validate a request before urllib sends it."""
        if request.full_url != self.url:
            check_https_url(request.full_url, RELEASE_ASSET_HOSTS)
        return request

    # A redirect to plain HTTP fails the same check.
    http_request = https_request


def copy_bounded(source: BinaryIO, destination: BinaryIO, limit: int) -> None:
    """Stream no more than the pinned archive size."""
    total = 0
    while block := source.read(1024 * 1024):
        total += len(block)
        if total > limit:
            raise ValueError("Codex archive exceeds its pinned size")
        destination.write(block)


def load_codex() -> tuple[Codex, str]:
    """Return the runner's Codex artifact module and this host's package target."""
    machine = platform.machine().lower()
    if sys.platform != "linux" or machine not in {
        "x86_64",
        "amd64",
        "aarch64",
        "arm64",
    }:
        raise ValueError("Codex test runtime requires Linux x86_64 or aarch64")
    # This module is standalone stdlib: no runner service or Django imports.
    codex = runpy.run_path(str(ROOT / "runner/src/runtime/artifacts/codex_artifact.py"))
    manifest = json.loads(
        (ROOT / "runner/src/runtime/artifact_manifest.json").read_text()
    )["artifacts"]["codex-agent"]
    models = json.loads(
        (ROOT / "backend/apps/harness/engines/codex/models.json").read_text()
    )
    if (
        manifest != codex["manifest_entry"]()
        or models["runtime_version"] != codex["VERSION"]
    ):
        raise ValueError("Codex manifest/catalog version pins disagree")
    target = codex["target_for_platform"](
        "linux-x64" if machine in {"x86_64", "amd64"} else "linux-arm64"
    )
    if codex["target_spec"](target).entrypoint != APP_SERVER:
        raise ValueError("Unexpected Codex app-server path")
    return codex, target


@contextmanager
def install_lock() -> Generator[None, None, None]:
    """Hold the exclusive lock of the install directory."""
    lock = os.open(
        DESTINATION / ".install-lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    try:
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Unsafe test runtime lock")
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield
    finally:
        os.close(lock)


def download(url: str, output: BinaryIO, limit: int) -> None:
    """Stream the official package from GitHub into *output*."""
    check_https_url(url, DOWNLOAD_HOSTS)
    opener = urllib.request.build_opener(ReleaseHosts(url))
    opener.addheaders = [("User-Agent", "OpenCuria-test-setup")]
    with opener.open(url, timeout=60) as source:
        copy_bounded(source, output, limit)


def copy_local(archive_source: Path, output: BinaryIO, limit: int) -> None:
    """Copy a local official archive into *output*."""
    if archive_source.is_symlink() or not archive_source.is_file():
        raise ValueError("Unsafe source archive")
    with archive_source.open("rb") as source:
        copy_bounded(source, output, limit)


def fetch_archive(
    codex: Codex, target: str, archive_source: Path | None, archive: Path
) -> None:
    """Store the approved archive at *archive* once its size, digest and files match."""
    spec = codex["target_spec"](target)
    fd, temporary = tempfile.mkstemp(prefix=".download-", dir=DESTINATION)
    try:
        with os.fdopen(fd, "wb") as output:
            if archive_source is None:
                download(codex["package_url"](target), output, spec.size)
            else:
                copy_local(archive_source, output, spec.size)
            output.flush()
            os.fsync(output.fileno())
        pending = Path(temporary)
        if (
            pending.stat().st_size != spec.size
            or codex["sha_file"](pending) != spec.sha256
        ):
            raise ValueError("Codex archive does not match the approved size/SHA-256")
        codex["inspect_package"](pending, target)
        os.rename(pending, archive)
    finally:
        Path(temporary).unlink(missing_ok=True)


def check_cached_archive(codex: Codex, target: str, archive: Path) -> None:
    """Refuse a cached archive that is not the approved regular file."""
    spec = codex["target_spec"](target)
    if (
        archive.is_symlink()
        or not archive.is_file()
        or archive.stat().st_nlink != 1
        or archive.stat().st_size != spec.size
        or codex["sha_file"](archive) != spec.sha256
    ):
        raise ValueError(
            "Cached Codex archive is unsafe or changed; refusing replacement"
        )


def fill_stage(codex: Codex, target: str, archive: Path, stage: Path) -> None:
    """Extract the package's files into *stage* and make the tree read-only."""
    # No extractall: inspection admits only fixed regular files.
    with tarfile.open(archive, "r:gz") as source:
        for directory in codex["DIRECTORIES"]:
            (stage / directory).mkdir()
        for name in sorted(codex["target_spec"](target).files):
            member = source.extractfile(name)
            if member is None:
                raise ValueError("Changed Codex archive")
            with member as payload, (stage / name).open("xb") as output:
                shutil.copyfileobj(payload, output)
            (stage / name).chmod(0o444 if name.endswith(".json") else 0o555)
    for directory in codex["DIRECTORIES"]:
        (stage / directory).chmod(0o555)
    stage.chmod(0o555)


def remove_stage(codex: Codex, stage: Path) -> None:
    """Delete an unpublished stage (its directories are read-only)."""
    for directory in [stage, *(stage / d for d in codex["DIRECTORIES"])]:
        if directory.exists():
            directory.chmod(0o755)
    shutil.rmtree(stage)


def extract_package(
    codex: Codex, target: str, archive: Path, hashes: dict[str, str], final: Path
) -> None:
    """Publish the verified package tree at *final*."""
    stage = Path(tempfile.mkdtemp(prefix=".package-", dir=DESTINATION))
    try:
        fill_stage(codex, target, archive, stage)
        codex["verify_tree"](stage, hashes)
        codex["publish_directory"](stage, final)
    finally:
        if stage.exists():
            remove_stage(codex, stage)


def check_version(codex: Codex, target: str, final: Path) -> None:
    """Require the installed app-server to report the pinned version."""
    with tempfile.TemporaryDirectory(prefix="opencuria-codex-version-") as home:
        result = subprocess.check_output(
            ["./bin/codex-app-server", "--version"],
            cwd=final,
            env=codex["version_environment"](target, home),
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
    if result.strip() != f"codex-app-server {codex['VERSION']}".encode():
        raise ValueError("Codex executable version mismatch")


def install(archive_source: Path | None) -> Path:
    """Verify the approved archive and every installed file before execution."""
    codex, target = load_codex()
    codex["safe_directory"](DESTINATION, create=True)
    with install_lock():
        archive = DESTINATION / "package.tar.gz"
        if not os.path.lexists(archive):
            fetch_archive(codex, target, archive_source, archive)
        check_cached_archive(codex, target, archive)
        hashes = codex["inspect_package"](archive, target)
        final = DESTINATION / "package"
        if not os.path.lexists(final):
            extract_package(codex, target, archive, hashes, final)
        codex["verify_tree"](final, hashes)
        check_version(codex, target, final)
        return final / APP_SERVER


def main() -> None:
    """Fetch once or verify an existing install; never discover a system CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--archive",
        type=Path,
        help="Seed from a local official archive (same size/SHA-256 checks)",
    )
    args = parser.parse_args()
    try:
        binary = install(args.archive)
    except Exception as exc:
        # Do not expose signed redirect URLs or response bodies in setup logs:
        # the interpreter prints no traceback for SystemExit, chained or not.
        sys.stderr.write(
            f"Codex test setup failed ({type(exc).__name__}); "
            "no unverified runtime executed.\n"
        )
        raise SystemExit(1) from exc
    sys.stdout.write(f"Verified Codex test runtime: {binary}\n")
    sys.stdout.write(f"Verified package archive: {DESTINATION / 'package.tar.gz'}\n")


if __name__ == "__main__":
    main()
