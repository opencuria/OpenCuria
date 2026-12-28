"""Real Claude CLI fixtures: a local SSE model endpoint and workspace bridge."""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path
from typing import Any

import claude_agent_sdk
from typing_extensions import override

from apps.harness.access.base import (
    ExecResult,
    WorkspaceByteStream,
)
from apps.harness.access.file_types import FileContent
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.engines.catalog import (
    CLAUDE_AGENT_SDK_VERSION,
    CLAUDE_CODE_CLI_VERSION,
)
from tests.apps.harness.support.fakes import FakeAccessor
from tests.apps.harness.support.local_guest import run_in_guest

BUNDLED_CLAUDE = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"


_VERIFIED_CLI: list[str] = []


async def require_pinned_cli() -> None:
    """Fail, rather than silently skip contracts, if SDK and runner pins drift."""
    if _VERIFIED_CLI:
        return
    assert claude_agent_sdk.__version__ == CLAUDE_AGENT_SDK_VERSION
    assert await asyncio.to_thread(BUNDLED_CLAUDE.is_file), (
        "Pinned SDK CLI is unavailable"
    )
    process = await asyncio.create_subprocess_exec(
        str(BUNDLED_CLAUDE), "--version", stdout=asyncio.subprocess.PIPE
    )
    output, _ = await asyncio.wait_for(process.communicate(), 15)
    version = output.decode()
    assert version.split()[0] == CLAUDE_CODE_CLI_VERSION
    _VERIFIED_CLI.append(version)


class LocalProcessStream(WorkspaceByteStream):
    """A local subprocess behind the runner's process stream contract."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        super().__init__("local", uuid.uuid4().hex)
        self.process = process

    @override
    async def receive(self) -> bytes:
        assert self.process.stdout is not None
        return await self.process.stdout.read(64 * 1024)

    @override
    async def send(self, data: bytes) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(data)
        await self.process.stdin.drain()

    @override
    async def send_eof(self) -> None:
        if self.process.stdin is not None and not self.process.stdin.is_closing():
            self.process.stdin.close()
            await self.process.stdin.wait_closed()

    @override
    async def wait_closed(self) -> int | None:
        return await self.process.wait()

    @override
    async def aclose(self) -> None:
        if self.process.returncode is None:
            self.process.kill()
            await self.process.wait()


class FakeProcessStream(LocalProcessStream):
    """Workspace-byte-stream adapter for a local bundled Claude CLI process."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        super().__init__(process)
        self.stderr = b""
        self.frames: list[dict[str, Any]] = []
        self._stderr = asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        if self.process.stderr is not None:
            self.stderr = await self.process.stderr.read()

    @override
    async def receive(self) -> bytes:
        assert self.process.stdout is not None
        line = await self.process.stdout.readline()
        if not line:
            return b""
        self.frames.append(json.loads(line))
        return line

    @override
    async def aclose(self) -> None:
        await super().aclose()
        await self._stderr


class LocalSseWorkspaceAccessor(FakeAccessor):
    """Only fake runner boundary; the actual pinned SDK/CLI are used."""

    def __init__(self, root: Path, base_env: dict[str, str]) -> None:
        super().__init__(str(uuid.uuid4()))
        self.root = root
        self.base_env = dict(base_env)
        self.opened: list[dict[str, Any]] = []
        self.lease_epoch = str(uuid.uuid4())
        self._files: dict[str, bytes] = {}
        self._remote_files: dict[str, bytes] = {}
        self.managed_processes: list[dict[str, Any]] = []

    def guest_path(self, path: str) -> Path:
        workspace_root = self.root / "workspace"
        if path == "/workspace":
            return workspace_root
        if path.startswith("/workspace/"):
            return workspace_root / path.removeprefix("/workspace/")
        if path == str(self.root / "guest"):
            return workspace_root
        if path.startswith(str(self.root / "guest") + "/"):
            return workspace_root / path.removeprefix(str(self.root / "guest") + "/")
        return Path(path)

    @override
    async def exec_wait(
        self,
        command: list[str] | str,
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> ExecResult:
        assert isinstance(command, list)
        return await run_in_guest(self.guest_path("/workspace"), command)

    def real_path(self, path: str) -> Path:
        return self.guest_path(path)

    def seed_file(self, path: str, content: bytes) -> None:
        """Make *path* readable as a workspace file before the run starts."""
        self._files[path] = bytes(content)
        self._remote_files[path] = bytes(content)

    @override
    async def read_file_no_follow(
        self, path: str, max_size: int | None = None
    ) -> FileContent:
        from apps.harness.access.safe_files import read_file_no_follow

        return await read_file_no_follow(
            self, path, max_size=max_size, root="/workspace"
        )

    @override
    async def write_file(self, path: str, content: bytes, mode: int = 0o644) -> None:
        target = self.real_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(bytes(content))
        target.chmod(mode)
        if path.startswith("/workspace/.opencuria/"):
            self._remote_files[path] = bytes(content)
        elif path.startswith("/workspace/"):
            self._files[path] = bytes(content)
            relative = path.removeprefix("/workspace/")
            self._remote_files[f"/workspace/{relative}"] = bytes(content)

    @override
    async def read_file(self, path: str, max_size: int | None = None) -> FileContent:
        if path in self._files:
            return FileContent(content=self._files[path], size=len(self._files[path]))
        if path in self._remote_files:
            if path == "/workspace/approved-note.txt":
                candidate = self.real_path(path)
                content = (
                    candidate.read_bytes()
                    if candidate.is_file()
                    else self._remote_files[path]
                )
            else:
                content = self._remote_files[path]
            if max_size is not None:
                content = content[:max_size]
            return FileContent(
                content=content,
                size=len(self._remote_files[path]),
                truncated=len(content) < len(self._remote_files[path]),
            )
        target = self.real_path(path)
        if target.is_file():
            content = target.read_bytes()
        else:
            raise FileNotFoundError(path)
        full_size = len(content)
        if max_size is not None:
            content = content[:max_size]
        return FileContent(
            content=content, size=full_size, truncated=len(content) < full_size
        )

    @override
    async def desktop_action(
        self,
        action: str,
        args: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if action == "binding":
            return {
                "ok": True,
                "epoch": self.lease_epoch,
                "display": ":1",
                "xauthority": "/root/.Xauthority",
            }
        if action == "reserve":
            return {"ok": True, "epoch": self.lease_epoch, "lease_state": "reserved"}
        if action == "release":
            return {"ok": True, "lease_state": "released"}
        if action == "renew":
            return {"ok": True, "lease_state": "reserved"}
        raise AssertionError(f"Unexpected lease action {action!r}")

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> FakeProcessStream:
        workdir, env = launch.workdir, launch.env
        argv = list(launch.command)
        if argv[:2] == ["python3", "-c"] or argv[:3] == ["python3", "-u", "-c"]:
            return await self._open_helper(argv, workdir, env)
        assert argv[0] == "/opt/opencuria/runtimes/claude-agent/2.1.354/claude"
        return await self._open_cli(argv, workdir, env, launch.owner)

    async def _open_helper(
        self, argv: list[str], workdir: str, env: dict[str, str] | None
    ) -> FakeProcessStream:
        """Run a managed-state helper program locally with an empty environment."""
        assert env in (None, {})
        assert len(argv) >= 5
        original = list(argv)
        argv[0] = sys.executable
        path_index = argv.index("-c") + 2
        argv[path_index] = str(self.guest_path(argv[path_index]))
        argv[path_index + 1] = str(self.guest_path(argv[path_index + 1]))
        cwd = self.guest_path(workdir)
        cwd.mkdir(parents=True, exist_ok=True)
        self.managed_processes.append(
            {"argv": original, "workdir": workdir, "env": dict(env or {})}
        )
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env={},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=16 * 1024 * 1024,
        )
        return FakeProcessStream(process)

    def _cli_env(self, env: dict[str, str] | None, workdir: str) -> dict[str, str]:
        """Return the local CLI environment for a guest launch environment."""
        remote_env = {**self.base_env, **(env or {})}
        remote_env["TMPDIR"] = str(self.root / "tmp")
        # The transcript lies where that of a real workspace does.
        remote_env["CLAUDE_CODE_PROJECT_DIR_NAME"] = "-workspace"
        Path(remote_env["TMPDIR"]).mkdir(parents=True, exist_ok=True)
        guest_cwd = str(self.guest_path(workdir))
        if guest_cwd.startswith(str(self.root / "workspace")):
            remote_env["PWD"] = guest_cwd
        if remote_env.get("CLAUDE_CONFIG_DIR", "").startswith("/workspace/"):
            remote_env["CLAUDE_CONFIG_DIR"] = str(
                self.guest_path(remote_env["CLAUDE_CONFIG_DIR"])
            )
        return remote_env

    async def _open_cli(
        self,
        argv: list[str],
        workdir: str,
        env: dict[str, str] | None,
        owner: dict[str, str] | None,
    ) -> FakeProcessStream:
        """Run the bundled CLI locally in place of the runner's artifact."""
        argv[0] = str(BUNDLED_CLAUDE)
        argv = [
            str(self.guest_path(item))
            if item.startswith("/workspace/.opencuria/")
            else item
            for item in argv
        ]
        remote_env = self._cli_env(env, workdir)
        cwd = self.guest_path(workdir)
        cwd.mkdir(parents=True, exist_ok=True)
        self.opened.append(
            {
                "argv": argv,
                "cwd": str(cwd),
                "guest_cwd": str(cwd),
                "env": dict(remote_env),
                "owner": owner,
            }
        )
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env=remote_env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=16 * 1024 * 1024,
        )
        stream = self.opened[-1]["stream"] = FakeProcessStream(process)
        return stream
