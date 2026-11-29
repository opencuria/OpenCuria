"""Local subprocess runtime for directory-download tests and measurements."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import tempfile

import pytest

from src.runtime.base import CommandOutputLimitError

GUEST_WORKSPACE = "/workspace"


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


class LocalFileRuntime:
    """Execute the real guest argv locally, without VM/SSH transport."""

    def __init__(self, env: dict[str, str] | None = None) -> None:
        self.env = env or {}
        self.calls: list[list[str]] = []
        self.output_bytes: list[int] = []
        self.processes: list[asyncio.subprocess.Process] = []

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

        readers = [
            asyncio.ensure_future(drain(process.stdout)),
            asyncio.ensure_future(drain(process.stderr)),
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
            await asyncio.gather(process.stdout.read(), process.stderr.read())
            await process.wait()
            raise
        await process.wait()
        self.output_bytes.append(len(stdout) + len(stderr))
        assert process.returncode is not None
        return process.returncode, (stdout + stderr).decode()
