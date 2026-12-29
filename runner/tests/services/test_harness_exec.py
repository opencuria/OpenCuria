"""Exec frames retain separate streams, permissive decoding and failure behavior."""

from __future__ import annotations

import asyncio
import base64
import binascii
import dataclasses
import hashlib
import sqlite3
import tracemalloc
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from src.models import WorkspaceInfo
from src.runtime.base import CommandOutputLimitError
from src.runtime.guest_paths import GUEST_TMP, guest_control_path
from src.runtime.managed_process import ProcessLaunch
from src.services.harness_exec import (
    HARNESS_OUTPUT_LIMIT,
    HARNESS_STREAM_LIMIT,
    CommandInterruptedError,
    HarnessCommand,
    HarnessExecService,
)
from src.services.request_store import RequestStore
from src.services.workspace_targets import WorkspaceTargets
from tests.support.guest import RawClient, is_running, kill, pid_of, process_state
from tests.support.streams import ManagedProcessRuntime
from tests.support.waiting import eventually

WORKSPACE = uuid.UUID(int=1)


def _frame(stdout: bytes, stderr: bytes, code: int = 0) -> str:
    return (
        "OPENCURIA_STDOUT\n"
        + base64.encodebytes(stdout).decode("ascii")
        + "OPENCURIA_STDERR\n"
        + base64.encodebytes(stderr).decode("ascii")
        + f"EXIT:{code}\n"
    )


@pytest.mark.parametrize(
    ("stdout", "stderr"),
    [
        (b"", b""),
        (b"output\n", b""),
        (b"", b"error\n"),
        (b"out\n" * 1000, b"err\n" * 1000),
        ("Grüße 🌍\n".encode(), "警告\n".encode()),
        (b"\x00\xff\xc3\x28", b"\xfe\x00\n"),
        (b"OPENCURIA_STDERR\nEXIT:9", b"OPENCURIA_STDOUT"),
    ],
)
def test_separate_streams_and_utf8_replacement(stdout: bytes, stderr: bytes) -> None:
    """Wrapped/binary output and marker-like command text survive decoding."""
    assert HarnessExecService._parse_harness_exec_output(_frame(stdout, stderr)) == (
        stdout.decode("utf-8", errors="replace"),
        stderr.decode("utf-8", errors="replace"),
    )


@pytest.mark.parametrize(
    "output", ["", "raw error: ü", "OPENCURIA_STDOUT\nb3V0", "OPENCURIA_STDERR\n"]
)
def test_missing_markers_return_raw_output(output: str) -> None:
    """A failed wrapper's diagnostic remains available without decoding."""
    assert HarnessExecService._parse_harness_exec_output(output) == (output, "")


@pytest.mark.parametrize(
    "whitespace", [" \t\r\n\v\f\x1c\x1f", "\x85\xa0\u2003\u2028\u3000"]
)
def test_whitespace_and_permissive_base64(whitespace: str) -> None:
    """The original split/b64decode contract accepts all Unicode whitespace."""
    out = whitespace.join("b3V0") + "!?"
    err = whitespace.join("ZXJy")
    frame = f"OPENCURIA_STDOUT{out}OPENCURIA_STDERR{err}EXIT:0"
    assert HarnessExecService._parse_harness_exec_output(frame) == ("out", "err")


@pytest.mark.parametrize("whitespace", ["\n\t\x1e", "\u2003\xa0"])
def test_whitespace_only_streams(whitespace: str) -> None:
    frame = f"OPENCURIA_STDOUT{whitespace}OPENCURIA_STDERR{whitespace}EXIT:0"
    assert HarnessExecService._parse_harness_exec_output(frame) == ("", "")


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
@pytest.mark.parametrize(
    ("payload", "exception"), [("a", binascii.Error), ("ñ", ValueError)]
)
def test_invalid_payload_still_raises(
    stream: str, payload: str, exception: type[Exception]
) -> None:
    """Malformed data cannot silently turn into a successful empty result."""
    out = payload if stream == "stdout" else "b3V0"
    err = payload if stream == "stderr" else "ZXJy"
    with pytest.raises(exception):
        HarnessExecService._parse_harness_exec_output(
            f"OPENCURIA_STDOUT\n{out}\nOPENCURIA_STDERR\n{err}\nEXIT:0"
        )


def _fuzz(seed: str, size: int) -> bytes:
    """Return *size* deterministic pseudo-random bytes for *seed*."""
    return hashlib.shake_256(seed.encode()).digest(size)


def _decoded(payload: str) -> str | ValueError:
    """Decode like the base64 contract, or return its error (binascii.Error)."""
    try:
        return base64.b64decode("".join(payload.split())).decode(
            "utf-8", errors="replace"
        )
    except ValueError as exc:
        return exc


def test_permissive_payloads_match_base64_contract() -> None:
    """Exercise whitespace, punctuation, padding and invalid data together."""
    noise = " \t\r\n\v\f\x1c\x85\xa0\u2003\u2028\u3000!?"
    for index in range(256):
        encoded = base64.b64encode(_fuzz(f"data-{index}", index)).decode()
        picks = _fuzz(f"noise-{index}", len(encoded))
        payload = "".join(
            char + noise[pick % len(noise)]
            for char, pick in zip(encoded, picks, strict=True)
        )
        if index % 3 == 0:
            payload = payload.rstrip("=" + noise)
        if index % 5 == 0:
            payload += "ñ"
        frame = f"OPENCURIA_STDOUT{payload}OPENCURIA_STDERR\nEXIT:0"
        expected = _decoded(payload)
        if isinstance(expected, ValueError):
            with pytest.raises(type(expected)) as actual:
                HarnessExecService._parse_harness_exec_output(frame)
            assert str(actual.value) == str(expected)
        else:
            assert HarnessExecService._parse_harness_exec_output(frame) == (
                expected,
                "",
            )


def test_large_frame_allocation_budget() -> None:
    """Retain decoded output without full-frame copies or per-line token lists.

    Input/fixture allocation is excluded. The budget has headroom for decoded
    bytes and returned strings; the former parser exceeds it by over 50%.
    """
    stdout, stderr = b"o" * (2 * 1024 * 1024), b"e" * (2 * 1024 * 1024)
    frame = _frame(stdout, stderr)
    tracemalloc.start()
    try:
        result = HarnessExecService._parse_harness_exec_output(frame)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result == (stdout.decode(), stderr.decode())
    assert peak < 2 * len(frame)


@pytest.mark.parametrize(
    ("frame", "expected"),
    [
        ("login noise\nOPENCURIA_STDOUT\nb3V0\nOPENCURIA_STDERR\nZXJy", ("out", "err")),
        ("OPENCURIA_STDERR\nZXJy\nEXIT:7\nOPENCURIA_STDOUT\nb3V0", ("out", "err")),
        (
            (
                "OPENCURIA_STDERR\naWdu\nEXIT:7\nOPENCURIA_STDOUT\nb3V0\n"
                "OPENCURIA_STDERR\nZXJy\nEXIT:0"
            ),
            ("out", "ign"),
        ),
        (
            "OPENCURIA_STDOUT\nb3V0\nOPENCURIA_STDERR\nZXJy\nEXIT:bad\nnoise",
            ("out", "err"),
        ),
    ],
)
def test_partial_and_reordered_markers(frame: str, expected: tuple[str, str]) -> None:
    """Keep first-marker boundaries even on partial or unusual wrapper output."""
    assert HarnessExecService._parse_harness_exec_output(frame) == expected


@pytest.fixture
def runtime() -> ManagedProcessRuntime:
    return ManagedProcessRuntime()


@pytest.fixture
def service(tmp_path: Path, runtime: ManagedProcessRuntime) -> HarnessExecService:
    return _service_of_a_new_process(tmp_path, runtime)


def _service_of_a_new_process(
    tmp_path: Path, runtime: ManagedProcessRuntime, instance_id: str = "guest"
) -> HarnessExecService:
    info = WorkspaceInfo(WORKSPACE, instance_id, "running")
    service = HarnessExecService(
        WorkspaceTargets(lambda _: info, lambda _: runtime),
        credential_env_file=str(tmp_path / "credentials"),
    )
    service.requests = RequestStore(tmp_path / "state")
    return service


def _command(command: list[str] | str, workdir: Path, **fields) -> HarnessCommand:
    return HarnessCommand(
        fields.pop("request_id", "r1"), command, str(workdir), **fields
    )


async def _status(request_id: str = "r1") -> str:
    path = guest_control_path(f"command:{request_id}")
    return (await process_state(path)).status


@pytest.mark.parametrize("code", [0, 7])
async def test_real_wrapper_preserves_large_streams_and_exit(
    service: HarnessExecService, tmp_path: Path, code: int
) -> None:
    """Use the actual sh/mktemp/base64 wrapper with independent large streams."""
    stdout = b"build progress\n" * 65_000 + "完成 🌍".encode()
    stderr = b"diagnostic\n" * 90_000 + b"\xff"
    (tmp_path / "out").write_bytes(stdout)
    (tmp_path / "err").write_bytes(stderr)
    script = 'cat out; cat err >&2; exit "$1"'

    result = await service.exec_harness_command(
        WORKSPACE, _command(["sh", "-c", script, "test", str(code)], tmp_path)
    )

    assert result == (
        code,
        stdout.decode("utf-8", errors="replace"),
        stderr.decode("utf-8", errors="replace"),
    )


async def test_the_guest_keeps_a_result_until_it_is_settled(
    service: HarnessExecService, runtime: ManagedProcessRuntime, tmp_path: Path
) -> None:
    await service.exec_harness_command(WORKSPACE, _command("echo hello", tmp_path))
    await service.detach()
    service = _service_of_a_new_process(tmp_path, runtime)
    [record] = await service.adopt_commands()
    assert (record.request_id, record.ending) == ("r1", False)
    resumed = await service.resume_command(WORKSPACE, record)
    assert resumed == (0, "hello\n", "")

    await service.settle_command("r1")
    assert await service.adopt_commands() == []
    # Control directories lie in the guest's memory: this one is not needed again.
    assert await _status() == "absent"
    with pytest.raises(CommandInterruptedError):
        await service.exec_harness_command(WORKSPACE, _command("true", tmp_path))
    await service.settle_command("r1")


async def test_a_result_that_cannot_be_settled_does_not_keep_the_guest_busy(
    service: HarnessExecService, tmp_path: Path
) -> None:
    await service.exec_harness_command(WORKSPACE, _command("echo hello", tmp_path))
    control = Path(guest_control_path("command:r1"))
    full = AsyncMock(side_effect=sqlite3.OperationalError("disk is full"))
    with (
        patch.object(service.requests, "settle_command", full),
        pytest.raises(sqlite3.OperationalError),
    ):
        await service.settle_command("r1")

    # Nobody is attached, so the broker leaves by itself; until then the next
    # process of the runner still gets the result.
    def is_attached() -> object:
        with RawClient(control) as client:
            client.send("status")
            return client.receive_until("status")[-1].header["attached"]

    await eventually(lambda: is_attached() is False)
    [record] = await service.adopt_commands()
    resumed = await service.resume_command(WORKSPACE, record)
    assert resumed == (0, "hello\n", "")
    await service.settle_command("r1")


async def test_concurrent_results_stay_independent(
    service: HarnessExecService, tmp_path: Path
) -> None:
    """Decoding retains no state shared by concurrent commands."""
    script = 'printf "%s" "$1"; printf "%s" "$2" >&2'
    results = await asyncio.gather(
        *(
            service.exec_harness_command(
                WORKSPACE,
                _command(
                    ["sh", "-c", script, "test", str(i), f"err-{i}"],
                    tmp_path,
                    request_id=f"r{i}",
                ),
            )
            for i in range(8)
        )
    )
    assert results == [(0, str(i), f"err-{i}") for i in range(8)]


async def test_a_command_gets_its_environment_and_the_workspace_credentials(
    service: HarnessExecService, tmp_path: Path
) -> None:
    (tmp_path / "credentials").write_text("export TOKEN=from-file\n")
    command = _command('echo "$TOKEN $EXTRA"', tmp_path, env={"EXTRA": "from-request"})
    result = await service.exec_harness_command(WORKSPACE, command)
    assert result.stdout == "from-file from-request\n"
    assert "from-request" not in repr(command)


async def test_what_cannot_run_is_not_recorded(
    service: HarnessExecService, tmp_path: Path
) -> None:
    with pytest.raises(ValueError, match="Invalid workdir"):
        await service.exec_harness_command(
            WORKSPACE, HarnessCommand("r1", "true", GUEST_TMP + "\nfalse")
        )
    with pytest.raises(ValueError, match="must not be empty"):
        await service.exec_harness_command(WORKSPACE, _command([], tmp_path))
    assert await service.adopt_commands() == []
    result = await service.exec_harness_command(WORKSPACE, _command("true", tmp_path))
    assert result.exit_code == 0


async def test_a_command_the_guest_refuses_is_over(
    service: HarnessExecService, tmp_path: Path
) -> None:
    with pytest.raises(RuntimeError, match=r"working directory: No such file"):
        await service.exec_harness_command(
            WORKSPACE, _command("true", tmp_path / "missing")
        )
    assert await service.adopt_commands() == []
    with pytest.raises(CommandInterruptedError):
        await service.exec_harness_command(WORKSPACE, _command("true", tmp_path))


async def test_a_start_without_an_answer_is_looked_up_in_the_guest(
    service: HarnessExecService, runtime: ManagedProcessRuntime, tmp_path: Path
) -> None:
    """The command may run although the connection broke while it started."""
    launch = runtime._launch

    async def lose_answer(instance_id: str, launched: ProcessLaunch) -> None:
        await launch(instance_id, launched)
        raise ConnectionError("cut")

    with patch.object(runtime, "_launch", lose_answer):
        result = await service.exec_harness_command(
            WORKSPACE, _command("echo x >> counter; echo done", tmp_path)
        )
    assert result.stdout == "done\n"
    assert (tmp_path / "counter").read_text() == "x\n"


async def test_a_cancelled_wait_leaves_the_command_alone(
    service: HarnessExecService, tmp_path: Path
) -> None:
    command = _command("echo x > started; exec sleep 60", tmp_path)
    waiting = asyncio.create_task(service.exec_harness_command(WORKSPACE, command))
    await eventually((tmp_path / "started").exists)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert await _status() == "running"

    await service.cancel_command("r1")
    assert await _status() != "running"
    assert await service.adopt_commands() == []
    await service.cancel_command("r1")


async def test_a_command_is_ended_when_its_time_is_over(
    service: HarnessExecService, tmp_path: Path
) -> None:
    command = _command("echo x > started; exec sleep 60", tmp_path, timeout=1.5)
    with pytest.raises(asyncio.TimeoutError):
        await service.exec_harness_command(WORKSPACE, command)
    assert (tmp_path / "started").exists()
    assert await _status() != "running"
    assert await service.adopt_commands() == []


@pytest.mark.parametrize("how", ["finished", "cancelled", "timed out"])
async def test_a_command_leaves_no_temporary_files(
    service: HarnessExecService, tmp_path: Path, how: str
) -> None:
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    command = _command(
        "echo output; echo x > started; "
        + ("exit 3" if how == "finished" else "sleep 60"),
        tmp_path,
        env={"TMPDIR": str(temporary)},
        timeout=1.5 if how == "timed out" else 60,
    )
    running = asyncio.create_task(service.exec_harness_command(WORKSPACE, command))
    if how == "cancelled":
        await eventually((tmp_path / "started").exists)
        assert len(list(temporary.iterdir())) == 2
        running.cancel()
        await service.cancel_command("r1")
    results = await asyncio.gather(running, return_exceptions=True)

    if how == "finished":
        assert results == [(3, "output\n", "")]
    assert await _status() == "ended"
    assert list(temporary.iterdir()) == []


async def test_a_command_without_its_broker_is_over(
    service: HarnessExecService, tmp_path: Path
) -> None:
    """What it did stays unknown, and nothing of it runs on."""
    command = _command("echo $$ > started; sleep 600", tmp_path)
    running = asyncio.create_task(service.exec_harness_command(WORKSPACE, command))
    await eventually(lambda: "r1" in service._running)
    await eventually((tmp_path / "started").exists)
    kill(pid_of(Path(guest_control_path("command:r1"))))

    with pytest.raises(RuntimeError, match="result is lost"):
        await running
    assert not is_running(int((tmp_path / "started").read_text()))
    assert await service.adopt_commands() == []


async def test_a_command_the_guest_lost_track_of_is_ended_when_it_is_taken_up(
    service: HarnessExecService, runtime: ManagedProcessRuntime, tmp_path: Path
) -> None:
    command = _command("echo $$ > started; sleep 600", tmp_path)
    running = asyncio.create_task(service.exec_harness_command(WORKSPACE, command))
    await eventually((tmp_path / "started").exists)
    pid = int((tmp_path / "started").read_text())
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)
    await service.detach()
    kill(pid_of(Path(guest_control_path("command:r1"))))
    assert is_running(pid)

    successor = _service_of_a_new_process(tmp_path, runtime)
    [record] = await successor.adopt_commands()
    with pytest.raises(CommandInterruptedError):
        await successor.resume_command(WORKSPACE, record)

    assert not is_running(pid), "it ran on although its caller was told otherwise"
    assert await successor.adopt_commands() == []


async def test_a_guest_that_does_not_answer_yet_is_asked_again(
    service: HarnessExecService, runtime: ManagedProcessRuntime, tmp_path: Path
) -> None:
    await service.exec_harness_command(WORKSPACE, _command("echo hello", tmp_path))
    await service.detach()
    successor = _service_of_a_new_process(tmp_path, runtime)
    [record] = await successor.adopt_commands()
    attached = await runtime.attach_process("guest", record.control_path)
    answers = AsyncMock(side_effect=[ConnectionError("away"), attached])

    with patch.object(runtime, "attach_process", answers):
        resumed = await successor.resume_command(WORKSPACE, record)
    assert resumed == (0, "hello\n", "")
    await successor.settle_command("r1")


@pytest.mark.parametrize(
    ("why", "error"),
    [
        ("its time is over", asyncio.TimeoutError),
        ("the workspace has another guest", CommandInterruptedError),
        ("the workspace has none", CommandInterruptedError),
    ],
)
async def test_a_command_that_cannot_be_taken_up_is_ended(
    service: HarnessExecService,
    runtime: ManagedProcessRuntime,
    tmp_path: Path,
    why: str,
    error: type[Exception],
) -> None:
    command = _command("echo x > started; exec sleep 600", tmp_path)
    running = asyncio.create_task(service.exec_harness_command(WORKSPACE, command))
    await eventually((tmp_path / "started").exists)
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)
    await service.detach()
    [record] = await service.adopt_commands()
    guest = {"its time is over": "guest", "the workspace has none": ""}
    successor = _service_of_a_new_process(tmp_path, runtime, guest.get(why, "other"))
    away = AsyncMock(side_effect=ConnectionError("away"))

    with patch.object(runtime, "attach_process", away), pytest.raises(error):
        await successor.resume_command(
            WORKSPACE, dataclasses.replace(record, deadline=0)
        )

    assert away.await_count == (error is asyncio.TimeoutError)
    assert await _status() != "running"
    assert await successor.adopt_commands() == []


@pytest.mark.parametrize("booted", [False, True])
async def test_only_the_same_guest_boot_can_tell_that_a_command_never_started(
    service: HarnessExecService,
    runtime: ManagedProcessRuntime,
    tmp_path: Path,
    *,
    booted: bool,
) -> None:
    """After a boot nothing is left of a command that may have run until then."""
    lost = AsyncMock(side_effect=asyncio.CancelledError)
    with patch.object(runtime, "start_command", lost):
        starting = asyncio.create_task(
            service.exec_harness_command(WORKSPACE, _command("true", tmp_path))
        )
        await asyncio.gather(starting, return_exceptions=True)
    [record] = await service.adopt_commands()

    if booted:
        token = AsyncMock(return_value={**record.guest_token, "boot_id": "later"})
        with (
            patch.object(runtime, "probe_managed_token", token),
            pytest.raises(CommandInterruptedError),
        ):
            await service.resume_command(WORKSPACE, record)
        with pytest.raises(CommandInterruptedError):
            await service.exec_harness_command(WORKSPACE, _command("true", tmp_path))
    else:
        assert await service.resume_command(WORKSPACE, record) is None
        result = await service.exec_harness_command(
            WORKSPACE, _command("echo now", tmp_path)
        )
        assert result.stdout == "now\n"


async def test_a_release_that_fails_is_left_to_the_guest(
    service: HarnessExecService, runtime: ManagedProcessRuntime, tmp_path: Path
) -> None:
    await service.exec_harness_command(WORKSPACE, _command("true", tmp_path))
    release = AsyncMock(side_effect=ConnectionError("away"))
    with patch.object(runtime, "process_release", release):
        await service.settle_command("r1")
    assert await service.adopt_commands() == []


async def test_oversized_streams_keep_their_tail_and_report_the_cut(
    service: HarnessExecService, runtime: ManagedProcessRuntime, tmp_path: Path
) -> None:
    """A command printing gigabytes returns the last MiB per stream, marked."""
    extra = 4096
    script = (
        'head -c "$1" /dev/zero | tr "\\0" a; printf END; '
        'head -c "$1" /dev/zero | tr "\\0" b >&2; exit 3'
    )
    sent = AsyncMock(side_effect=runtime.command_result)
    with patch.object(runtime, "command_result", sent):
        code, stdout, stderr = await service.exec_harness_command(
            WORKSPACE,
            _command(
                ["sh", "-c", script, "test", str(HARNESS_STREAM_LIMIT + extra)],
                tmp_path,
            ),
        )

    assert code == 3
    notice = f"[… {extra + 3} earlier bytes of output omitted]\n"
    assert stdout == notice + "a" * (HARNESS_STREAM_LIMIT - 3) + "END"
    assert stderr == f"[… {extra} earlier bytes of output omitted]\n" + (
        "b" * HARNESS_STREAM_LIMIT
    )
    assert sent.await_args is not None
    assert sent.await_args.args[1] == HARNESS_OUTPUT_LIMIT


async def test_hostile_guest_tools_cannot_exceed_the_runner_bound(
    service: HarnessExecService, tmp_path: Path
) -> None:
    """Replaced tail/base64 binaries flood output: the command fails instead."""
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("tail", "base64"):
        tool = tools / name
        tool.write_text("#!/bin/sh\nexec yes AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n")
        tool.chmod(0o755)
    command = _command(["true"], tmp_path, env={"PATH": f"{tools}:/usr/bin:/bin"})

    with pytest.raises(CommandOutputLimitError):
        await asyncio.wait_for(service.exec_harness_command(WORKSPACE, command), 30)
    assert await _status() != "running"
