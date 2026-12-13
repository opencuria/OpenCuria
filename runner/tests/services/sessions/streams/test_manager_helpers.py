"""Credential-free helpers share agent ownership and the real guest supervisor."""

from __future__ import annotations

import asyncio
import json
import struct
import sys
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from typing_extensions import override

from src.runtime.agent_env import (
    ISOLATED_AGENT_PATH,
    ProcessProfile,
    isolated_agent_env_preamble,
)
from src.runtime.base import ProcessHandle
from src.runtime.guest_paths import guest_temp_path
from src.runtime.managed_process import ProcessLaunch, managed_isolated_argv
from src.services.sessions.desktop.lease_store import DesktopLeaseStore, LeaseIntent
from src.services.sessions.streams.manager import StreamManager
from src.services.workspace_targets import WorkspaceTargets
from tests.support.local_runtime import pipes, stdout_of
from tests.support.runtime import running, runtime_of
from tests.support.streams import (
    ManagedProcessRuntime,
    current_token,
    intents,
    local_process,
    session_process,
    stream_row,
)


class HelperRuntime(ManagedProcessRuntime):
    """Run the production supervisor locally, with ordinary stream I/O."""

    @override
    async def process_read(
        self, handle: ProcessHandle, stream: str = "stdout", size: int = 65536
    ) -> bytes:
        process = pipes(local_process(handle))
        return await (process.stderr if stream == "stderr" else process.stdout).read(
            size
        )

    @override
    async def process_write(self, handle: ProcessHandle, data: bytes) -> None:
        stdin = pipes(local_process(handle)).stdin
        stdin.write(data)
        await stdin.drain()

    @override
    async def process_write_eof(self, handle: ProcessHandle) -> None:
        pipes(local_process(handle)).stdin.write_eof()

    @override
    async def process_wait(self, handle: ProcessHandle) -> int:
        return await local_process(handle).wait()


@dataclass
class HelperCase:
    """One durable agent owner and its local guest runtime."""

    manager: StreamManager
    runtime: HelperRuntime
    leases: DesktopLeaseStore
    workspace: uuid.UUID
    owner: dict[str, str]


@pytest.fixture
async def helper_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[HelperCase]:
    monkeypatch.setattr(
        "src.services.sessions.streams.admission.STREAM_CONTROL_ROOT",
        str(tmp_path / "control"),
    )
    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}
    leases = DesktopLeaseStore(tmp_path)
    await leases.reserve(
        LeaseIntent(
            str(workspace),
            "instance",
            owner["lease_id"],
            "agent",
            "session",
            owner["epoch"],
            revision=1,
        ),
        ttl=180,
    )
    runtime = HelperRuntime()
    manager = StreamManager(
        WorkspaceTargets(running("instance"), runtime_of(runtime)),
        state_dir=tmp_path,
        lease_store=leases,
        epoch=owner["epoch"],
    )
    try:
        yield HelperCase(manager, runtime, leases, workspace, owner)
    finally:
        await manager.close_owner_streams(owner["lease_id"])


async def test_helper_isolates_environment_preserves_stdin_and_closes_with_owner(
    helper_case: HelperCase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CODEX_HOME"):
        monkeypatch.setenv(key, "ambient-private-value")
    case = helper_case
    session = await case.manager.stream_start_process(
        case.workspace,
        "helper",
        [
            sys.executable,
            "-I",
            "-c",
            (
                "import json,os,sys; first=sys.stdin.readline(); "
                "print(json.dumps({'env':dict(os.environ),'first':first}),flush=True); "
                "sys.stdin.readline()"
            ),
        ],
        workdir=str(tmp_path),
        env={},
        owner=case.owner,
        process_profile="helper",
    )
    process = session_process(session)
    await case.manager.stream_write("helper", b"protocol request\n")
    output = json.loads(await asyncio.wait_for(stdout_of(process).readline(), 5))
    assert output["first"] == "protocol request\n"
    assert set(output["env"]) <= {"HOME", "PATH", "LC_CTYPE"}
    assert output["env"]["PATH"] == ISOLATED_AGENT_PATH
    home = Path(output["env"]["HOME"])
    assert await asyncio.to_thread(home.is_dir)
    record = await stream_row(case.manager, "helper")
    assert record["lease_id"] == case.owner["lease_id"]
    assert "ambient-private-value" not in str(case.runtime.last_argv)
    assert b"ambient-private-value" not in intents(case.manager).path.read_bytes()

    await case.leases.mark_closing(case.owner["lease_id"])
    assert await case.manager.close_owner_streams(case.owner["lease_id"])
    assert process.returncode is not None
    assert not await asyncio.to_thread(home.exists)
    assert (await stream_row(case.manager, "helper"))["state"] == "closed"


@pytest.mark.parametrize("profile", [None, "agent"])
async def test_empty_agent_environment_still_requires_authentication(
    helper_case: HelperCase, tmp_path: Path, profile: ProcessProfile | None
) -> None:
    case = helper_case
    marker = tmp_path / "child-ran"
    with pytest.raises(ValueError, match="Claude authentication"):
        await case.manager.stream_start_process(
            case.workspace,
            "missing-auth",
            [sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"],
            workdir=str(tmp_path),
            env={},
            owner=case.owner,
            process_profile=profile,
        )
    assert not marker.exists()


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"process_profile": "unknown"}, "Invalid process profile"),
        ({"process_profile": ""}, "Invalid process profile"),
        ({"owner": None}, "managed owner"),
        ({"env": {"CODEX_HOME": guest_temp_path("foreign")}}, "empty environment"),
        ({"env": {"ANTHROPIC_API_KEY": "secret"}}, "empty environment"),
        ({"env": {"HOME": guest_temp_path("foreign")}}, "blocked"),
    ],
)
async def test_helper_rejects_invalid_profile_owner_and_environment(
    helper_case: HelperCase, kwargs: dict[str, Any], match: str
) -> None:
    """Invalid values arrive untyped from the wire, hence ``Any``."""
    case = helper_case
    args: dict[str, Any] = {
        "owner": case.owner,
        "process_profile": "helper",
        "env": {},
        **kwargs,
    }
    with pytest.raises(ValueError, match=match):
        await case.manager.stream_start_process(
            case.workspace, "invalid", [sys.executable], **args
        )
    assert case.runtime.last_argv is None
    assert await case.manager.stream_record("invalid") is None


@pytest.mark.parametrize("ended", ["closing", "expired", "stale", "foreign"])
async def test_helper_rejects_ended_or_mismatched_lease(
    helper_case: HelperCase, monkeypatch: pytest.MonkeyPatch, ended: str
) -> None:
    case = helper_case
    if ended == "closing":
        await case.leases.mark_closing(case.owner["lease_id"])
    elif ended == "expired":
        monkeypatch.setattr(
            "src.services.sessions.streams.admission.time.time", lambda: 1e12
        )
    owner = dict(case.owner)
    if ended == "stale":
        owner["epoch"] = "old-epoch"
    workspace = uuid.uuid4() if ended == "foreign" else case.workspace
    with pytest.raises(ValueError, match="Invalid or ended stream lease"):
        await case.manager.stream_start_process(
            workspace,
            "ended",
            [sys.executable],
            owner=owner,
            process_profile="helper",
        )
    assert case.runtime.last_argv is None


@pytest.mark.parametrize("kind", ["mcp", "computeruse"])
async def test_helper_profile_requires_agent_lease(
    helper_case: HelperCase, kind: str
) -> None:
    case = helper_case
    lease_id = str(uuid.uuid4())
    await case.leases.reserve(
        LeaseIntent(
            str(case.workspace),
            "instance",
            lease_id,
            kind,
            "other-owner",
            case.owner["epoch"],
            revision=1,
        ),
        ttl=180,
    )
    with pytest.raises(ValueError, match="require an agent lease"):
        await case.manager.stream_start_process(
            case.workspace,
            "wrong-kind",
            [sys.executable],
            owner={**case.owner, "lease_id": lease_id},
            process_profile="helper",
        )
    assert case.runtime.last_argv is None


@pytest.mark.parametrize("key", ["ANTHROPIC_API_KEY", "CODEX_HOME", "PATH"])
async def test_guest_helper_rejects_poisoned_preamble(tmp_path: Path, key: str) -> None:
    marker = tmp_path / "child-ran"
    home = Path(guest_temp_path("opencuria-agent-home-" + uuid.uuid4().hex))
    argv = managed_isolated_argv(
        ProcessLaunch(
            command=[sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"],
            workdir=str(tmp_path),
            env={},
            control_path=str(tmp_path / "control"),
            expected_token=current_token(),
            process_profile="helper",
            isolated_home=str(home),
        )
    )
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    payload = json.dumps({key: "poison"}).encode()
    await asyncio.wait_for(
        proc.communicate(struct.pack("!I", len(payload)) + payload), 5
    )
    assert proc.returncode == 125
    assert not marker.exists()
    assert not await asyncio.to_thread(home.exists)
    with pytest.raises(ValueError, match="empty environment"):
        isolated_agent_env_preamble({key: "poison"}, process_profile="helper")
