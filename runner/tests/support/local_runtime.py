"""Runtimes that execute the guest command contract with local subprocesses."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pytest
from typing_extensions import override

from src.runtime.base import CommandOutputLimitError
from tests.support.runtime import FakeRuntime

GUEST_WORKSPACE = "/workspace"


@dataclass(frozen=True)
class LocalRun:
    """Exit status and output of a guest command run locally."""

    returncode: int
    stdout: str
    stderr: str


async def run_guest_command(
    argv: list[str],
    *,
    cwd: Path | str | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 30,
) -> LocalRun:
    """Run a guest command (an argv list, no shell) locally and collect it."""
    process = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert process.returncode is not None
    return LocalRun(
        process.returncode,
        stdout.decode("utf-8", "replace"),
        stderr.decode("utf-8", "replace"),
    )


@dataclass(frozen=True)
class ProcessPipes:
    """The pipes of a subprocess started with ``PIPE`` for every stream."""

    stdin: asyncio.StreamWriter
    stdout: asyncio.StreamReader
    stderr: asyncio.StreamReader


def pipes(process: asyncio.subprocess.Process) -> ProcessPipes:
    """Return the three pipes of *process* (each must have been a ``PIPE``)."""
    stdin, stdout, stderr = process.stdin, process.stdout, process.stderr
    assert stdin is not None
    assert stdout is not None
    assert stderr is not None
    return ProcessPipes(stdin, stdout, stderr)


def stdout_of(process: asyncio.subprocess.Process) -> asyncio.StreamReader:
    """Return the stdout pipe of *process* (started with ``stdout=PIPE``)."""
    assert process.stdout is not None
    return process.stdout


def run_guest_command_sync(
    argv: list[str],
    *,
    cwd: Path | str | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 30,
) -> LocalRun:
    """Run :func:`run_guest_command` from a synchronous test."""
    return asyncio.run(run_guest_command(argv, cwd=cwd, env=env, timeout=timeout))


def workspace_tempdir(prefix: str) -> tempfile.TemporaryDirectory[str]:
    """Create a disposable directory inside the real guest containment root.

    File-service tests run the real guest commands locally, so fixtures must
    live under the same ``/workspace`` boundary the service enforces. CI
    provisions that directory; elsewhere the tests are skipped without it.
    """
    if not os.access(GUEST_WORKSPACE, os.W_OK | os.X_OK):
        reason = f"requires a writable {GUEST_WORKSPACE} (guest containment root)"
        if os.environ.get("CI"):
            pytest.fail(reason)
        pytest.skip(reason)
    return tempfile.TemporaryDirectory(prefix=prefix, dir=GUEST_WORKSPACE)


class LocalFileRuntime(FakeRuntime):
    """Execute the real guest argv locally, without VM/SSH transport."""

    def __init__(self, env: dict[str, str] | None = None) -> None:
        self.env = env or {}
        self.calls: list[list[str]] = []
        self.output_bytes: list[int] = []
        self.processes: list[asyncio.subprocess.Process] = []

    @override
    async def exec_command_wait(
        self,
        instance_id: str,
        command: list[str],
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        *,
        max_output: int,
    ) -> tuple[int, str]:
        """Match the runtime's bounded combined stdout/stderr contract."""
        self.calls.append(list(command))
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=workdir,
            env={**os.environ, **self.env, **(env or {})},
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # Like a closed SSH channel, a failed read ends the whole command.
            start_new_session=True,
        )
        self.processes.append(process)
        remaining = max_output

        async def drain(stream: asyncio.StreamReader) -> bytes:
            nonlocal remaining
            data = bytearray()
            while chunk := await stream.read(65536):
                remaining -= len(chunk)
                if remaining < 0:
                    raise CommandOutputLimitError(max_output)
                data += chunk
            return bytes(data)

        stdout_pipe, stderr_pipe = process.stdout, process.stderr
        assert stdout_pipe is not None
        assert stderr_pipe is not None
        readers = [
            asyncio.ensure_future(drain(stdout_pipe)),
            asyncio.ensure_future(drain(stderr_pipe)),
        ]
        try:
            stdout, stderr = await asyncio.gather(*readers)
        except BaseException:
            for reader in readers:
                reader.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            # Discard what the killed group left in the pipes, then reap it.
            await asyncio.gather(stdout_pipe.read(), stderr_pipe.read())
            await process.wait()
            raise
        await process.wait()
        self.output_bytes.append(len(stdout) + len(stderr))
        assert process.returncode is not None
        return process.returncode, (stdout + stderr).decode()


class LocalShellRuntime(FakeRuntime):
    """Execute the runtime command contract using real local subprocesses."""

    def __init__(self, workdir: str) -> None:
        self.workdir = workdir
        self.delay_s = 0.0
        self.calls = 0

    @override
    async def exec_command_wait(
        self,
        instance_id: str,
        command: list[str],
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        *,
        max_output: int,
    ) -> tuple[int, str]:
        """Run real shell work, optionally adding a simulated per-call delay."""
        self.calls += 1
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=self.workdir,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            output, _ = await process.communicate()
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        assert process.returncode is not None
        return process.returncode, output.decode("utf-8", errors="replace")
