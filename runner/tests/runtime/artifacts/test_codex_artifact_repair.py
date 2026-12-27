"""Invalid Codex packages are set aside and replaced once, never followed."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import shutil
import uuid
from collections.abc import Sequence
from contextlib import redirect_stdout
from pathlib import Path

import pytest
import structlog
from structlog.typing import EventDict

from src.runtime.artifacts import codex_artifact as codex
from src.runtime.artifacts.spec import ArtifactDamagedError, ArtifactProvisionError
from tests.runtime.artifacts.codex_fixtures import (
    TARGET,
    make_codex_setup,
    set_aside,
)
from tests.support.local_runtime import run_guest_command


async def _installed(manager) -> Path:
    result = await manager.ensure_runtime_artifact(
        uuid.uuid4(), "codex-agent", "0.179.0"
    )
    return Path(result["path"]).parent.parent


def _hashes(manager) -> dict[str, str]:
    package = next((manager._state_dir / "artifacts").rglob("package.tar.gz"))
    return codex.inspect_package(package, TARGET)


def _flip_bit(path: Path) -> str:
    path.parent.chmod(0o755)
    path.chmod(0o755)
    data = bytearray(path.read_bytes())
    data[2] ^= 0x10
    path.write_bytes(bytes(data))
    path.chmod(0o555)
    path.parent.chmod(0o555)
    return hashlib.sha256(data).hexdigest()


def _warnings(logs: Sequence[EventDict]) -> list[EventDict]:
    return [entry for entry in logs if entry["log_level"] == "warning"]


@pytest.mark.asyncio
async def test_a_flipped_bit_is_replaced_deleted_and_logged_with_both_hashes(
    setup_codex,
):
    manager, _runtime, _info = setup_codex
    installed = await _installed(manager)
    hashes = _hashes(manager)
    found = _flip_bit(installed / "bin/codex-exec-server")
    workspace_id = uuid.uuid4()

    with (
        (installed / "bin/codex-exec-server").open("rb") as old,
        structlog.testing.capture_logs() as logs,
    ):
        await manager.ensure_runtime_artifact(workspace_id, "codex-agent", "0.179.0")

        # The damaged file was moved with its tree, never written, then deleted.
        assert os.fstat(old.fileno()).st_nlink == 0
        assert hashlib.sha256(old.read()).hexdigest() == found

    codex.verify_tree(installed, hashes)
    assert not set_aside(installed)
    assert _warnings(logs) == [
        {
            "event": "runtime_artifact_replaced",
            "log_level": "warning",
            "workspace_id": str(workspace_id),
            "artifact_id": "codex-agent",
            "version": "0.179.0",
            "platform": "linux-x64",
            "reason": "hash_mismatch",
            "file": "bin/codex-exec-server",
            "expected_sha256": hashes["bin/codex-exec-server"],
            "found_sha256": found,
        }
    ]


@pytest.mark.asyncio
async def test_a_valid_package_stays_untouched_without_a_report(setup_codex):
    manager, _runtime, _info = setup_codex
    installed = await _installed(manager)
    inode = installed.stat().st_ino

    with structlog.testing.capture_logs() as logs:
        await manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "0.179.0")

    assert installed.stat().st_ino == inode
    assert not set_aside(installed)
    assert not _warnings(logs)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["symlink", "file"])
async def test_a_package_of_the_wrong_type_is_replaced_unfollowed(
    setup_codex, tmp_path, kind
):
    manager, _runtime, _info = setup_codex
    installed = await _installed(manager)
    hashes = _hashes(manager)
    elsewhere = tmp_path / "elsewhere"
    # Moving a directory to another parent needs write access to it (its "..").
    installed.chmod(0o755)
    installed.rename(elsewhere)
    elsewhere.chmod(0o555)
    if kind == "symlink":
        installed.symlink_to(elsewhere, target_is_directory=True)
    else:
        installed.write_text("not a package")

    await manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "0.179.0")

    codex.verify_tree(installed, hashes)
    if kind == "symlink":
        codex.verify_tree(elsewhere, hashes)
    assert not set_aside(installed)


@pytest.mark.asyncio
async def test_a_linked_runtime_directory_is_still_refused(setup_codex, tmp_path):
    manager, _runtime, _info = setup_codex
    installed = await _installed(manager)
    parent = installed.parent
    moved = tmp_path / "moved-codex-agent"
    parent.rename(moved)
    parent.symlink_to(moved, target_is_directory=True)
    _flip_bit(moved / "0.179.0" / "codex-path/rg")

    with pytest.raises(ArtifactProvisionError) as failure:
        await manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "0.179.0")

    assert not isinstance(failure.value, ArtifactDamagedError)
    assert not set_aside(moved / "0.179.0")


@pytest.mark.asyncio
async def test_an_invalid_fresh_package_fails_once_as_damaged(tmp_path, monkeypatch):
    # Pinned, intact bytes whose app-server still answers another version.
    manager, runtime, _info = make_codex_setup(tmp_path, monkeypatch, version="9.9.9")
    final = Path(manager._guest_runtime_root) / "codex-agent" / "0.179.0"
    final.mkdir(parents=True)
    (final / "leftover").write_text("old")

    with (
        structlog.testing.capture_logs() as logs,
        pytest.raises(ArtifactDamagedError),
    ):
        await manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "0.179.0")

    (failed,) = _warnings(logs)
    assert (failed["event"], failed["reason"]) == (
        "runtime_artifact_replace_failed",
        "extra_file",
    )
    installs = [c for c in runtime.commands if c[0] == "python3" and "install" in c]
    assert len(installs) == 1
    # The set-aside tree and the stage are gone; the next start replaces the
    # published copy whose app-server answered another version.
    assert sorted(p.name for p in final.parent.iterdir()) == [
        ".install-lock",
        "0.179.0",
    ]
    assert not (final / "leftover").exists()
    assert all(not source.exists() for source in runtime.uploads)


@pytest.mark.asyncio
async def test_a_running_program_keeps_its_replaced_package(setup_codex, tmp_path):
    manager, _runtime, _info = setup_codex
    installed = await _installed(manager)
    program = installed / "bin/codex-exec-server"
    started = tmp_path / "started"
    program.parent.chmod(0o755)
    program.chmod(0o755)
    program.write_text(f'#!/bin/sh\n: > "{started}"\nsleep 1\necho alive\n')
    program.chmod(0o555)
    program.parent.chmod(0o555)
    running = await asyncio.create_subprocess_exec(
        str(program), stdout=asyncio.subprocess.PIPE
    )
    try:
        for _ in range(1000):
            if started.exists():
                break
            await asyncio.sleep(0.01)
        assert started.exists()

        await manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "0.179.0")

        output, _ = await asyncio.wait_for(running.communicate(), 10)
        assert (running.returncode, output) == (0, b"alive\n")
        assert not set_aside(installed)
    finally:
        if running.returncode is None:
            running.kill()
            await running.wait()


@pytest.mark.asyncio
async def test_concurrent_guest_installers_both_end_with_a_valid_package(
    setup_codex, tmp_path
):
    manager, _runtime, _info = setup_codex
    installed = await _installed(manager)
    hashes = _hashes(manager)
    _flip_bit(installed / "codex-path/rg")
    package = next((manager._state_dir / "artifacts").rglob("package.tar.gz"))
    digest = hashlib.sha256(package.read_bytes()).hexdigest()
    sources = [tmp_path / f"upload-{index}.tar.gz" for index in range(2)]
    for source in sources:
        shutil.copyfile(package, source)

    results = await asyncio.gather(
        *(
            run_guest_command(
                manager._codex_guest_command(
                    "install", str(source), digest, "linux-x64", hashes
                )
            )
            for source in sources
        )
    )

    assert [result.returncode for result in results] == [0, 0]
    assert sorted(result.stdout.count("invalid ") for result in results) == [0, 1]
    codex.verify_tree(installed, hashes)
    assert not set_aside(installed)
    assert not any(source.exists() for source in sources)


def test_a_package_that_cannot_be_renamed_aside_is_damaged(tmp_path, monkeypatch):
    """Windows refuses to rename a directory whose program still runs."""
    final = tmp_path / "codex-agent" / "0.179.0"
    final.mkdir(parents=True)

    def refuse(_source: Path, _destination: Path) -> None:
        raise PermissionError(13, "in use")

    monkeypatch.setattr(codex, "_rename_noreplace", refuse)
    report = io.StringIO()
    entered = False
    with (
        redirect_stdout(report),
        pytest.raises(codex.DamagedInstallationError),
        codex._set_aside(final, codex.InvalidInstallationError("missing_file")),
    ):
        entered = True

    assert not entered
    assert report.getvalue() == "invalid missing_file - -\n"
    assert final.is_dir()


def _install_request(manager, tmp_path: Path) -> codex._GuestRequest:
    """The install request the runner sends, for the in-process installer."""
    package = next((manager._state_dir / "artifacts").rglob("package.tar.gz"))
    source = tmp_path / "upload.tar.gz"
    shutil.copyfile(package, source)
    return codex._GuestRequest(
        "install",
        source,
        codex.sha_file(source),
        Path(manager._guest_runtime_root),
        TARGET,
        codex.inspect_package(source, TARGET),
    )


@pytest.mark.parametrize("prefix", [codex.SET_ASIDE_PREFIX, codex.STAGE_PREFIX])
@pytest.mark.asyncio
async def test_leftover_trees_go_on_the_next_run_unfollowed(
    setup_codex, tmp_path, prefix
):
    manager, _runtime, _info = setup_codex
    installed = await _installed(manager)
    inode = installed.stat().st_ino
    parent = installed.parent
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("keep")
    outside.chmod(0o555)
    (parent / (prefix + "old")).symlink_to(outside)
    earlier = parent / (prefix + "tree")
    (earlier / "bin").mkdir(parents=True)
    (earlier / "bin" / "file").write_text("x")
    (earlier / "bin").chmod(0o555)
    earlier.chmod(0o555)

    with structlog.testing.capture_logs() as logs:
        await manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "0.179.0")

    assert not list(parent.glob(prefix + "*"))
    assert installed.stat().st_ino == inode
    assert not _warnings(logs)
    assert (outside / "keep").read_text() == "keep"
    assert outside.stat().st_mode & 0o777 == 0o555


@pytest.mark.asyncio
async def test_a_set_aside_package_still_in_use_goes_on_the_next_run(
    setup_codex, tmp_path, monkeypatch
):
    """Windows cannot delete a running program; the next start deletes it."""
    manager, _runtime, _info = setup_codex
    installed = await _installed(manager)
    request = _install_request(manager, tmp_path)
    found = _flip_bit(installed / "codex-path/rg")
    remove_tree = codex._remove_tree

    def in_use(path: Path) -> None:
        if path.name.startswith(codex.SET_ASIDE_PREFIX):
            raise PermissionError(13, "in use")
        remove_tree(path)

    monkeypatch.setattr(codex, "_remove_tree", in_use)
    report = io.StringIO()
    with redirect_stdout(report):
        codex._install(request, installed.parent, installed)

    assert report.getvalue() == f"invalid hash_mismatch codex-path/rg {found}\n"
    codex.verify_tree(installed, request.hashes)
    (aside,) = set_aside(installed)
    assert codex.sha_file(aside / "codex-path/rg") == found
    inode = installed.stat().st_ino
    monkeypatch.setattr(codex, "_remove_tree", remove_tree)

    with redirect_stdout(report):
        codex._install(request, installed.parent, installed)

    assert report.getvalue().count("invalid") == 1
    assert not set_aside(installed)
    assert installed.stat().st_ino == inode


def test_verification_names_the_missing_package_file(tmp_path, monkeypatch):
    monkeypatch.setattr(codex, "cygwin_runtime", lambda: True)
    root = tmp_path / "installed"
    for directory in codex.DIRECTORIES:
        (root / directory).mkdir(parents=True)
    metadata = json.dumps(codex.package_metadata(TARGET)).encode()
    hashes = dict.fromkeys(codex.TARGETS[TARGET].files, "0" * 64)
    hashes["codex-package.json"] = hashlib.sha256(metadata).hexdigest()
    (root / "codex-package.json").write_bytes(metadata)
    (root / "codex-package.json").chmod(0o444)

    with pytest.raises(codex.InvalidInstallationError) as missing:
        codex.verify_tree(root, hashes)

    assert (missing.value.reason, missing.value.relative) == (
        "missing_file",
        "bin/codex-app-server",
    )
