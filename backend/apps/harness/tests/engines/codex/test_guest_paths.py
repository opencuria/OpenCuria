"""Codex on Windows guests: native paths out, workspace paths back in."""

from __future__ import annotations

import asyncio
import base64
import json
import uuid
from functools import partial
from typing import Any

import pytest
from typing_extensions import override

from apps.harness.access.base import ProcessProfile, WorkspaceByteStream
from apps.harness.access.guest import LINUX_GUEST, WINDOWS_GUEST, GuestPlatform
from apps.harness.contracts.engine import RunOptions
from apps.harness.engines.codex import app_server, session_store
from apps.harness.engines.codex import engine as codex_engine_module
from apps.harness.engines.codex.configuration import CodexSettings, runtime_settings
from apps.harness.engines.codex.engine import CodexSession
from apps.harness.engines.codex.events import CodexEventProjector
from apps.harness.engines.codex.mcp_bridge import ManagedMcpBridge
from apps.harness.engines.codex.media import image_attachments
from apps.harness.tests.engines.codex.support import auth, codex_engine
from apps.harness.tests.fakes import TINY_PNG, FakeAccessor
from apps.harness.tools import default_tool_registry

CODEX_DIR = "/opt/opencuria/runtimes/codex-agent/0.166.0/bin"


class _StopError(Exception):
    """Ends the fake launch once the turn would start."""


class _NullStream(WorkspaceByteStream):
    """A process stream nothing reads (the protocol is replaced)."""

    def __init__(self) -> None:
        super().__init__("guest", "null")

    @override
    async def receive(self) -> bytes:
        return b""

    @override
    async def send(self, data: bytes) -> None:
        return None

    @override
    async def send_eof(self) -> None:
        return None

    @override
    async def aclose(self) -> None:
        return None

    @override
    async def wait_closed(self) -> int | None:
        return 0


class _GuestAccessor(FakeAccessor):
    """An in-memory workspace on *guest*."""

    def __init__(self, guest: GuestPlatform) -> None:
        super().__init__()
        self.guest = guest


class _LaunchAccessor(_GuestAccessor):
    """Runner seam of one Codex launch; records what reaches the guest."""

    def __init__(self, guest: GuestPlatform, binary: str) -> None:
        super().__init__(guest)
        self.workspace_id = str(uuid.uuid4())
        self.binary = binary
        self.opened: list[dict[str, Any]] = []

    @override
    async def ensure_runtime_artifact(
        self, artifact_id: str, version: str
    ) -> dict[str, Any]:
        return {"ok": True, "path": self.binary, "version": version}

    @override
    async def open_process(
        self,
        command: list[str],
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        timeout: float | None = None,
        *,
        owner: dict[str, str] | None = None,
        process_profile: ProcessProfile | None = None,
    ) -> WorkspaceByteStream:
        self.opened.append({"argv": command, "workdir": workdir, "env": env})
        return _NullStream()


class _Lease:
    def __init__(self, accessor: Any, **kwargs: Any) -> None:
        self.owner_id = kwargs.get("owner_id", "")
        self.owner = {"lease_id": "lease"}
        self.healthy = True

    async def reserve(self) -> dict[str, Any]:
        return {}

    async def aclose(self) -> None:
        return None


class _ScriptedProtocol:
    """Stands in for CodexProtocol: records requests and stops at turn/start."""

    def __init__(
        self,
        stream: object,
        handler: object,
        *,
        requests: list[tuple[str, dict[str, Any]]],
    ) -> None:
        self.failure = None
        self.requests = requests

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.requests.append((method, params))
        if method == "turn/start":
            raise _StopError
        replies: dict[str, dict[str, Any]] = {
            "account/login/start": {"type": "chatgptAuthTokens"},
            "thread/start": {"thread": {"id": str(uuid.uuid4())}},
        }
        return replies.get(method, {})

    async def send(self, message: dict[str, Any]) -> None:
        return None

    async def close(self) -> None:
        return None


def _patch_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[tuple[str, dict[str, Any]]], list[str]]:
    requests: list[tuple[str, dict[str, Any]]] = []
    configs: list[str] = []

    async def state_action(accessor: object, action: str, home: str, *args: str) -> str:
        if action == "config":
            configs.append(base64.b64decode(args[0]).decode())
        return ""

    async def materialize_skills(*_args: object) -> None:
        return None

    monkeypatch.setattr(
        app_server, "CodexProtocol", partial(_ScriptedProtocol, requests=requests)
    )
    monkeypatch.setattr(codex_engine_module, "DesktopLease", _Lease)
    monkeypatch.setattr(codex_engine_module, "state_action", state_action)
    monkeypatch.setattr(session_store, "state_action", state_action)
    monkeypatch.setattr(session_store, "materialize_skills", materialize_skills)
    return requests, configs


async def _launch(accessor: _LaunchAccessor) -> None:
    engine = codex_engine(
        default_tool_registry(accessor.guest),
        accessor,
        session=CodexSession(auth=auth()),
    )
    await engine.run(
        "Local test only.",
        "build",
        "chatgpt/gpt-6.1-sol",
        opts=RunOptions(session_id=str(uuid.uuid4())),
    )


async def test_windows_launch_sends_native_cwd_trust_and_roots(monkeypatch) -> None:
    requests, configs = _patch_launch(monkeypatch)
    accessor = _LaunchAccessor(WINDOWS_GUEST, f"{CODEX_DIR}/codex-app-server.exe")
    with pytest.raises(_StopError):
        await _launch(accessor)
    params = dict(requests)
    assert params["thread/start"]["cwd"] == "C:\\workspace"
    assert params["thread/start"]["runtimeWorkspaceRoots"] == ["C:\\workspace"]
    assert params["thread/start"]["config"]["projects"] == {
        "C:\\workspace": {"trust_level": "trusted"}
    }
    assert params["turn/start"]["cwd"] == "C:\\workspace"
    assert 'projects = { "C:\\\\workspace" = ' in configs[0]
    assert "Windows 11 VM" in params["thread/start"]["developerInstructions"]
    # The runner still starts the process from the POSIX workspace.
    assert accessor.opened[0]["workdir"] == "/workspace"
    assert accessor.opened[0]["argv"][0] == f"{CODEX_DIR}/codex-app-server.exe"


@pytest.mark.parametrize(
    "binary", [f"{CODEX_DIR}/codex-app-server", "C:\\codex\\codex-app-server.exe"]
)
async def test_windows_launch_requires_the_exe_entrypoint(monkeypatch, binary) -> None:
    requests, _configs = _patch_launch(monkeypatch)
    accessor = _LaunchAccessor(WINDOWS_GUEST, binary)
    with pytest.raises(ValueError, match="invalid binary path"):
        await _launch(accessor)
    assert requests == []
    assert accessor.opened == []


def _openrouter_auth(settings: CodexSettings) -> dict[str, Any]:
    """Return the OpenRouter provider's auth command settings."""
    provider = settings["model_providers.openrouter"]
    assert isinstance(provider, dict)
    command = provider["auth"]
    assert isinstance(command, dict)
    return command


def test_openrouter_auth_command_uses_the_guest_shell() -> None:
    linux, _, _ = runtime_settings(
        auth("openrouter"), "openrouter/openai/gpt-5", readonly=False
    )
    windows, _, _ = runtime_settings(
        auth("openrouter"),
        "openrouter/openai/gpt-5",
        readonly=False,
        native_shell=WINDOWS_GUEST.native_shell,
    )
    linux_auth = _openrouter_auth(linux)
    windows_auth = _openrouter_auth(windows)
    assert linux_auth["command"] == "/bin/sh"
    assert windows_auth["command"] == "C:\\msys64\\usr\\bin\\sh.exe"
    assert windows_auth["args"] == linux_auth["args"]


_RELAY_READY = b'{"ready": "/tmp/opencuria-mcp-1/rpc"}\n'


class _RelayStream(_NullStream):
    """A relay that reports its socket, then stays open until closed."""

    def __init__(self) -> None:
        super().__init__()
        self.ready = [_RELAY_READY]
        self.closed = asyncio.Event()

    @override
    async def receive(self) -> bytes:
        if self.ready:
            return self.ready.pop()
        await self.closed.wait()
        return b""

    @override
    async def send_eof(self) -> None:
        self.closed.set()

    @override
    async def aclose(self) -> None:
        self.closed.set()


class _RelayAccessor(_GuestAccessor):
    """Starts relay processes on *guest* and records their argv."""

    def __init__(self, guest: GuestPlatform) -> None:
        super().__init__(guest)
        self.opened: list[list[str]] = []

    @override
    async def open_process(
        self,
        command: list[str],
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        timeout: float | None = None,
        *,
        owner: dict[str, str] | None = None,
        process_profile: ProcessProfile | None = None,
    ) -> WorkspaceByteStream:
        self.opened.append(command)
        return _RelayStream()


async def _no_calls(params: dict[str, Any]) -> dict[str, Any]:
    raise AssertionError(f"Unexpected managed call {params}")


@pytest.mark.parametrize(
    ("guest", "client"),
    [
        (LINUX_GUEST, "/usr/bin/python3"),
        (WINDOWS_GUEST, "C:\\msys64\\usr\\bin\\python3.exe"),
    ],
)
async def test_managed_mcp_relay_client_uses_the_guest_python(guest, client) -> None:
    accessor = _RelayAccessor(guest)
    bridge = ManagedMcpBridge([{"name": "js", "inputSchema": {}}], _no_calls)
    config = await bridge.start(accessor, "/workspace", {"lease_id": "x"})
    try:
        assert config["command"] == client
        assert config["args"][-1] == json.loads(_RELAY_READY)["ready"]
        # The relay server itself always runs under the guest's POSIX bash.
        assert accessor.opened[0][0] == "/usr/bin/python3"
    finally:
        await bridge.close()


async def test_projector_reports_workspace_paths_for_windows_items() -> None:
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any], parent: str | None = None) -> None:
        events.append(event)

    async def no_images(_item: dict[str, Any]) -> list[dict[str, Any]]:
        return []

    projector = CodexEventProjector(
        emit=emit,
        model=lambda: "chatgpt/gpt-6.1-sol",
        is_managed_tool=lambda _name: False,
        image_attachments=no_images,
        to_workspace_path=WINDOWS_GUEST.to_workspace_path,
    )
    memory = "C:\\workspace\\.opencuria\\harness\\codex\\x\\config\\memories\\m.md"
    await projector.item(
        {
            "type": "fileChange",
            "id": "edit-1",
            "status": "completed",
            "changes": [{"path": "C:\\workspace\\src\\a.py", "diff": "+x"}],
        },
        completed=True,
    )
    await projector.item(
        {
            "type": "fileChange",
            "id": "edit-2",
            "status": "completed",
            "changes": [{"path": memory, "diff": "+m"}],
        },
        completed=True,
    )
    patches = [event for event in events if event["type"] == "patch"]
    assert patches[0]["path"] == "/workspace/src/a.py"
    started = [event for event in events if event["type"] == "tool_started"]
    assert [event["tool"] for event in started] == ["edit", "memory"]
    assert json.loads(started[0]["arguments"])["changes"][0]["path"] == (
        "/workspace/src/a.py"
    )


async def test_image_attachments_read_windows_paths_inside_the_workspace() -> None:
    accessor = _GuestAccessor(WINDOWS_GUEST)
    accessor.files["/workspace/shot.png"] = TINY_PNG
    authorized: list[str] = []

    async def authorize(path: str) -> bool:
        authorized.append(path)
        return True

    inside = await image_attachments(
        {"type": "imageView", "path": "C:\\workspace\\shot.png"},
        accessor=accessor,
        authorize_read=authorize,
    )
    assert [item["filename"] for item in inside] == ["shot.png"]
    outside = await image_attachments(
        {"type": "imageView", "path": "C:\\Users\\root\\shot.png"},
        accessor=accessor,
        authorize_read=authorize,
    )
    assert outside == []
    assert authorized == ["/workspace/shot.png"]
