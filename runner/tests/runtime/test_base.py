"""The runtime interface: its output budgets, command shape and fail-closed defaults."""

from __future__ import annotations

import base64
import json
from collections.abc import Awaitable, Callable

import pytest
from typing_extensions import override

from src.runtime.base import (
    PROBE_OUTPUT_LIMIT,
    CommandOutputLimitError,
    GuestCommand,
    ProcessHandle,
    PtyHandle,
    PtyLaunch,
    RuntimeBackend,
    WorkspaceConfig,
    base64_output_limit,
)
from src.runtime.managed_process import (
    ProcessLaunch,
    guest_token_argv,
    managed_close_argv,
    managed_status_argv,
)
from tests.support.local_runtime import run_guest_command_sync
from tests.support.runtime import ProbedRuntime


class ScriptedRuntime(ProbedRuntime):
    """Answers every guest command with one prepared result and records it."""

    def __init__(self, code: int = 0, output: str = "") -> None:
        self.answer = (code, output)
        self.commands: list[tuple[str, GuestCommand]] = []

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        self.commands.append((instance_id, command))
        return self.answer


@pytest.mark.parametrize("size", [0, 1, 2, 3, 56, 57, 58, 114, 1000, 1024 * 1024])
def test_the_base64_budget_is_exactly_what_base64_prints(size) -> None:
    printed = base64.encodebytes(b"\xff" * size)
    assert base64_output_limit(size) == len(printed)


def test_an_output_limit_error_names_its_limit() -> None:
    error = CommandOutputLimitError(4096)
    assert error.limit == 4096
    assert str(error) == "Command output exceeded 4096 bytes"


async def test_a_command_reaches_the_runtime_with_its_budget_and_context() -> None:
    runtime = ScriptedRuntime(3, "out")
    assert await runtime.exec_command_wait(
        "guest", ["ls", "-la"], "/workspace", {"A": "b"}, max_output=10
    ) == (3, "out")
    assert runtime.commands == [
        ("guest", GuestCommand(["ls", "-la"], 10, "/workspace", {"A": "b"}))
    ]


async def test_the_managed_token_probe_reads_the_guest_incarnation() -> None:
    runtime = ScriptedRuntime(0, '{"boot_id": "boot-1", "init_starttime": "42"}\n')
    assert await runtime.probe_managed_token("guest") == {
        "boot_id": "boot-1",
        "init_starttime": "42",
    }
    [(instance_id, command)] = runtime.commands
    assert instance_id == "guest"
    assert command.argv == guest_token_argv()
    assert command.max_output == PROBE_OUTPUT_LIMIT


def test_the_token_probe_program_answers_a_valid_token_on_linux() -> None:
    result = run_guest_command_sync(guest_token_argv())
    assert result.returncode == 0, result.stderr
    token = json.loads(result.stdout)
    assert set(token) == {"boot_id", "init_starttime"}
    assert token["init_starttime"].isdigit()


@pytest.mark.parametrize(
    ("code", "output", "error"),
    [
        (1, "", RuntimeError),
        (0, '{"boot_id": "boot-1"}', ValueError),
        (0, '{"boot_id": "boot-1", "init_starttime": "soon"}', ValueError),
        (0, "not json", ValueError),
    ],
)
async def test_a_failed_or_malformed_token_probe_is_refused(
    code, output, error
) -> None:
    with pytest.raises(error):
        await ScriptedRuntime(code, output).probe_managed_token("guest")


async def test_a_managed_close_is_true_only_when_the_guest_confirms_it() -> None:
    runtime = ScriptedRuntime(0)
    assert await runtime.close_managed_process("guest", "/control/abc") is True
    [(_, command)] = runtime.commands
    assert command.argv == managed_close_argv("/control/abc")
    assert command.max_output == PROBE_OUTPUT_LIMIT
    with pytest.raises(RuntimeError, match="termination unverified"):
        await ScriptedRuntime(1).close_managed_process("guest", "/control/abc")


async def test_what_the_guest_knows_about_a_process_is_told_or_an_error() -> None:
    runtime = ScriptedRuntime(0, '{"state": "ended", "code": 3}\n')
    state = await runtime.process_state("guest", "/control/abc")
    assert (state.status, state.code) == ("ended", 3)
    assert runtime.commands[0][1].argv == managed_status_argv("/control/abc")

    with pytest.raises(RuntimeError, match="state unavailable"):
        await ScriptedRuntime(1).process_state("guest", "/control/abc")


async def test_optional_capabilities_default_to_safe_answers() -> None:
    runtime = ScriptedRuntime()
    assert runtime.supports_managed_process is False
    assert runtime.is_transport_failure(ConnectionResetError()) is False
    await runtime.validate_reconfigure(
        "guest", qemu_vcpus=64, qemu_memory_mb=1, qemu_disk_size_gb=1
    )
    inventory = await runtime.inventory()
    assert (inventory.complete, inventory.errors, inventory.resources) == (
        False,
        ["Inventory unsupported"],
        [],
    )
    assert runtime.commands == []


def _unsupported(runtime: RuntimeBackend) -> list[Callable[[], Awaitable[object]]]:
    handle = ProcessHandle("guest", object())
    pty = PtyHandle("guest", object())
    config = WorkspaceConfig("ws", "/images/base.qcow2")
    return [
        lambda: runtime.reconfigure_workspace(
            "guest", qemu_vcpus=1, qemu_memory_mb=1, qemu_disk_size_gb=1, restart=True
        ),
        lambda: runtime.exec_with_input("guest", ["cat"], b"x", max_output=1),
        lambda: runtime.spawn_process("guest", ProcessLaunch(["cat"], "/", {})),
        lambda: runtime.attach_process("guest", "/control/abc"),
        lambda: runtime.start_command(
            "guest", GuestCommand(["true"], max_output=1), "/control/abc"
        ),
        lambda: runtime.command_result(handle, max_output=1),
        lambda: runtime.process_read(handle),
        lambda: runtime.process_output(handle),
        lambda: runtime.process_write(handle, b"x"),
        lambda: runtime.process_write_eof(handle),
        lambda: runtime.process_wait(handle),
        lambda: runtime.process_detach(handle),
        lambda: runtime.process_release(handle),
        lambda: runtime.process_close(handle),
        lambda: runtime.attach_pty("guest", "/control/abc"),
        lambda: runtime.pty_output(pty),
        lambda: runtime.pty_detach(pty),
        lambda: runtime.create_image_instance("guest", "snapshot"),
        lambda: runtime.delete_image_instance("image-1"),
        lambda: runtime.create_workspace_from_image_instance("image-1", config),
    ]


async def test_unsupported_operations_fail_closed_without_guest_effects() -> None:
    runtime = ScriptedRuntime()
    operations = _unsupported(runtime)
    for operation in operations:
        with pytest.raises(NotImplementedError):
            await operation()
    assert runtime.commands == []
    with pytest.raises(NotImplementedError):
        runtime.process_ack(ProcessHandle("guest", object()), "stdout", 1)
    assert len(operations) == 20


def test_launch_reprs_never_show_their_environment():
    env = {"ANTHROPIC_API_KEY": "sk-ant-repr-secret"}

    for launch in (
        GuestCommand(["true"], max_output=1, env=env),
        PtyLaunch("/control/t", env=env),
    ):
        assert "sk-ant-repr-secret" not in repr(launch)
        assert launch.env == env
