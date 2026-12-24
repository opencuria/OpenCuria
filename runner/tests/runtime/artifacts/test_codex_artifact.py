"""Pinned standalone Codex packages: provisioning, hostile archives, local installs."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import shutil
import tarfile
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from src.runtime.agent_env import isolated_agent_env_preamble
from src.runtime.artifacts import codex_artifact as codex
from src.runtime.artifacts import spec as artifacts
from src.runtime.artifacts.manager import RuntimeArtifactManager
from src.runtime.artifacts.spec import ArtifactProvisionError
from src.runtime.guest_paths import guest_temp_path
from src.runtime.managed_process import ProcessLaunch, managed_argv, managed_close_argv
from tests.runtime.artifacts.codex_fixtures import (
    LINUX_FILES,
    TARGET,
    WINDOWS_TARGET,
    LocalPackageRuntime,
    package_bytes,
    set_aside,
)
from tests.support.local_runtime import pipes
from tests.support.runtime import no_runtime, no_workspace, running, runtime_of
from tests.support.streams import current_token

REAL_PACKAGE = Path(
    os.environ.get(
        "OPENCURIA_TEST_CODEX_PACKAGE",
        Path(__file__).resolve().parents[4]
        / ".opencuria/codex-test-runtime/package.tar.gz",
    )
)


@pytest.mark.asyncio
async def test_codex_package_install_cache_verify_and_poison_replacement(setup_codex):
    manager, runtime, _ = setup_codex
    workspace = uuid.uuid4()
    result = await manager.ensure_runtime_artifact(workspace, "codex-agent", "0.179.0")
    assert result == {
        "ok": True,
        "path": (
            f"{manager._guest_runtime_root}/codex-agent/0.179.0/bin/codex-app-server"
        ),
        "version": "0.179.0",
        "platform": "linux-x64",
    }
    installed = Path(result["path"]).parent.parent
    assert all(not source.exists() for source in runtime.uploads)
    assert (
        await manager.ensure_runtime_artifact(workspace, "codex-agent", "0.179.0")
        == result
    )
    manager._download.assert_awaited_once()
    # The second start found the package intact: nothing was uploaded again.
    assert len(runtime.uploads) == 1
    assert len(list(installed.rglob("*"))) == len(LINUX_FILES | codex.DIRECTORIES)
    hashes = codex.inspect_package(
        next((manager._state_dir / "artifacts").rglob("package.tar.gz")), TARGET
    )
    codex.verify_tree(installed, hashes)
    helper = installed / "codex-path/rg"
    helper.chmod(0o755)
    helper.write_text("poisoned executable")
    helper.chmod(0o555)
    with helper.open("rb") as poisoned:
        assert (
            await manager.ensure_runtime_artifact(workspace, "codex-agent", "0.179.0")
            == result
        )
        # The poisoned package was renamed aside, never overwritten or followed,
        # and deleted after the fresh copy verified.
        assert os.fstat(poisoned.fileno()).st_nlink == 0
        assert poisoned.read() == b"poisoned executable"
    codex.verify_tree(installed, hashes)
    assert not set_aside(installed)
    manager._download.assert_awaited_once()


@pytest.mark.asyncio
async def test_codex_corrupt_cache_redownloaded_and_symlink_not_followed(
    setup_codex, tmp_path
):
    manager, runtime, _ = setup_codex

    async def ensure_in_a_new_guest() -> None:
        guest = Path(manager._guest_runtime_root)
        if await asyncio.to_thread(guest.exists):
            await asyncio.to_thread(guest.rename, tmp_path / uuid.uuid4().hex)
        await manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "0.179.0")

    await ensure_in_a_new_guest()
    cached = next((manager._state_dir / "artifacts").rglob("package.tar.gz"))
    cached.write_bytes(b"corrupt")
    # A guest that holds the verified package needs no cache at all.
    await manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "0.179.0")
    assert (manager._download.await_count, len(runtime.uploads)) == (1, 1)
    await ensure_in_a_new_guest()
    target = tmp_path / "untouched"
    target.write_bytes(b"keep")
    cached.unlink()
    cached.symlink_to(target)
    await ensure_in_a_new_guest()
    assert not cached.is_symlink()
    assert target.read_bytes() == b"keep"
    assert manager._download.await_count == 3


@pytest.mark.asyncio
async def test_codex_guest_config_path_and_artifact_symlinks_rejected(
    setup_codex, tmp_path
):
    manager, _, _ = setup_codex
    guest = Path(manager._guest_runtime_root)
    guest.parent.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    await asyncio.to_thread(guest.symlink_to, elsewhere, target_is_directory=True)
    with pytest.raises(ArtifactProvisionError):
        await manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "0.179.0")
    assert not list(elsewhere.iterdir())
    await asyncio.to_thread(guest.unlink)
    result = await manager.ensure_runtime_artifact(
        uuid.uuid4(), "codex-agent", "0.179.0"
    )
    helper = Path(result["path"]).parent.parent / "codex-path/rg"
    helper.parent.chmod(0o755)
    helper.unlink()
    linked = tmp_path / "linked"
    linked.write_text("keep")
    helper.symlink_to(linked)
    # A linked package file is replaced; the link itself is never followed.
    await manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "0.179.0")
    assert not helper.is_symlink()
    assert linked.read_text() == "keep"
    assert not set_aside(helper.parent.parent)


@pytest.mark.asyncio
async def test_codex_cache_directory_symlink_rejected(setup_codex, tmp_path):
    manager, _, _ = setup_codex
    manager._state_dir.mkdir()
    (manager._state_dir / "artifacts").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ArtifactProvisionError, match="unsafe"):
        await manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "0.179.0")
    manager._download.assert_not_awaited()


@pytest.mark.asyncio
async def test_codex_rejects_mutable_version_and_recreated_guest(setup_codex):
    manager, runtime, info = setup_codex
    with pytest.raises(ValueError, match="Unapproved"):
        await manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "latest")

    def change_guest(argv: list[str]) -> None:
        if argv[0] == "python3":
            info.instance_id = "new-guest"

    runtime.after_command = change_guest
    with pytest.raises(ArtifactProvisionError, match="Workspace changed"):
        await manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "0.179.0")


@pytest.mark.asyncio
async def test_codex_cancelled_upload_settles_and_cleans(setup_codex):
    manager, runtime, _ = setup_codex
    runtime.upload_gate = asyncio.Event()
    task = asyncio.create_task(
        manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "0.179.0")
    )
    await asyncio.wait_for(runtime.upload_entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    runtime.upload_gate.set()
    await asyncio.wait_for(runtime.cleaned.wait(), 2)
    for _ in range(100):
        if not manager._background_guest_tasks:
            break
        await asyncio.sleep(0.01)
    assert not manager._background_guest_tasks
    assert not any(p.exists() for p in runtime.uploads)


@pytest.mark.parametrize("key", ["version", "platforms"])
def test_codex_manifest_poison_rejected(tmp_path, key):
    manifest = json.loads(artifacts.ARTIFACT_MANIFEST_PATH.read_text())
    manifest["artifacts"]["codex-agent"][key] = "poison"
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest))
    with pytest.raises(RuntimeError, match="integrity"):
        RuntimeArtifactManager(
            no_workspace, no_runtime, tmp_path / "state", manifest_path=path
        )


@pytest.mark.parametrize(
    ("platform", "target"),
    [
        ("linux-x64", TARGET),
        ("linux-x64-musl", TARGET),
        ("linux-arm64", "aarch64-unknown-linux-musl"),
        ("linux-arm64-musl", "aarch64-unknown-linux-musl"),
        ("win32-x64", WINDOWS_TARGET),
    ],
)
def test_codex_official_platform_pins(platform, target):
    entry = codex.manifest_entry()["platforms"][platform]
    spec = codex.TARGETS[target]
    assert codex.target_for_platform(platform) == target
    assert entry["url"].endswith(
        f"rust-v0.179.0/codex-app-server-package-{target}.tar.gz"
    )
    assert (entry["sha256"], entry["size"]) == (spec.sha256, spec.size)
    assert entry["size"] <= spec.max_archive_size
    assert entry["size"] <= artifacts.ARTIFACT_MAX_DOWNLOAD_SIZE


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("../escape", tarfile.REGTYPE),
        ("/absolute", tarfile.REGTYPE),
        ("bin/../escape", tarfile.REGTYPE),
        ("bin/codex-app-server", tarfile.REGTYPE),
        ("extra", tarfile.REGTYPE),
        ("link", tarfile.SYMTYPE),
        ("link", tarfile.LNKTYPE),
        ("device", tarfile.CHRTYPE),
        ("fifo", tarfile.FIFOTYPE),
    ],
)
def test_codex_rejects_hostile_archive_entries(tmp_path, name, kind):
    member = tarfile.TarInfo(name)
    member.type = kind
    member.size = 1 if kind == tarfile.REGTYPE else 0
    member.linkname = (
        "/etc/passwd" if kind in {tarfile.SYMTYPE, tarfile.LNKTYPE} else ""
    )
    path = tmp_path / "package.tar.gz"
    path.write_bytes(package_bytes(extra=member))
    with pytest.raises(ValueError, match="Unexpected Codex archive entry"):
        codex.inspect_package(path, TARGET)
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize(
    "change", ["target", "missing", "missing_executor", "size", "metadata"]
)
def test_codex_rejects_wrong_layout_target_and_bombs(tmp_path, monkeypatch, change):
    kwargs = {"target": "aarch64-unknown-linux-musl"} if change == "target" else {}
    if change == "missing":
        kwargs["omit"] = "codex-resources/bwrap"
    if change == "missing_executor":
        kwargs["omit"] = "bin/codex-exec-server"
    if change == "size":
        monkeypatch.setitem(
            codex.TARGETS,
            TARGET,
            dataclasses.replace(codex.TARGETS[TARGET], max_package_size=10),
        )
    payload = package_bytes(**kwargs)
    if change == "metadata":
        # A regular helper cannot replace the mandatory package metadata.
        payload = package_bytes(omit="codex-package.json")
    path = tmp_path / "package.tar.gz"
    path.write_bytes(payload)
    with pytest.raises(
        ValueError,
        match=r"exceeds size limit|Incomplete Codex package|Invalid Codex package metadata",
    ):
        codex.inspect_package(path, TARGET)


async def _install_real_package(
    tmp_path: Path,
) -> tuple[RuntimeArtifactManager, LocalPackageRuntime, dict[str, Any]]:
    """Install the pinned release bytes into a local guest directory."""
    runtime = LocalPackageRuntime()
    manager = RuntimeArtifactManager(
        running("real-local-guest"),
        runtime_of(runtime),
        tmp_path / "state",
        guest_runtime_root=str(tmp_path / "real-guest"),
    )

    async def download(url, expected_size, expected_digest, destination):
        await asyncio.to_thread(shutil.copyfile, REAL_PACKAGE, destination)

    manager._download = AsyncMock(side_effect=download)
    result = await manager.ensure_runtime_artifact(
        uuid.uuid4(), "codex-agent", "0.179.0"
    )
    return manager, runtime, result


async def _initialize_app_server(entrypoint: str, tmp_path: Path) -> Path:
    """Initialize the app-server under managed isolation; return its home."""
    config_root = str(tmp_path / "codex-config")
    config_dir = Path(config_root) / str(uuid.uuid4()) / "config"
    config_dir.mkdir(parents=True)
    home = Path(guest_temp_path("opencuria-agent-home-" + uuid.uuid4().hex))
    env = {"CODEX_HOME": str(config_dir)}
    control = str(tmp_path / "managed-control")
    argv = managed_argv(
        ProcessLaunch(
            command=[entrypoint],
            workdir=str(tmp_path),
            env=env,
            control_path=control,
            expected_token=current_token(),
            process_profile="agent",
            isolated_home=str(home),
        ),
        config_root=config_root,
    )
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    initialize = {
        "id": 1,
        "method": "initialize",
        "params": {"clientInfo": {"name": "runner_contract_test", "version": "1.0"}},
    }
    process_pipes = pipes(process)
    try:
        process_pipes.stdin.write(
            isolated_agent_env_preamble(env, config_root=config_root)
        )
        process_pipes.stdin.write((json.dumps(initialize) + "\n").encode())
        await process_pipes.stdin.drain()
        while True:
            line = await asyncio.wait_for(process_pipes.stdout.readline(), 10)
            assert line, "official app-server exited before initialization"
            message = json.loads(line)
            if message.get("id") == 1:
                assert "result" in message
                assert "error" not in message
                break
        process_pipes.stdin.close()
        assert await asyncio.wait_for(process.wait(), 10) == 0
    finally:
        if process.returncode is None:
            close = await asyncio.create_subprocess_exec(*managed_close_argv(control))
            await close.wait()
            await process.wait()
    return home


@pytest.mark.asyncio
@pytest.mark.skipif(
    not REAL_PACKAGE.is_file(), reason="official package not available locally"
)
async def test_real_codex_package_local_installer_contract(tmp_path):
    """Use all actual pinned release bytes, not a lone binary or mocked installer."""
    spec = codex.TARGETS[TARGET]
    assert (await asyncio.to_thread(REAL_PACKAGE.stat)).st_size == spec.size
    assert await asyncio.to_thread(codex.sha_file, REAL_PACKAGE) == spec.sha256
    manager, runtime, result = await _install_real_package(tmp_path)
    assert await asyncio.to_thread(Path(result["path"]).is_file)
    installed = Path(result["path"]).parent.parent
    codex.verify_tree(
        installed, await asyncio.to_thread(codex.inspect_package, REAL_PACKAGE, TARGET)
    )
    # The installed standalone package also speaks the official protocol under
    # the same managed isolation used by QEMU, with no auth env.
    home = await _initialize_app_server(result["path"], tmp_path)
    assert not await asyncio.to_thread(home.exists)
    # Non-entrypoint bytes are part of the immutable artifact, too.
    helper = installed / "bin/codex-exec-server"
    helper.chmod(0o755)
    with helper.open("r+b") as output:
        output.seek(-1, os.SEEK_END)
        output.write(b"\x01")
    helper.chmod(0o555)
    assert (
        await manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "0.179.0")
        == result
    )
    codex.verify_tree(
        installed, await asyncio.to_thread(codex.inspect_package, REAL_PACKAGE, TARGET)
    )
    assert not set_aside(installed)
    assert all(not source.exists() for source in runtime.uploads)


@pytest.mark.asyncio
async def test_cancelled_guest_operation_is_settled_without_orphan_task(setup_codex):
    manager, _, _ = setup_codex
    entered, finish = asyncio.Event(), asyncio.Event()

    async def operation():
        entered.set()
        await finish.wait()
        return 0, "0.179.0"

    task = asyncio.create_task(manager._complete_guest_operation(operation(), 2))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert manager._background_guest_tasks
    finish.set()
    for _ in range(100):
        if not manager._background_guest_tasks:
            break
        await asyncio.sleep(0.01)
    assert not manager._background_guest_tasks


@pytest.mark.parametrize("existing", ["empty", "poisoned"])
def test_codex_atomic_publication_never_replaces_existing_directory(tmp_path, existing):
    final = tmp_path / "final"
    final.mkdir()
    if existing == "poisoned":
        (final / "poison").write_text("keep")
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "new").write_text("new")
    with pytest.raises(ValueError, match="already exists"):
        codex.publish_directory(stage, final)
    assert stage.exists()
    assert not (final / "new").exists()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("version", "2.1.293"),
        ("signature_sha256", "0" * 64),
        ("release_manifest_sha256", "0" * 64),
        ("signing_fingerprint", "attacker"),
    ],
)
def test_adding_codex_does_not_relax_claude_manifest_trust(tmp_path, field, value):
    manifest = json.loads(artifacts.ARTIFACT_MANIFEST_PATH.read_text())
    manifest["artifacts"]["claude-agent"][field] = value
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest))
    with pytest.raises(RuntimeError, match="integrity"):
        RuntimeArtifactManager(
            no_workspace,
            no_runtime,
            tmp_path / "state",
            manifest_path=path,
        )


@pytest.mark.asyncio
async def test_codex_replaces_extra_installed_entries_and_hardlinks(
    setup_codex, tmp_path
):
    manager, _, _ = setup_codex
    result = await manager.ensure_runtime_artifact(
        uuid.uuid4(), "codex-agent", "0.179.0"
    )
    installed = Path(result["path"]).parent.parent
    installed.chmod(0o755)
    extra = installed / "extra"
    extra.write_text("unexpected")
    installed.chmod(0o555)
    await manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "0.179.0")
    assert not extra.exists()
    assert not set_aside(installed)
    os.link(installed / "codex-path/rg", tmp_path / "unexpected-hardlink")
    await manager.ensure_runtime_artifact(uuid.uuid4(), "codex-agent", "0.179.0")
    assert (installed / "codex-path/rg").stat().st_nlink == 1
    # Deleting the set-aside tree drops only its own link of the shared file.
    assert not set_aside(installed)
    assert (tmp_path / "unexpected-hardlink").stat().st_nlink == 1
