"""Focused integration contracts for the composed runner managers."""

from __future__ import annotations

import asyncio
import dataclasses
import io
import os
import shlex
import tarfile
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.config import RunnerSettings
from src.models import (
    WorkspaceCreation,
    WorkspaceCredentials,
    WorkspaceInfo,
    WorkspaceSetup,
)
from src.runtime.base import PtyHandle, PtyLaunch, WorkspaceConfig
from src.service import WorkspaceService
from src.services.credentials import (
    WORKSPACE_CREDENTIAL_DIR,
    WORKSPACE_CREDENTIAL_ENV_FILE,
)
from src.services.sessions.desktop.lease_store import DesktopLeaseStore


def _make_service(runtime=None) -> WorkspaceService:
    return WorkspaceService(
        runtime=runtime,
        settings=RunnerSettings(),
    )


def _cache_workspace(
    service: WorkspaceService,
    workspace_id: uuid.UUID,
    *,
    instance_id: str = "instance-1",
) -> WorkspaceInfo:
    info = WorkspaceInfo(
        workspace_id=workspace_id,
        instance_id=instance_id,
        status="running",
    )
    service.registry._cache[workspace_id] = info
    return info


async def test_stop_workspace_rejects_missing_instance() -> None:
    service = _make_service(runtime=object())
    workspace_id = uuid.uuid4()
    _cache_workspace(service, workspace_id, instance_id="")
    with pytest.raises(RuntimeError, match="no instance assigned"):
        await service.lifecycle.stop_workspace(workspace_id)


async def test_keyed_lock_maps_retain_manager_locks() -> None:
    service = _make_service()
    workspace_id = uuid.uuid4()
    background = service.background
    background_lock = await background._background_start_lock(workspace_id, "proc")
    assert (
        await background._background_start_lock(workspace_id, "proc") is background_lock
    )
    assert (
        background._background_start_lock_map._locks[(workspace_id, "proc")]
        is background_lock
    )
    assert (
        await background._background_start_lock(workspace_id, "other")
        is not background_lock
    )

    desktop = service.desktop
    desktop_lock = await desktop._desktop_lock(workspace_id)
    assert await desktop._desktop_lock(workspace_id) is desktop_lock
    assert desktop._desktop_lock_map._locks[workspace_id] is desktop_lock
    assert await desktop._desktop_lock(uuid.uuid4()) is not desktop_lock


class _FakePtyRuntime:
    def __init__(self) -> None:
        self.exec_kwargs: dict | None = None
        self.written: list[bytes] = []
        self.resized: list[tuple[int, int]] = []
        self.closed: list[PtyHandle] = []
        self._read = False

    async def workspace_exists(self, instance_id: str) -> bool:
        return True

    async def exec_pty(
        self, instance_id: str, launch: PtyLaunch | None = None
    ) -> PtyHandle:
        self.exec_kwargs = {
            "instance_id": instance_id,
            **dataclasses.asdict(launch or PtyLaunch()),
        }
        return PtyHandle(instance_id=instance_id, handle=object())

    async def pty_read(self, handle: PtyHandle, size: int = 4096) -> bytes:
        if self._read:
            return b""
        self._read = True
        return b"terminal output"

    async def pty_write(self, handle: PtyHandle, data: bytes) -> None:
        self.written.append(bytes(data))

    async def pty_resize(self, handle: PtyHandle, cols: int, rows: int) -> None:
        self.resized.append((cols, rows))

    async def pty_close(self, handle: PtyHandle) -> None:
        handle.closed = True
        self.closed.append(handle)


async def test_terminal_manager_pty_lifecycle_and_unknown_id_error() -> None:
    runtime = _FakePtyRuntime()
    service = _make_service(runtime=runtime)
    workspace_id = uuid.uuid4()
    _cache_workspace(service, workspace_id)
    terminals = service.terminal_manager

    terminal_id = await terminals.start_terminal(workspace_id, cols=100, rows=40)
    assert runtime.exec_kwargs is not None
    assert runtime.exec_kwargs["instance_id"] == "instance-1"
    assert runtime.exec_kwargs["cols"] == 100
    assert runtime.exec_kwargs["rows"] == 40
    assert runtime.exec_kwargs["command"][0] == "/bin/bash"

    await terminals.write_terminal(terminal_id, b"ls\n")
    await terminals.resize_terminal(terminal_id, 120, 50)
    assert runtime.written == [b"ls\n"]
    assert runtime.resized == [(120, 50)]
    assert [chunk async for chunk in terminals.read_terminal(terminal_id)] == [
        b"terminal output"
    ]

    with pytest.raises(ValueError, match="not found"):
        await terminals.write_terminal("missing", b"x")
    await terminals.close_terminal(terminal_id)
    assert terminal_id not in terminals._terminals
    assert len(runtime.closed) == 1
    assert runtime.closed[0].closed


class _ComposedRuntime:
    def __init__(self) -> None:
        self.clone_calls: list[tuple[str, str]] = []
        self.archives: list[tuple[str, str, bytes]] = []

    async def exec_command_wait(
        self,
        instance_id: str,
        command,
        workdir=None,
        env=None,
        *,
        max_output: int,
    ) -> tuple[int, str]:
        return 0, "ok"

    async def create_workspace_from_image_instance(
        self, image_ref: str, config: WorkspaceConfig
    ) -> str:
        self.clone_calls.append((image_ref, config.workspace_id))
        return "cloned-instance"

    async def put_archive(self, instance_id: str, path: str, archive: bytes) -> None:
        self.archives.append((instance_id, path, archive))


async def test_composer_wires_image_credentials() -> None:
    runtime = _ComposedRuntime()
    service = _make_service(runtime=runtime)
    assert service.images._credentials_injector.__self__ is service.credentials

    clone_id = uuid.uuid4()
    (
        cloned,
        credentials_present,
    ) = await service.images.create_workspace_from_image_instance(
        "captured-1",
        clone_id,
        WorkspaceSetup(credentials=WorkspaceCredentials({"TOKEN": "secret"})),
    )
    assert (cloned, credentials_present) == (clone_id, True)
    assert runtime.clone_calls == [("captured-1", str(clone_id))]
    info = service.registry.get_cached(clone_id)
    assert (info.instance_id, info.status, info.credentials_present) == (
        "cloned-instance",
        "running",
        True,
    )
    assert len(runtime.archives) == 1
    with tarfile.open(fileobj=io.BytesIO(runtime.archives[0][2])) as archive:
        env_script = archive.extractfile("env.sh")
        assert env_script is not None
        assert b"export TOKEN=secret" in env_script.read()


async def test_remove_workspace_uses_managed_lifecycle_confirmation() -> None:
    runtime = SimpleNamespace(
        remove_workspace=AsyncMock(),
        get_workspace_status=AsyncMock(
            return_value=SimpleNamespace(instance_id="instance-1", status="removed")
        ),
        workspace_exists=AsyncMock(return_value=False),
    )
    service = _make_service(runtime=runtime)
    workspace_id = uuid.uuid4()
    _cache_workspace(service, workspace_id)

    with tempfile.TemporaryDirectory() as state_dir:
        epoch = "contract-test-epoch"
        store = DesktopLeaseStore(state_dir)
        service.streams.intent_store = SimpleNamespace(
            list_unfinished=AsyncMock(return_value=[]),
            finish_workspace=AsyncMock(),
        )
        service.streams.lease_store = store
        service.streams.epoch = epoch
        service.desktop.configure_leases(
            store, epoch, service.streams.close_owner_streams
        )
        service.streams.close_workspace_streams = AsyncMock(return_value=1)
        service.background.kill_all_background_processes = AsyncMock()
        confirmed = AsyncMock(return_value=True)
        service.streams.confirm_workspace_ended = confirmed

        await service.lifecycle.remove_workspace(workspace_id)

    service.streams.close_workspace_streams.assert_awaited_once_with(
        workspace_id, reason="remove"
    )
    service.background.kill_all_background_processes.assert_awaited_once_with(
        workspace_id, reason="remove"
    )
    runtime.remove_workspace.assert_awaited_once_with("instance-1")
    confirmed.assert_awaited_once_with(workspace_id, "instance-1")
    assert workspace_id not in service.registry._cache
    assert workspace_id not in service.desktop._desktop_sessions


@pytest.mark.asyncio
@pytest.mark.parametrize("clone_exit_code", [0, 7, None])
async def test_create_workspace_clones_with_persistent_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clone_exit_code: int | None
) -> None:
    env_path = tmp_path / "env.sh"
    clone_args = tmp_path / "clone-args"
    git = tmp_path / "git"
    git.write_text(
        "#!/bin/sh\n"
        'test "$GITHUB_TOKEN" = secret || exit 99\n'
        f'printf "%s\\n" "$@" >> {shlex.quote(str(clone_args))}\n'
        "echo clone-output\n"
        'echo "fatal: $3 denied" >&2\n'
        + ("sleep 60\n" if clone_exit_code is None else f"exit {clone_exit_code}\n")
    )
    git.chmod(0o700)

    async def execute(
        instance_id: str,
        command: list[str],
        workdir: str,
        env: dict[str, str] | None = None,
        *,
        max_output: int,
    ) -> tuple[int, str]:
        if "OPENCURIA_STDOUT" not in command[-1]:
            return 0, ""
        assert (instance_id, workdir) == ("instance-1", "/workspace")
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=tmp_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        output, _ = await process.communicate()
        assert process.returncode is not None
        return process.returncode, output.decode()

    async def put_archive(instance_id: str, path: str, content: bytes) -> None:
        with tarfile.open(fileobj=io.BytesIO(content)) as archive:
            env_path.write_bytes(archive.extractfile("env.sh").read())

    class DummyRuntime:
        def __init__(self) -> None:
            self.exec_command_wait = AsyncMock(side_effect=execute)
            self.put_archive = AsyncMock(side_effect=put_archive)

        async def create_workspace(self, config: WorkspaceConfig) -> str:
            return "instance-1"

    runtime = DummyRuntime()
    service = WorkspaceService(
        runtime,
        RunnerSettings(workspace_repo_clone_timeout=0.1),
    )
    service.harness._credential_env_file = str(env_path)
    log = Mock()
    log.bind.return_value = log
    monkeypatch.setattr("src.services.workspace_lifecycle.logger", log)
    repos = [
        "repo 'name'; touch injected",
        "https://deploy:glpat-s3cret@gitlab.example.com/o/r.git",
    ]

    credentials = WorkspaceCredentials(
        env_vars={"GITHUB_TOKEN": "secret", "PATH": f"{tmp_path}:{os.defpath}"},
        ssh_keys=[
            (
                "-----BEGIN OPENSSH PRIVATE KEY-----\n"
                "mock\n-----END OPENSSH PRIVATE KEY-----"
            )
        ],
    )
    workspace_id, credentials_present = await service.lifecycle.create_workspace(
        uuid.uuid4(),
        WorkspaceCreation(
            base_image_path="/images/base.qcow2",
            repos=repos,
            setup=WorkspaceSetup(credentials=credentials),
        ),
    )

    assert credentials_present is True
    runtime.put_archive.assert_awaited_once()
    with tarfile.open(
        fileobj=io.BytesIO(runtime.put_archive.await_args.args[2]), mode="r"
    ) as archive:
        env_file = archive.extractfile("env.sh").read().decode("utf-8")
        ssh_key = archive.extractfile("ssh/id_ed25519").read().decode("utf-8")
    assert "GITHUB_TOKEN=secret" in env_file
    assert "mock" in ssh_key
    assert clone_args.read_text().splitlines() == [
        "clone",
        "--",
        repos[0],
        "clone",
        "--",
        repos[1],
    ]
    assert not (tmp_path / "injected").exists()
    assert service.registry.get_cached(workspace_id).status == "running"
    assert log.warning.call_count == (0 if clone_exit_code == 0 else len(repos))
    if clone_exit_code != 0:
        assert log.warning.call_args.kwargs["output"] == (
            "clone-output\nfatal: https://***@gitlab.example.com/o/r.git denied\n"
        )
    logged = repr([*log.info.call_args_list, *log.warning.call_args_list])
    assert "s3cret" not in logged
    assert "https://***@gitlab.example.com/o/r.git" in logged


@pytest.mark.asyncio
async def test_inject_workspace_credentials_materializes_file_credentials() -> None:
    class DummyRuntime:
        def __init__(self) -> None:
            self.archives: list[tuple[str, str, bytes]] = []
            self.commands: list[list[str]] = []

        async def put_archive(self, instance_id, target_dir, archive_data):
            self.archives.append((instance_id, target_dir, archive_data))

        async def exec_command_wait(
            self, instance_id, command, workdir, *, max_output: int
        ):
            self.commands.append(command)
            return 0, ""

    runtime = DummyRuntime()
    service = WorkspaceService(runtime, RunnerSettings())
    service.credentials.remove_workspace_credentials = AsyncMock()

    credentials = WorkspaceCredentials(
        files=[
            {
                "target_path": "~/.codex/auth.json",
                "content": '{"access_token":"abc"}',
                "mode": 0o600,
            }
        ]
    )
    present = await service.credentials.inject_workspace_credentials(
        runtime, "instance-1", credentials, log=Mock()
    )

    assert present is True
    assert runtime.archives
    assert runtime.archives[0][1] == WORKSPACE_CREDENTIAL_DIR
    archive = runtime.archives[0][2]
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r") as tar:
        assert tar.extractfile("files/credential_1").read() == b'{"access_token":"abc"}'
        install = tar.extractfile("install.sh").read().decode("utf-8")
        env_file = tar.extractfile("env.sh").read().decode("utf-8")
        manifest = tar.extractfile("manifest").read().decode("utf-8")

    assert "~/.codex/auth.json" in install
    assert "install -m 600" in install
    assert (
        WORKSPACE_CREDENTIAL_ENV_FILE.split("/")[-1] in env_file or "PATH=" in env_file
    )
    assert "~/.codex/auth.json" in manifest
    assert any("install.sh" in " ".join(cmd) for cmd in runtime.commands)


@pytest.mark.asyncio
async def test_inject_workspace_credentials_empty_set_returns_false() -> None:
    runtime = Mock()
    runtime.exec_command_wait = AsyncMock(return_value=(0, ""))
    service = WorkspaceService(runtime, RunnerSettings())
    service.credentials.remove_workspace_credentials = AsyncMock()

    present = await service.credentials.inject_workspace_credentials(
        runtime, "instance-1", WorkspaceCredentials(), log=Mock()
    )

    assert present is False
    service.credentials.remove_workspace_credentials.assert_awaited_once()
    runtime.exec_command_wait.assert_not_awaited()


@pytest.mark.asyncio
async def test_stop_workspace_removes_credentials_before_runtime_stop(tmp_path) -> None:
    runtime = Mock()
    runtime.stop_workspace = AsyncMock()
    runtime.get_workspace_status = AsyncMock(return_value=Mock(status="running"))
    service = WorkspaceService(runtime, RunnerSettings(state_dir=str(tmp_path)))
    service.configure_desktop_leases(str(tmp_path), "security-test-epoch")
    service.credentials.remove_workspace_credentials = AsyncMock()
    workspace_id = __import__("uuid").uuid4()
    from src.models import WorkspaceInfo

    service.registry._cache[workspace_id] = WorkspaceInfo(
        workspace_id=workspace_id,
        instance_id="instance-1",
        status="running",
    )

    present = await service.lifecycle.stop_workspace(workspace_id)

    assert present is False
    service.credentials.remove_workspace_credentials.assert_awaited_once()
    runtime.stop_workspace.assert_awaited_once_with("instance-1")
    assert (
        service.credentials.remove_workspace_credentials.await_args.args[1]
        == "instance-1"
    )


@pytest.mark.asyncio
async def test_start_terminal_sources_persistent_env() -> None:
    runtime = Mock()
    runtime.exec_pty = AsyncMock(return_value=Mock())
    runtime.workspace_exists = AsyncMock(return_value=True)

    service = WorkspaceService(runtime, RunnerSettings())
    workspace_id = __import__("uuid").uuid4()
    from src.models import WorkspaceInfo

    service.registry._cache[workspace_id] = WorkspaceInfo(
        workspace_id=workspace_id,
        instance_id="instance-1",
        status="running",
    )

    await service.terminal_manager.start_terminal(workspace_id=workspace_id)

    runtime.exec_pty.assert_awaited_once()
    call = runtime.exec_pty.await_args
    assert call.args[0] == "instance-1"
    launch = call.kwargs["launch"]
    assert launch.command[0] == "/bin/bash"
    assert WORKSPACE_CREDENTIAL_ENV_FILE in launch.command[2]
    assert "TERM" in launch.env
