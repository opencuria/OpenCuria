"""Managed launches as the runner makes them, and the streams that own them."""

import ast
import asyncio
import inspect
import json
import sys
import time
import uuid
from types import ModuleType
from typing import Any

import pytest

from src.models import WorkspaceInfo
from src.runtime import guest_agent_env, guest_broker, guest_channels, guest_launcher
from src.runtime.base import RuntimeBackend
from src.runtime.guest_launcher import LAUNCH_FRAME_LIMIT
from src.runtime.guest_paths import GUEST_TMP, guest_control_path, guest_temp_path
from src.runtime.managed_process import (
    BROKER,
    ProcessGoneError,
    ProcessLaunch,
    ProcessState,
    TerminalSize,
    managed_argv,
    managed_close_argv,
    managed_input,
    managed_status_argv,
    relay_argv,
    validate_guest_token,
)
from src.services.sessions.streams.intents import StreamIntent
from src.services.sessions.streams.manager import StreamManager
from src.services.workspace_targets import WorkspaceTargets
from tests.support.guest import current_token, start_process
from tests.support.runtime import runtime_of
from tests.support.streams import (
    ManagedProcessRuntime,
    control_path,
    intents,
    read_line,
    session_client,
    stream_row,
)
from tests.support.waiting import eventually

TOKEN = {"boot_id": "boot-1", "init_starttime": "42"}


def documents_of(encoded: bytes) -> list[object]:
    """Return the documents on a start command's input."""
    documents: list[object] = []
    while encoded:
        length = int.from_bytes(encoded[:4], "big")
        documents.append(json.loads(encoded[4 : 4 + length]))
        encoded = encoded[4 + length :]
    return documents


def test_a_start_carries_its_command_and_environment_on_its_input_only() -> None:
    launch = ProcessLaunch(
        ["server", "--key", "argv-secret"],
        "/workspace",
        {"TOKEN": "env-secret"},
        "/control/abc",
        TOKEN,
        kind="terminal",
        size=TerminalSize(100, 30),
    )

    argv = managed_argv(launch)

    assert documents_of(managed_input(launch)) == [launch.env, launch.command, BROKER]
    assert "-secret" not in " ".join(argv)
    assert argv[-3:-1] == ["/control/abc", "start"]
    config = json.loads(argv[-1])
    assert config == {
        "kind": "terminal",
        "workdir": "/workspace",
        "isolated_agent": None,
        "expected_token": TOKEN,
        "buffer": 4 * 1024 * 1024,
        "cols": 100,
        "rows": 30,
    }


def test_the_guest_commands_fit_a_windows_command_line() -> None:
    """Of the C runtime; the shell's own limit applies to scripts only."""
    launch = ProcessLaunch(["cat"], control_path="/control/abc", expected_token=TOKEN)

    for argv in (
        managed_argv(launch),
        managed_close_argv("/control/abc"),
        managed_status_argv("/control/abc"),
        relay_argv("/control/abc"),
    ):
        assert sum(len(part) + 3 for part in argv) < 32_767


@pytest.mark.parametrize(
    "parts", [(guest_agent_env, guest_launcher), (guest_channels, guest_broker)]
)
def test_the_modules_of_a_guest_program_define_no_name_twice(
    parts: tuple[ModuleType, ModuleType],
) -> None:
    """Joined to one program, the later one would replace the other's."""
    names = [
        {
            node.id if isinstance(node, ast.Name) else node.name
            for statement in ast.parse(inspect.getsource(part)).body
            for node in (statement, *getattr(statement, "targets", []))
            if isinstance(node, ast.Name | ast.FunctionDef | ast.ClassDef)
        }
        for part in parts
    ]

    assert all(len(each) > 10 for each in names)
    assert names[0] & names[1] == {"TYPE_CHECKING"} & names[0]


def test_too_long_a_command_is_refused_before_it_is_sent() -> None:
    launch = ProcessLaunch(["x" * LAUNCH_FRAME_LIMIT], control_path="/control/abc")

    with pytest.raises(ValueError, match="too long"):
        managed_input(launch)


def test_a_managed_launch_needs_a_control_path_and_a_token() -> None:
    with pytest.raises(ValueError, match="control path"):
        managed_argv(ProcessLaunch(["cat"], expected_token=TOKEN))
    with pytest.raises(ValueError, match="guest token"):
        managed_argv(ProcessLaunch(["cat"], control_path="/control/abc"))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"isolated_home": None}, "agent home"),
        ({"isolated_home": "/root"}, "agent home"),
        ({"command": []}, "agent command"),
        ({"command": ["a", ""]}, "agent command"),
        ({"command": ["a\x00b"]}, "agent command"),
        ({"workdir": None}, "agent workdir"),
        ({"workdir": "relative"}, "agent workdir"),
        ({"workdir": "/a\x00b"}, "agent workdir"),
        ({"process_profile": "agent"}, "Claude authentication"),
        ({"env": {"TOKEN": "x"}}, "empty environment"),
    ],
)
def test_an_invalid_isolated_launch_never_reaches_the_guest(
    change: dict[str, Any], message: str
) -> None:
    launch: dict[str, Any] = {
        "command": ["helper"],
        "workdir": "/workspace",
        "env": {},
        "control_path": "/control/abc",
        "expected_token": TOKEN,
        "process_profile": "helper",
        "isolated_home": guest_temp_path("opencuria-agent-home-" + "0" * 32),
        **change,
    }
    with pytest.raises(ValueError, match=message):
        managed_argv(ProcessLaunch(**launch))


@pytest.mark.parametrize(
    "token",
    [
        None,
        [],
        {},
        {"boot_id": "boot"},
        {**TOKEN, "more": "x"},
        {**TOKEN, "boot_id": ""},
        {**TOKEN, "boot_id": "x" * 129},
        {**TOKEN, "boot_id": 1},
        {**TOKEN, "init_starttime": "soon"},
        {**TOKEN, "init_starttime": 42},
    ],
)
def test_only_complete_evidence_of_a_boot_is_a_token(token: object) -> None:
    with pytest.raises(ValueError, match="Invalid managed guest token"):
        validate_guest_token(token)


def test_the_guests_answer_becomes_a_state() -> None:
    answer = '{"state": "ended", "code": 3, "stdout": 5, "stderr": 0, "new": true}'

    assert ProcessState.parse(answer) == ProcessState("ended", 3, 5, 0)
    assert ProcessState.parse('{"state": "absent"}') == ProcessState("absent")
    for invalid in ("[]", "{}", '{"state": "detached"}', '{"state": ["ended"]}'):
        with pytest.raises((ValueError, TypeError)):
            ProcessState.parse(invalid)


class _Leases:
    """Lease store double holding the one stream owner's lease row."""

    def __init__(self, lease: dict[str, object]) -> None:
        self.lease = lease

    async def get(self, lease_id: str) -> dict[str, object]:
        return self.lease


def manager(
    tmp_path,
    runtime: RuntimeBackend,
    workspace_id: uuid.UUID,
    owner: dict[str, str],
    info: WorkspaceInfo,
    kind: str = "mcp",
) -> StreamManager:
    lease: dict[str, object] = dict(
        owner,
        workspace_id=str(workspace_id),
        instance_id="instance",
        kind=kind,
        expires_at=time.time() + 180,
        state="reserved",
    )
    return StreamManager(
        WorkspaceTargets(lambda _: info, runtime_of(runtime)),
        state_dir=tmp_path,
        lease_store=_Leases(lease),
    )


def _cache_removed(_workspace_id: uuid.UUID) -> WorkspaceInfo:
    raise ValueError("cache removed")


def intent_of(
    owner: dict[str, str],
    workspace: uuid.UUID,
    connection_id: str,
    control_path: str,
    *,
    state: str = "starting",
) -> StreamIntent:
    """Return the durable intent of a stream of *owner* on ``instance``."""
    return {
        "connection_id": connection_id,
        "workspace_id": str(workspace),
        "instance_id": "instance",
        "lease_id": owner["lease_id"],
        "epoch": owner["epoch"],
        "control_path": control_path,
        "state": state,
    }


def lease_of(streams: StreamManager) -> dict[str, object]:
    """Return the lease row the manager's lease store double serves."""
    store = streams.lease_store
    assert isinstance(store, _Leases)
    return store.lease


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["mcp", "computeruse"])
async def test_restart_intents_no_secrets_and_failure_retained(tmp_path, kind):
    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}
    runtime = ManagedProcessRuntime()
    info = WorkspaceInfo(workspace, "instance", "running")
    first = manager(tmp_path, runtime, workspace, owner, info, kind)
    session = await first.stream_start_process(
        workspace,
        "stdio",
        [sys.executable, "-c", "import time; time.sleep(90)"],
        workdir=GUEST_TMP,
        env={"TOKEN": "secret-value"},
        owner=owner,
    )
    assert (await control_path(first, "stdio") / "identity").exists()
    assert "secret-value" not in intents(first).path.read_bytes().decode(
        errors="ignore"
    )
    restarted = manager(tmp_path, runtime, workspace, owner, info, kind)
    runtime.fail_close = True
    assert not await restarted.close_owner_streams(owner["lease_id"])
    assert (await stream_row(restarted, "stdio"))["state"] == "closing"
    runtime.fail_close = False
    info.instance_id = "replacement"
    assert not await restarted.close_owner_streams(owner["lease_id"])
    info.instance_id = "instance"
    assert await restarted.close_owner_streams(owner["lease_id"])
    assert await restarted.close_owner_streams(owner["lease_id"])
    assert (await stream_row(restarted, "stdio"))["workspace_id"] == str(workspace)
    await session_client(session).wait()
    with pytest.raises(ValueError, match="Stream owner has ended"):
        await restarted.stream_start_process(workspace, "other", ["true"], owner=owner)


@pytest.mark.asyncio
async def test_close_joins_spawn_and_multiple_callers(tmp_path):
    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}
    runtime = ManagedProcessRuntime()
    runtime.gate = asyncio.Event()
    m = manager(
        tmp_path,
        runtime,
        workspace,
        owner,
        WorkspaceInfo(workspace, "instance", "running"),
    )
    start = asyncio.create_task(
        m.stream_start_process(
            workspace,
            uuid.uuid4().hex,
            [sys.executable, "-c", 'raise Exception("late")'],
            workdir=GUEST_TMP,
            owner=owner,
        )
    )
    await eventually(lambda: bool(m._streams))
    conn = next(iter(m._streams))
    a = asyncio.create_task(m.stream_close(conn))
    b = asyncio.create_task(m.stream_close(conn))
    await asyncio.sleep(0.4)
    assert not a.done()
    assert not b.done()
    runtime.gate.set()
    with pytest.raises(ProcessGoneError, match="closed"):
        await start
    assert (await a)["closed"]
    assert (await b)["closed"]


@pytest.mark.asyncio
async def test_cancelled_spawn_remains_joinable(tmp_path):
    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}
    runtime = ManagedProcessRuntime()
    runtime.gate = asyncio.Event()
    m = manager(
        tmp_path,
        runtime,
        workspace,
        owner,
        WorkspaceInfo(workspace, "instance", "running"),
    )
    conn = uuid.uuid4().hex
    start = asyncio.create_task(
        m.stream_start_process(
            workspace, conn, ["sleep", "90"], workdir=GUEST_TMP, owner=owner
        )
    )
    await eventually(lambda: conn in m._streams)
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    close = asyncio.create_task(m.close_owner_streams(owner["lease_id"]))
    await asyncio.sleep(0.4)
    assert not close.done()
    runtime.gate.set()
    assert await close
    assert (await stream_row(m, conn))["state"] == "closed"


@pytest.mark.asyncio
async def test_persisted_starting_intent_without_transport(tmp_path):
    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}
    runtime = ManagedProcessRuntime()
    m = manager(
        tmp_path,
        runtime,
        workspace,
        owner,
        WorkspaceInfo(workspace, "instance", "running"),
    )
    path = guest_control_path("crashed")
    await intents(m).reserve(intent_of(owner, workspace, "crashed", path))
    restarted = manager(
        tmp_path,
        runtime,
        workspace,
        owner,
        WorkspaceInfo(workspace, "instance", "running"),
    )
    assert await restarted.close_owner_streams(owner["lease_id"])
    late = ProcessLaunch(["true"], control_path=path)
    assert await start_process(late) == {"ok": False, "code": "closed"}


@pytest.mark.asyncio
@pytest.mark.parametrize("same_instance", [True, False])
@pytest.mark.parametrize(
    ("status", "closed"),
    [
        ("stopped", True),
        ("exited", True),
        ("removed", True),
        ("running", False),
        ("paused", False),
        ("suspended", False),
        ("stopping", False),
        ("unknown", False),
    ],
)
async def test_old_incarnation_status_proof(tmp_path, same_instance, status, closed):
    from src.runtime.base import RuntimeStatus

    class EvidenceRuntime(ManagedProcessRuntime):
        async def get_workspace_status(self, instance_id):
            assert instance_id == "instance"
            return RuntimeStatus(instance_id, status)

        async def close_managed_process(self, instance_id, control_path):
            assert same_instance  # Never exec into the mismatched incarnation.
            raise RuntimeError("guest offline")

    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}
    runtime = EvidenceRuntime()
    info = WorkspaceInfo(
        workspace, "instance" if same_instance else "replacement", "running"
    )
    m = manager(tmp_path, runtime, workspace, owner, info)
    await intents(m).reserve(
        intent_of(owner, workspace, "proof", str(tmp_path / "unused"))
    )
    assert await m.close_owner_streams(owner["lease_id"]) is closed
    assert (await stream_row(m, "proof"))["state"] == (
        "closed" if closed else "closing"
    )


@pytest.mark.asyncio
async def test_recovery_bound_runtime_not_replacement_status(tmp_path):
    from src.runtime.base import RuntimeStatus

    class OldRuntime(ManagedProcessRuntime):
        async def get_workspace_status(self, instance_id):
            assert instance_id == "instance"
            return RuntimeStatus(instance_id, "running")

    class ReplacementRuntime(ManagedProcessRuntime):
        async def get_workspace_status(self, instance_id):
            raise AssertionError("replacement status is not old death evidence")

    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}
    old = OldRuntime()
    m = manager(
        tmp_path,
        ReplacementRuntime(),
        workspace,
        owner,
        WorkspaceInfo(workspace, "replacement", "running"),
    )
    m._runtime = old
    await intents(m).reserve(
        intent_of(owner, workspace, "proof", str(tmp_path / "unused"))
    )
    assert not await m.close_owner_streams(owner["lease_id"])


@pytest.mark.asyncio
async def test_status_error_unknown_not_removed(tmp_path):
    class UnknownRuntime(ManagedProcessRuntime):
        async def get_workspace_status(self, instance_id):
            raise RuntimeError("libvirt disconnected")

        async def workspace_exists(self, instance_id):
            raise RuntimeError("libvirt disconnected")

    assert not await StreamManager._incarnation_gone(UnknownRuntime(), "instance")


@pytest.mark.asyncio
async def test_lease_expiry_capability_and_epoch_rejected(tmp_path):
    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}
    runtime = ManagedProcessRuntime()
    info = WorkspaceInfo(workspace, "instance", "running")
    m = manager(tmp_path, runtime, workspace, owner, info)
    original = lease_of(m)
    original["expires_at"] = time.time() - 1
    with pytest.raises(ValueError, match="Invalid or ended stream lease"):
        await m.stream_start_process(workspace, "expired", ["true"], owner=owner)
    original["expires_at"] = time.time() + 180
    runtime.managed = False
    with pytest.raises(ValueError, match="Invalid or ended stream lease"):
        await m.stream_start_process(workspace, "unsupported", ["true"], owner=owner)
    runtime.managed = True
    m.epoch = "new-runner-epoch"
    with pytest.raises(ValueError, match="Invalid or ended stream lease"):
        await m.stream_start_process(workspace, "old-epoch", ["true"], owner=owner)
    assert not m._streams
    assert await m.stream_record("expired") is None


def test_intent_storage_private_modes(tmp_path):
    from src.services.sessions.streams.intents import StreamIntentStore

    state = tmp_path / "state"
    state.mkdir(mode=0o755)
    store = StreamIntentStore(state)
    assert state.stat().st_mode & 0o777 == 0o700
    assert store.path.stat().st_mode & 0o777 == 0o600


@pytest.mark.asyncio
async def test_qemu_connection_error_not_absence():
    from unittest.mock import Mock

    from src.runtime.qemu.runtime import QemuRuntime

    runtime = object.__new__(QemuRuntime)
    runtime._domain_name = lambda instance_id: instance_id
    runtime._get_domain = Mock(side_effect=RuntimeError("connection unavailable"))
    with pytest.raises(RuntimeError):
        await runtime.get_workspace_status("old-instance")
    with pytest.raises(RuntimeError):
        await runtime.workspace_exists("old-instance")
    assert not await StreamManager._incarnation_gone(runtime, "old-instance")


@pytest.mark.asyncio
async def test_qemu_paused_and_shutting_down_not_dead():
    from unittest.mock import Mock

    import libvirt

    from src.runtime.qemu.runtime import QemuRuntime

    runtime = object.__new__(QemuRuntime)
    runtime._domain_name = lambda instance_id: instance_id
    for state in (
        libvirt.VIR_DOMAIN_PAUSED,
        libvirt.VIR_DOMAIN_SHUTDOWN,
        libvirt.VIR_DOMAIN_PMSUSPENDED,
    ):
        runtime._get_domain = Mock(
            return_value=Mock(state=lambda state=state: (state, 0))
        )
        assert not await StreamManager._incarnation_gone(runtime, "old-instance")
    runtime._get_domain = Mock(
        return_value=Mock(state=lambda: (libvirt.VIR_DOMAIN_SHUTOFF, 0))
    )
    assert await StreamManager._incarnation_gone(runtime, "old-instance")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "expected"),
    [("stopped", True), ("removed", True), ("unknown", False), ("running", False)],
)
async def test_confirm_workspace_ended_durable_without_cache(
    tmp_path, status, expected
):
    from src.runtime.base import RuntimeStatus

    class ProofRuntime(ManagedProcessRuntime):
        async def get_workspace_status(self, instance_id):
            assert instance_id == "instance"
            return RuntimeStatus(instance_id, status)

        async def close_managed_process(self, instance_id, control_path):
            raise AssertionError("must not exec")

    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}
    m = manager(
        tmp_path,
        ProofRuntime(),
        workspace,
        owner,
        WorkspaceInfo(workspace, "replacement", "running"),
    )
    m._runtime = ProofRuntime()
    m._targets = WorkspaceTargets(_cache_removed, m._targets.get_runtime)
    await intents(m).reserve(
        intent_of(owner, workspace, "ended", "unused", state="closing")
    )
    assert await m.confirm_workspace_ended(workspace, "instance") is expected
    assert (await stream_row(m, "ended"))["state"] == (
        "closed" if expected else "closing"
    )
    if expected:
        with pytest.raises(ValueError, match="Stream owner has ended"):
            await intents(m).reserve(intent_of(owner, workspace, "late", "unused"))


@pytest.mark.asyncio
async def test_confirmation_pending_spawn_bounded_and_retained(tmp_path, monkeypatch):
    from src.runtime.base import RuntimeStatus

    monkeypatch.setattr(
        "src.services.sessions.streams.manager.STREAM_SETTLE_TIMEOUT", 0.05
    )

    class ProofRuntime(ManagedProcessRuntime):
        async def get_workspace_status(self, instance_id):
            return RuntimeStatus(instance_id, "stopped")

    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}
    m = manager(
        tmp_path,
        ProofRuntime(),
        workspace,
        owner,
        WorkspaceInfo(workspace, "instance", "running"),
    )
    await intents(m).reserve(intent_of(owner, workspace, "pending", "unused"))
    from src.services.sessions.streams.session import StreamSession

    m._streams["pending"] = StreamSession(
        "pending",
        workspace,
        "process",
        None,
        ProofRuntime(),
        owner={"lease_id": owner["lease_id"], "epoch": owner["epoch"]},
    )
    assert not await m.confirm_workspace_ended(workspace, "instance")
    assert (await stream_row(m, "pending"))["state"] == "starting"
    m._streams["pending"].spawn_settled.set()
    assert await m.confirm_workspace_ended(workspace, "instance")


@pytest.mark.asyncio
async def test_token_persisted_before_runtime_spawn(tmp_path):
    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}

    class CheckingRuntime(ManagedProcessRuntime):
        async def spawn_process(self, instance_id, launch: ProcessLaunch):
            token = (await stream_row(m, "token-stream"))["guest_token"]
            assert token is not None
            assert json.loads(token) == launch.expected_token == current_token()
            return await super().spawn_process(instance_id, launch)

    m = manager(
        tmp_path,
        CheckingRuntime(),
        workspace,
        owner,
        WorkspaceInfo(workspace, "instance", "running"),
    )
    await m.stream_start_process(
        workspace, "token-stream", ["sleep", "90"], workdir=GUEST_TMP, owner=owner
    )
    assert (await m.stream_close("token-stream"))["closed"]


@pytest.mark.asyncio
async def test_probe_completion_rechecks_ended_lease(tmp_path):
    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}

    class ProbeRuntime(ManagedProcessRuntime):
        async def probe_managed_token(self, instance_id):
            lease_of(m)["state"] = "closing"
            return current_token()

        async def spawn_process(self, *args, **kwargs):
            raise AssertionError("must not launch after queued probe")

    m = manager(
        tmp_path,
        ProbeRuntime(),
        workspace,
        owner,
        WorkspaceInfo(workspace, "instance", "running"),
    )
    with pytest.raises(ValueError, match="during guest probe"):
        await m.stream_start_process(workspace, "ended-probe", ["true"], owner=owner)
    assert await m.stream_record("ended-probe") is None


@pytest.mark.asyncio
async def test_shared_desktop_unhold_preserves_mcp_streams_but_release_closes_them(
    tmp_path,
):
    from unittest.mock import AsyncMock

    from src.models import DesktopSession
    from src.services.sessions.desktop.lease_store import DesktopLeaseStore
    from src.services.sessions.desktop.manager import DesktopManager

    workspace = uuid.uuid4()
    store = DesktopLeaseStore(tmp_path)
    runtime = ManagedProcessRuntime()
    info = WorkspaceInfo(workspace, "instance", "running")
    streams = StreamManager(
        WorkspaceTargets(lambda _: info, runtime_of(runtime)),
        lease_store=store,
        state_dir=tmp_path,
        epoch="epoch",
    )
    desktop = DesktopManager(
        get_cached=lambda _: info,
        get_runtime=runtime_of(runtime),
        lease_store=store,
        epoch="epoch",
        close_owner_streams=streams.close_owner_streams,
    )
    desktop._ensure_desktop_process_locked = AsyncMock(
        side_effect=lambda *a, **kw: desktop._desktop_sessions.setdefault(
            workspace, DesktopSession(workspace, "instance")
        )
    )
    desktop._verify_binding = AsyncMock()
    desktop._stop_desktop_process = AsyncMock(
        side_effect=lambda *a, **kw: desktop._desktop_sessions.pop(workspace, None)
    )
    intent = {
        "lease_id": "shared-agent",
        "kind": "computeruse",
        "owner_id": "agent",
        "epoch": "epoch",
        "revision": 1,
    }
    owner = {"lease_id": "shared-agent", "epoch": "epoch"}
    await desktop.desktop_action(workspace, "reserve", intent)
    clients = []
    try:
        for name in ("cua", "playwright"):
            session = await streams.stream_start_process(
                workspace,
                name,
                ["/bin/cat"],
                workdir=str(tmp_path),
                owner=owner,
            )
            clients.append(session_client(session))
        await desktop.desktop_action(
            workspace, "hold", {**intent, "activation_revision": 1}
        )
        await desktop.desktop_action(
            workspace, "unhold", {**intent, "activation_revision": 2}
        )
        for client in clients:
            assert client.state is None
            await client.write(b"still alive\n")
            assert await read_line(client) == b"still alive\n"
        await desktop.desktop_action(
            workspace, "hold", {**intent, "activation_revision": 3}
        )
    finally:
        result = await desktop.desktop_action(workspace, "release", intent)
        assert result["ok"]
    for client in clients:
        assert await asyncio.wait_for(client.wait(), 5) != 0
    assert not await store.list_unfinished(str(workspace))


def test_a_launch_repr_never_shows_the_agent_credentials():
    launch = ProcessLaunch(["claude"], env={"CLAUDE_CODE_OAUTH_TOKEN": "repr-secret"})

    assert "repr-secret" not in repr(launch)
    assert "claude" in repr(launch)
