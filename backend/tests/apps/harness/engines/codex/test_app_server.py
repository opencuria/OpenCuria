"""Tests for the Codex app-server process: launch handshake, relays and close."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any, ClassVar

import pytest
from typing_extensions import override

from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.access.runner_streams import WorkspaceByteStream
from apps.harness.computer_use.desktop_leases import DesktopLease
from apps.harness.engines.codex import app_server
from apps.harness.engines.codex.app_server import CodexAppServer
from apps.harness.engines.codex.auth import CodexAuthConfiguration
from apps.harness.engines.codex.tools import CodexToolPlan
from tests.apps.harness.engines.codex.codex_fixtures import ByteStream
from tests.apps.harness.support.fakes import FakeAccessor


class Stream(WorkspaceByteStream):
    def __init__(self, log: list[str], *, fail_close: bool = False) -> None:
        super().__init__("guest", "app-server")
        self.log = log
        self.fail_close = fail_close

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
        self.log.append("stream closed")
        if self.fail_close:
            raise OSError("stream close failed")

    @override
    async def wait_closed(self) -> int | None:
        return 0


class Accessor(FakeAccessor):
    def __init__(self, stream: Stream) -> None:
        super().__init__()
        self.stream = stream
        self.launches: list[ProcessStreamLaunch] = []

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> WorkspaceByteStream:
        self.launches.append(launch)
        return self.stream


class Protocol:
    """Scripted CodexProtocol: records the handshake and answers the login."""

    login_answer: ClassVar[dict[str, Any]] = {"type": "chatgptAuthTokens"}
    close_error: ClassVar[Exception | None] = None
    last: ClassVar[Protocol]

    def __init__(self, stream: object, handler: object) -> None:
        self.stream = stream
        self.handler = handler
        self.calls: list[tuple[Any, ...]] = []
        Protocol.last = self

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("request", method, params))
        return self.login_answer if method == "account/login/start" else {}

    async def send(self, message: dict[str, Any]) -> None:
        self.calls.append(("send", message))

    async def close(self) -> None:
        if self.close_error is not None:
            raise self.close_error


class Bridge:
    """Stands in for ManagedMcpBridge: records its start and close."""

    made: ClassVar[list[Bridge]] = []
    log: ClassVar[list[tuple[Any, ...]]] = []

    def __init__(self, schemas, invoke, names=None) -> None:
        self.schemas = schemas
        self.names = names
        Bridge.made.append(self)

    async def start(self, accessor, cwd: str, owner: dict[str, str]) -> dict[str, Any]:
        Bridge.log.append(("start", self.names, cwd, owner))
        return {"command": f"relay-{len(Bridge.made)}"}

    async def close(self) -> None:
        Bridge.log.append(("close", self.names))
        if self.names and "broken" in self.names:
            raise RuntimeError("relay close failed")


@pytest.fixture
def fakes(monkeypatch):
    Protocol.login_answer = {"type": "chatgptAuthTokens"}
    Protocol.close_error = None
    Bridge.made, Bridge.log = [], []
    monkeypatch.setattr(app_server, "CodexProtocol", Protocol)
    monkeypatch.setattr(app_server, "ManagedMcpBridge", Bridge)


async def _requests(method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {}


async def _invoke(call: dict[str, Any]) -> dict[str, Any]:
    return {}


def _server(stream: Stream) -> tuple[CodexAppServer, Accessor, DesktopLease]:
    accessor = Accessor(stream)
    lease = DesktopLease(accessor, kind="codex")
    return CodexAppServer(accessor, lease, _requests), accessor, lease


def _auth(provider: str) -> CodexAuthConfiguration:
    credentials = (
        {"access": "tok", "account_id": "acct"}
        if provider == "chatgpt"
        else {"api_key": "k"}
    )
    return CodexAuthConfiguration(provider, uuid.UUID(int=1), credentials)


async def test_launch_opens_the_owned_process_and_logs_in_chatgpt(fakes) -> None:
    server, accessor, lease = _server(Stream([]))
    rpc = await server.launch(
        ["codex", "app-server"], "/workspace", {"A": "1"}, _auth("chatgpt")
    )
    launch = accessor.launches[0]
    assert (launch.command, launch.workdir, launch.env) == (
        ["codex", "app-server"],
        "/workspace",
        {"A": "1"},
    )
    assert (launch.owner, launch.timeout) == (lease.owner, 45)
    assert rpc is server.rpc is Protocol.last
    assert Protocol.last.calls == [
        (
            "request",
            "initialize",
            {
                "clientInfo": {"name": "opencuria", "version": "1"},
                "capabilities": {"experimentalApi": True},
            },
        ),
        ("send", {"method": "initialized"}),
        (
            "request",
            "account/login/start",
            {
                "type": "chatgptAuthTokens",
                "accessToken": "tok",
                "chatgptAccountId": "acct",
            },
        ),
    ]


async def test_api_key_providers_skip_the_login(fakes) -> None:
    server, _, _ = _server(Stream([]))
    await server.launch(["codex"], "/workspace", {}, _auth("openrouter"))
    assert [call[1] for call in Protocol.last.calls] == [
        "initialize",
        {"method": "initialized"},
    ]


async def test_a_refused_login_fails_the_launch(fakes) -> None:
    Protocol.login_answer = {"type": "apiKey"}
    server, _, _ = _server(Stream([]))
    with pytest.raises(RuntimeError, match="rejected external ChatGPT authorization"):
        await server.launch(["codex"], "/workspace", {}, _auth("chatgpt"))


async def test_one_relay_per_native_server(fakes) -> None:
    server, _, lease = _server(Stream([]))
    plan = CodexToolPlan(
        fingerprint="f",
        thread_dynamic=[],
        allowed=set(),
        native_groups={"git": [{"name": "status"}], "web": [{"name": "fetch"}]},
        native_names={"git": {"status": "git_status"}, "web": {"fetch": "web_fetch"}},
    )
    settings = await server.start_relays(plan, _invoke, "/workspace/repo")
    assert settings == {
        "mcp_servers.git": {"command": "relay-1"},
        "mcp_servers.web": {"command": "relay-2"},
    }
    assert Bridge.log == [
        ("start", {"status": "git_status"}, "/workspace/repo", lease.owner),
        ("start", {"fetch": "web_fetch"}, "/workspace/repo", lease.owner),
    ]
    assert server.bridges == Bridge.made


async def _with_relays(server: CodexAppServer, *names: str) -> None:
    plan = CodexToolPlan(
        fingerprint="f",
        thread_dynamic=[],
        allowed=set(),
        native_groups={name: [] for name in names},
        native_names={name: {name: name} for name in names},
    )
    await server.start_relays(plan, _invoke, "/workspace")


async def test_close_reports_the_protocol_error_and_still_closes_relays(fakes) -> None:
    server, _, _ = _server(Stream([]))
    await server.launch(["codex"], "/workspace", {}, _auth("openrouter"))
    await _with_relays(server, "first", "broken")
    Protocol.close_error = OSError("protocol close failed")
    error = await server.close()
    assert str(error) == "protocol close failed"
    assert [entry for entry in Bridge.log if entry[0] == "close"] == [
        ("close", {"broken": "broken"}),
        ("close", {"first": "first"}),
    ]


async def test_close_reports_the_first_relay_error(fakes) -> None:
    server, _, _ = _server(Stream([]))
    await server.launch(["codex"], "/workspace", {}, _auth("openrouter"))
    await _with_relays(server, "broken", "fine")
    error = await server.close()
    assert str(error) == "relay close failed"


async def test_close_without_a_protocol_closes_the_bare_process(fakes) -> None:
    log: list[str] = []
    server, _, _ = _server(Stream(log, fail_close=True))
    server.stream = (
        server.accessor.stream if isinstance(server.accessor, Accessor) else None
    )
    error = await server.close()
    assert log == ["stream closed"]
    assert isinstance(error, OSError)
    clean, _, _ = _server(Stream([]))
    assert await clean.close() is None


def _size(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


@pytest.mark.parametrize("server", ["exec cat", "exec sleep 60"])
async def test_a_closed_server_leaves_nothing_behind_that_writes(tmp_path, server):
    """Codex may still fetch plugins into its home, which is moved afterwards."""
    left = tmp_path / "left"
    writer = f"while :; do echo >> {left}; sleep 0.01; done >/dev/null 2>&1 &"
    process = await asyncio.create_subprocess_exec(
        *("sh", "-c", f"{writer} echo ready; {server}"),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    stream = ByteStream(process, tmp_path)
    assert await stream.receive() == b"ready\n"

    await asyncio.wait_for(stream.aclose(), 20)

    assert process.returncode is not None
    written = _size(left)
    await asyncio.sleep(0.2)
    assert _size(left) == written
