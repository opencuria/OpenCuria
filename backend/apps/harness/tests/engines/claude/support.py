"""Real Claude CLI fixtures: a local SSE model endpoint and workspace bridge."""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path
from typing import Any, Unpack

import claude_agent_sdk
from claude_agent_sdk import project_key_for_directory
from claude_agent_sdk.types import (
    SessionKey,
    SessionListSubkeysKey,
    SessionStore,
    SessionStoreEntry,
)
from typing_extensions import override

from apps.harness.access.base import (
    ExecResult,
    OpenProcessOptions,
    WorkspaceByteStream,
)
from apps.harness.access.file_types import FileContent
from apps.harness.engines.catalog import (
    CLAUDE_AGENT_SDK_VERSION,
    CLAUDE_CODE_CLI_VERSION,
)
from apps.harness.tests.fakes import FakeAccessor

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

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        *,
        guest_root: Path,
        remote_config_dir: str,
        local_config_dir: str,
    ) -> None:
        super().__init__(process)
        self.guest_workspace = str(guest_root / "workspace").encode()
        self.guest_config = local_config_dir.encode()
        self.remote_config = remote_config_dir.encode()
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
        frame = json.loads(line)
        self.frames.append(frame)
        if frame.get("type") == "transcript_mirror":
            path = str(frame.get("filePath") or "")
            local = self.guest_config.decode()
            if path.startswith(local + "/"):
                frame["filePath"] = self.remote_config.decode() + path[len(local) :]
        return json.dumps(frame, ensure_ascii=False).encode() + b"\n"

    @override
    async def aclose(self) -> None:
        await super().aclose()
        await self._stderr


class FixtureSessionStore(SessionStore):
    """In-memory transcript mirror used by real CLI fresh/resume tests."""

    # Optional operations stay absent: the SDK detects the Protocol defaults.
    list_sessions = SessionStore.list_sessions
    list_session_summaries = SessionStore.list_session_summaries
    delete = SessionStore.delete

    def __init__(self) -> None:
        self.entries: dict[tuple[str, str, str], list[SessionStoreEntry]] = {}
        self.load_calls: list[tuple[str, str, str]] = []

    @staticmethod
    def _key(key: SessionKey) -> tuple[str, str, str]:
        return (
            str(key.get("project_key") or ""),
            str(key.get("session_id") or ""),
            str(key.get("subpath") or ""),
        )

    @override
    async def append(self, key: SessionKey, entries: list[SessionStoreEntry]) -> None:
        self.entries.setdefault(self._key(key), []).extend(entries)

    @override
    async def load(self, key: SessionKey) -> list[SessionStoreEntry] | None:
        normalized = self._key(key)
        self.load_calls.append(normalized)
        entries = self.entries.get(normalized)
        return list(entries) if entries is not None else None

    @override
    async def list_subkeys(self, key: SessionListSubkeysKey) -> list[str]:
        return []


class LocalSseWorkspaceAccessor(FakeAccessor):
    """Only fake runner boundary; the actual pinned SDK/CLI are used."""

    def __init__(self, root: Path, base_env: dict[str, str]) -> None:
        super().__init__(str(uuid.uuid4()))
        self.root = root
        self.base_env = dict(base_env)
        self.commands: list[list[str]] = []
        self.opened: list[dict[str, Any]] = []
        self.lease_epoch = str(uuid.uuid4())
        self._files: dict[str, bytes] = {}
        self.project_key = ""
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
        argv = [str(item) for item in command]
        self.commands.append(argv)
        if argv[:2] == ["mkdir", "-p"]:
            self.guest_path(argv[2]).mkdir(parents=True, exist_ok=True)
            return ExecResult(exit_code=0)
        if len(argv) >= 5 and argv[:2] == ["python3", "-c"]:
            return ExecResult(exit_code=self._safe_mkdir(argv[-2], argv[-1]))
        raise AssertionError(f"Unexpected fixture command: {argv!r}")

    def _safe_mkdir(self, root: str, path: str) -> int:
        """Emulate the managed mkdir program: 2 outside root, 3 on a symlink."""
        base, target = self.guest_path(root), self.guest_path(path)
        if target != base and base not in target.parents:
            return 2
        for component in target.relative_to(base).parts:
            base = base / component
            if base.is_symlink():
                return 3
            base.mkdir(mode=0o700, parents=True, exist_ok=True)
            base.chmod(0o700)
        return 0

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
    async def open_process(
        self,
        command: list[str],
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        timeout: float | None = None,
        **options: Unpack[OpenProcessOptions],
    ) -> FakeProcessStream:
        owner = options.get("owner")
        argv = list(command)
        if argv[:2] == ["python3", "-c"] or argv[:3] == ["python3", "-u", "-c"]:
            return await self._open_helper(argv, workdir, env)
        assert argv[0] == "/opt/opencuria/runtimes/claude-agent/2.1.321/claude"
        return await self._open_cli(argv, workdir, env, owner)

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
        return FakeProcessStream(
            process, guest_root=self.root, remote_config_dir="", local_config_dir=""
        )

    def _cli_env(self, env: dict[str, str] | None, workdir: str) -> dict[str, str]:
        """Return the local CLI environment for a guest launch environment."""
        remote_env = {**self.base_env, **(env or {})}
        remote_env["TMPDIR"] = str(self.root / "tmp")
        # Mirror and restore retain the guest project key despite the local cwd.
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
        guest_config = str(
            {**self.base_env, **(env or {})}.get("CLAUDE_CONFIG_DIR") or ""
        )
        remote_env = self._cli_env(env, workdir)
        cwd = self.guest_path(workdir)
        cwd.mkdir(parents=True, exist_ok=True)
        if not self.project_key:
            self.project_key = project_key_for_directory(str(cwd))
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
        stream = FakeProcessStream(
            process,
            guest_root=self.root,
            remote_config_dir=guest_config,
            local_config_dir=str(self.guest_path(guest_config)),
        )
        self.opened[-1]["stream"] = stream
        return stream
