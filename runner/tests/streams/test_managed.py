"""Real guest-script subprocesses exercise restart/late-start kill fencing."""

import asyncio
import json
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.runtime.guest_paths import GUEST_TMP
from src.runtime.managed_process import (
    ProcessLaunch,
    managed_argv,
)
from src.services.sessions.streams.manager import StreamManager
from tests.support.streams import ManagedProcessRuntime, current_token


@pytest.fixture(autouse=True)
def local_control_root(tmp_path, monkeypatch):
    """Use real scripts without requiring root guest-filesystem permissions."""
    monkeypatch.setattr(
        "src.services.sessions.streams.start.STREAM_CONTROL_ROOT",
        str(tmp_path / "guest-streams"),
    )


async def launch(path, code):
    return await asyncio.create_subprocess_exec(
        *managed_argv(
            ProcessLaunch(
                command=[sys.executable, "-c", code],
                workdir=None,
                env={},
                control_path=str(path),
                expected_token=current_token(),
            )
        ),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


async def published(path):
    for _ in range(200):
        if (path / "identity").exists():
            return json.loads((path / "identity").read_text())
        await asyncio.sleep(0.01)
    raise AssertionError("identity not published")


@pytest.mark.asyncio
async def test_anchor_retains_descendants_and_recovery_close(tmp_path):
    path = tmp_path / "control"
    proc = await launch(
        path,
        "import subprocess,sys; subprocess.Popen([sys.executable,'-c',"
        "'import time; time.sleep(90)']); print('ready',flush=True)",
    )
    await published(path)
    assert await proc.stdout.readline() == b"ready\n"
    await asyncio.sleep(0.1)
    assert proc.returncode is None
    assert await ManagedProcessRuntime().close_managed_process("instance", str(path))
    await asyncio.wait_for(proc.wait(), 10)
    late = await launch(path, "raise Exception('must not execute')")
    assert await late.wait() == 125


@pytest.mark.asyncio
async def test_close_before_start_is_durable(tmp_path):
    path = tmp_path / "control"
    runtime = ManagedProcessRuntime()
    await runtime.close_managed_process("instance", str(path))
    proc = await launch(path, "raise Exception('late')")
    assert await proc.wait() == 125
    await runtime.close_managed_process("instance", str(path))


@pytest.mark.asyncio
async def test_pid_reuse_is_unknown_not_killed(tmp_path):
    path = tmp_path / "control"
    proc = await launch(path, "import time; time.sleep(90)")
    identity = await published(path)
    identity["starttime"] = "wrong"
    (path / "identity").write_text(json.dumps(identity))
    with pytest.raises(RuntimeError):
        await ManagedProcessRuntime().close_managed_process("instance", str(path))
    assert proc.returncode is None
    stat = await asyncio.to_thread(Path(f"/proc/{identity['pid']}/stat").read_text)
    identity["starttime"] = str(int(stat.rsplit(")", 1)[1].split()[19]))
    (path / "identity").write_text(json.dumps(identity))
    await ManagedProcessRuntime().close_managed_process("instance", str(path))
    await proc.wait()


@pytest.mark.asyncio
async def test_old_guest_boot_never_signals_new_group(tmp_path):
    path = tmp_path / "control"
    path.mkdir()
    (path / "identity").write_text(json.dumps({"boot_id": "old-boot", "pid": 1}))
    assert await ManagedProcessRuntime().close_managed_process("instance", str(path))
    proc = await launch(path, "raise Exception()")
    assert await proc.wait() == 125


def manager(tmp_path, runtime, workspace_id, owner, info, kind="mcp"):
    lease = dict(
        owner,
        workspace_id=str(workspace_id),
        instance_id="instance",
        kind=kind,
        expires_at=time.time() + 180,
        state="reserved",
    )

    class Leases:
        async def get(self, lease_id):
            return lease

    return StreamManager(
        get_cached=lambda _: info,
        get_runtime=lambda _: runtime,
        state_dir=tmp_path,
        lease_store=Leases(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["mcp", "computeruse"])
async def test_restart_intents_no_secrets_and_failure_retained(tmp_path, kind):
    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}
    runtime = ManagedProcessRuntime()
    info = SimpleNamespace(instance_id="instance")
    first = manager(tmp_path, runtime, workspace, owner, info, kind)
    session = await first.stream_start_process(
        workspace,
        "stdio",
        [sys.executable, "-c", "import time; time.sleep(90)"],
        workdir=GUEST_TMP,
        env={"TOKEN": "secret-value"},
        owner=owner,
    )
    row = await first.stream_record("stdio")
    await published(Path(row["control_path"]))
    assert "secret-value" not in first.intent_store.path.read_bytes().decode(
        errors="ignore"
    )
    restarted = manager(tmp_path, runtime, workspace, owner, info, kind)
    runtime.fail_close = True
    assert not await restarted.close_owner_streams(owner["lease_id"])
    assert (await restarted.stream_record("stdio"))["state"] == "closing"
    runtime.fail_close = False
    info.instance_id = "replacement"
    assert not await restarted.close_owner_streams(owner["lease_id"])
    info.instance_id = "instance"
    assert await restarted.close_owner_streams(owner["lease_id"])
    assert await restarted.close_owner_streams(owner["lease_id"])
    assert (await restarted.stream_record("stdio"))["workspace_id"] == str(workspace)
    await session.handle.handle.wait()
    with pytest.raises(ValueError, match="Stream owner has ended"):
        await restarted.stream_start_process(workspace, "other", ["true"], owner=owner)


@pytest.mark.asyncio
async def test_close_joins_spawn_and_multiple_callers(tmp_path):
    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}
    runtime = ManagedProcessRuntime()
    runtime.gate = asyncio.Event()
    m = manager(
        tmp_path, runtime, workspace, owner, SimpleNamespace(instance_id="instance")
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
    while not m._streams:
        await asyncio.sleep(0.01)
    conn = next(iter(m._streams))
    a = asyncio.create_task(m.stream_close(conn))
    b = asyncio.create_task(m.stream_close(conn))
    await asyncio.sleep(0.4)
    assert not a.done()
    assert not b.done()
    runtime.gate.set()
    with pytest.raises(ValueError, match="Duplicate connection_id"):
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
        tmp_path, runtime, workspace, owner, SimpleNamespace(instance_id="instance")
    )
    conn = uuid.uuid4().hex
    start = asyncio.create_task(
        m.stream_start_process(
            workspace, conn, ["sleep", "90"], workdir=GUEST_TMP, owner=owner
        )
    )
    while conn not in m._streams:
        await asyncio.sleep(0.01)
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    close = asyncio.create_task(m.close_owner_streams(owner["lease_id"]))
    await asyncio.sleep(0.4)
    assert not close.done()
    runtime.gate.set()
    assert await close
    assert (await m.stream_record(conn))["state"] == "closed"


@pytest.mark.asyncio
async def test_persisted_starting_intent_without_transport(tmp_path):
    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}
    runtime = ManagedProcessRuntime()
    m = manager(
        tmp_path, runtime, workspace, owner, SimpleNamespace(instance_id="instance")
    )
    path = str(tmp_path / "guest-control")
    await m.intent_store.reserve(
        dict(
            owner,
            connection_id="crashed",
            workspace_id=str(workspace),
            instance_id="instance",
            control_path=path,
            state="starting",
        )
    )
    restarted = manager(
        tmp_path, runtime, workspace, owner, SimpleNamespace(instance_id="instance")
    )
    assert await restarted.close_owner_streams(owner["lease_id"])
    proc = await launch(Path(path), "raise Exception()")
    assert await proc.wait() == 125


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
    info = SimpleNamespace(instance_id="instance" if same_instance else "replacement")
    m = manager(tmp_path, runtime, workspace, owner, info)
    await m.intent_store.reserve(
        dict(
            owner,
            connection_id="proof",
            workspace_id=str(workspace),
            instance_id="instance",
            control_path=str(tmp_path / "unused"),
            state="starting",
        )
    )
    assert await m.close_owner_streams(owner["lease_id"]) is closed
    assert (await m.stream_record("proof"))["state"] == (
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
        SimpleNamespace(instance_id="replacement"),
    )
    m._runtime = old
    await m.intent_store.reserve(
        dict(
            owner,
            connection_id="proof",
            workspace_id=str(workspace),
            instance_id="instance",
            control_path=str(tmp_path / "unused"),
            state="starting",
        )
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
    info = SimpleNamespace(instance_id="instance")
    m = manager(tmp_path, runtime, workspace, owner, info)
    original = await m.lease_store.get(owner["lease_id"])
    original["expires_at"] = time.time() - 1
    with pytest.raises(ValueError, match="Invalid or ended stream lease"):
        await m.stream_start_process(workspace, "expired", ["true"], owner=owner)
    original["expires_at"] = time.time() + 180
    runtime.supports_managed_process = False
    with pytest.raises(ValueError, match="Invalid or ended stream lease"):
        await m.stream_start_process(workspace, "unsupported", ["true"], owner=owner)
    runtime.supports_managed_process = True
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
async def test_failed_child_launch_identity_not_false_live(tmp_path):
    path = tmp_path / "failed-child"
    proc = await asyncio.create_subprocess_exec(
        *managed_argv(
            ProcessLaunch(
                command=["/definitely/not/an/executable"],
                workdir=None,
                env={},
                control_path=str(path),
                expected_token=current_token(),
            )
        ),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    await published(path)
    await proc.communicate()
    assert proc.returncode != 0
    assert await ManagedProcessRuntime().close_managed_process("instance", str(path))
    late = await launch(path, 'raise Exception("late")')
    assert await late.wait() == 125


@pytest.mark.asyncio
async def test_supervisor_drops_stdin_while_descendant_lives(tmp_path):
    path = tmp_path / "stdin"
    proc = await asyncio.create_subprocess_exec(
        *managed_argv(
            ProcessLaunch(
                command=[
                    sys.executable,
                    "-c",
                    (
                        "import subprocess,sys; subprocess.Popen([sys.executable,'-c',"
                        "'import time; time.sleep(90)'],stdin=subprocess.DEVNULL); "
                        "print('ready',flush=True)"
                    ),
                ],
                workdir=None,
                env={},
                control_path=str(path),
                expected_token=current_token(),
            )
        ),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    identity = await published(path)
    assert await proc.stdout.readline() == b"ready\n"
    for _ in range(100):
        if not Path(f"/proc/{identity['pid']}/fd/0").exists():
            break
        await asyncio.sleep(0.01)
    assert not Path(f"/proc/{identity['pid']}/fd/0").exists()
    assert proc.returncode is None
    await ManagedProcessRuntime().close_managed_process("instance", str(path))
    await proc.wait()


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

        async def close_managed_process(self, *args):
            raise AssertionError("must not exec")

    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}
    m = manager(
        tmp_path,
        ProofRuntime(),
        workspace,
        owner,
        SimpleNamespace(instance_id="replacement"),
    )
    m._runtime = ProofRuntime()
    m._get_cached = lambda _: (_ for _ in ()).throw(ValueError("cache removed"))
    await m.intent_store.reserve(
        dict(
            owner,
            connection_id="ended",
            workspace_id=str(workspace),
            instance_id="instance",
            control_path="unused",
            state="closing",
        )
    )
    assert await m.confirm_workspace_ended(workspace, "instance") is expected
    assert (await m.stream_record("ended"))["state"] == (
        "closed" if expected else "closing"
    )
    if expected:
        with pytest.raises(ValueError, match="Stream owner has ended"):
            await m.intent_store.reserve(
                dict(
                    owner,
                    connection_id="late",
                    workspace_id=str(workspace),
                    instance_id="instance",
                    control_path="unused",
                    state="starting",
                )
            )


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
        SimpleNamespace(instance_id="instance"),
    )
    await m.intent_store.reserve(
        dict(
            owner,
            connection_id="pending",
            workspace_id=str(workspace),
            instance_id="instance",
            control_path="unused",
            state="starting",
        )
    )
    from src.services.sessions.streams.session import StreamSession

    m._streams["pending"] = StreamSession(
        "pending", workspace, "process", None, ProofRuntime(), owner=owner
    )
    assert not await m.confirm_workspace_ended(workspace, "instance")
    assert (await m.stream_record("pending"))["state"] == "starting"
    m._streams["pending"].spawn_settled.set()
    assert await m.confirm_workspace_ended(workspace, "instance")


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["boot_id", "init_starttime"])
async def test_prepared_deferred_launch_rejects_old_guest_token(tmp_path, field):
    token = current_token()
    token[field] = "old-boot" if field == "boot_id" else str(int(token[field]) + 1)
    path = tmp_path / "deferred"
    marker = tmp_path / "must-not-run"
    argv = managed_argv(
        ProcessLaunch(
            command=[
                sys.executable,
                "-c",
                f"from pathlib import Path; Path({str(marker)!r}).touch()",
            ],
            workdir=None,
            env={},
            control_path=str(path),
            expected_token=token,
        )
    )
    # Transport executes an argv prepared for an earlier incarnation.
    await asyncio.sleep(0.01)
    proc = await asyncio.create_subprocess_exec(*argv)
    assert await proc.wait() == 125
    assert not marker.exists()
    assert not (path / "identity").exists()


@pytest.mark.asyncio
async def test_token_persisted_before_runtime_spawn(tmp_path):
    workspace = uuid.uuid4()
    owner = {"lease_id": str(uuid.uuid4()), "epoch": str(uuid.uuid4())}

    class CheckingRuntime(ManagedProcessRuntime):
        async def spawn_process(self, instance_id, launch: ProcessLaunch):
            row = await m.stream_record("token-stream")
            assert (
                json.loads(row["guest_token"])
                == launch.expected_token
                == current_token()
            )
            return await super().spawn_process(instance_id, launch)

    m = manager(
        tmp_path,
        CheckingRuntime(),
        workspace,
        owner,
        SimpleNamespace(instance_id="instance"),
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
            row = await m.lease_store.get(owner["lease_id"])
            row["state"] = "closing"
            return current_token()

        async def spawn_process(self, *args, **kwargs):
            raise AssertionError("must not launch after queued probe")

    m = manager(
        tmp_path,
        ProbeRuntime(),
        workspace,
        owner,
        SimpleNamespace(instance_id="instance"),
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
    info = SimpleNamespace(instance_id="instance")
    streams = StreamManager(
        get_cached=lambda _: info,
        get_runtime=lambda _: runtime,
        lease_store=store,
        state_dir=tmp_path,
        epoch="epoch",
    )
    desktop = DesktopManager(
        get_cached=lambda _: info,
        get_runtime=lambda _: runtime,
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
    owner = {"lease_id": intent["lease_id"], "epoch": intent["epoch"]}
    await desktop.desktop_action(workspace, "reserve", intent)
    processes = []
    try:
        for name in ("cua", "playwright"):
            session = await streams.stream_start_process(
                workspace,
                name,
                ["/bin/cat"],
                workdir=str(tmp_path),
                owner=owner,
            )
            processes.append(session.handle.handle)
        await desktop.desktop_action(
            workspace, "hold", {**intent, "activation_revision": 1}
        )
        await desktop.desktop_action(
            workspace, "unhold", {**intent, "activation_revision": 2}
        )
        for proc in processes:
            assert proc.returncode is None
            proc.stdin.write(b"still alive\n")
            await proc.stdin.drain()
            assert await asyncio.wait_for(proc.stdout.readline(), 3) == b"still alive\n"
        await desktop.desktop_action(
            workspace, "hold", {**intent, "activation_revision": 3}
        )
    finally:
        result = await desktop.desktop_action(workspace, "release", intent)
        assert result["ok"]
    for proc in processes:
        assert await asyncio.wait_for(proc.wait(), 5) != 0
    assert not await store.list_unfinished(str(workspace))
