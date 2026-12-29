"""Harness commands: separated output, and a result that a restart cannot lose.

Commands run under brokers in their guests. The runner records which ones it
started (never what they are), so its next process picks up their results and a
request that is sent again never runs a command twice.
"""

from __future__ import annotations

import asyncio
import binascii
import re
import shlex
import uuid
from dataclasses import dataclass, field
from functools import partial
from typing import NamedTuple

import structlog

from src.runtime.base import (
    GuestCommand,
    ProcessHandle,
    RuntimeBackend,
    base64_output_limit,
)
from src.runtime.fencing import live_interaction
from src.runtime.guest_paths import guest_control_path
from src.runtime.managed_process import ProcessGoneError

from .capture_fence import CaptureFence
from .credentials import WORKSPACE_CREDENTIAL_ENV_FILE
from .process_adoption import attach_if_started
from .process_endings import ProcessEndings, end_process, note_ending
from .request_store import CommandRecord, RequestStore, configured
from .steady_clock import CLOCK
from .workspace_helpers import sanitize_exec_workdir
from .workspace_targets import WorkspaceTargets

logger = structlog.get_logger(__name__)

#: Bytes kept per stream: the tail, like the backend shows command output.
#: Both streams JSON-escaped stay below the Socket.IO frame limit.
HARNESS_STREAM_LIMIT = 1024 * 1024
#: Wrapper output the runner accepts: both encoded tails plus markers and
#: login-shell noise. A guest that sends more fails the command.
HARNESS_OUTPUT_LIMIT = 2 * base64_output_limit(HARNESS_STREAM_LIMIT) + 64 * 1024
#: Longest harness command the runner waits for: the backend's bash limit
#: (1200 s) plus transport slack. Expiry ends the command.
HARNESS_EXEC_MAX_TIMEOUT = 1230.0
_SIZES_RE = re.compile(r"\nSIZES:\s*(\d+)\s+(\d+)\s*$")
#: Seconds until an unreachable guest is asked again; they double up to the last.
_FIRST_RETRY = 0.5
_LONGEST_RETRY = 10.0
#: Seconds a command that ended while the runner was away gets to tell so.
_LATE_RESULT = 10.0
#: Seconds the answer to a failed command waits for the proof of its end.
_END_TIMEOUT = 10.0


class CommandInterruptedError(RuntimeError):
    """The runner was restarted and cannot tell what became of the command."""

    def __init__(self) -> None:
        super().__init__(
            "The runner was restarted and cannot tell what became of the command"
        )


@dataclass(frozen=True)
class HarnessCommand:
    """A command (argv or shell line) and the request that asked for it."""

    request_id: str
    command: list[str] | str
    workdir: str = "/workspace"
    #: May carry credentials: never part of a repr.
    env: dict[str, str] | None = field(default=None, repr=False)
    timeout: float = HARNESS_EXEC_MAX_TIMEOUT


class CommandResult(NamedTuple):
    """Exit code and separated output of a command."""

    exit_code: int
    stdout: str
    stderr: str


class _Running(NamedTuple):
    """A command this process is attached to."""

    runtime: RuntimeBackend
    handle: ProcessHandle


class HarnessExecService:
    """Owns structured harness command execution.

    The runner composition root injects the workspace lookups and the request
    store; the credential env-file path defaults to the canonical guest path.
    """

    def __init__(
        self,
        targets: WorkspaceTargets,
        credential_env_file: str = WORKSPACE_CREDENTIAL_ENV_FILE,
    ) -> None:
        self.capture_fence: CaptureFence | None = None
        self.requests: RequestStore | None = None
        self._targets = targets
        self._credential_env_file = credential_env_file
        #: Commands that run or whose result the backend did not confirm yet.
        self._running: dict[str, _Running] = {}
        self._endings = ProcessEndings()

    @live_interaction
    async def exec_harness_command(
        self, workspace_id: uuid.UUID, command: HarnessCommand
    ) -> CommandResult:
        """Run a command once and return its result.

        Each stream keeps its last ``HARNESS_STREAM_LIMIT`` bytes; a cut stream
        starts with a note on the omitted bytes. The guest keeps the result
        until :meth:`settle_command`. Cancelling the caller leaves the command
        alone, :meth:`cancel_command` ends it.

        Raises:
            asyncio.TimeoutError: It took longer than its timeout and was ended.
            CommandInterruptedError: An earlier process of the runner took this
                request and lost its result.
        """
        wrapped = self._wrap(command)
        info, runtime = self._targets.running(workspace_id)
        deadline = CLOCK.now() + command.timeout
        record = CommandRecord(
            request_id=command.request_id,
            workspace_id=workspace_id,
            instance_id=info.instance_id,
            guest_token=await runtime.probe_managed_token(info.instance_id),
            control_path=guest_control_path(f"command:{command.request_id}"),
            deadline=deadline,
        )
        if not await configured(self.requests).accept(record.request_id, record):
            raise CommandInterruptedError
        try:
            handle = await self._start(runtime, record, wrapped)
            return await self._result(record, _Running(runtime, handle))
        except Exception:
            await self._end(record)
            raise

    async def adopt_commands(self) -> list[CommandRecord]:
        """Return the commands the last process left running.

        Those it wanted to end are ended in the background.
        """
        running: list[CommandRecord] = []
        for record in await configured(self.requests).commands():
            if record.ending:
                self._end_later(record)
            else:
                running.append(record)
        return running

    @live_interaction
    async def resume_command(
        self, workspace_id: uuid.UUID, record: CommandRecord
    ) -> CommandResult | None:
        """Return the result of a command an earlier process started.

        None: it never started and may be sent again. Raises like
        :meth:`exec_harness_command`.
        """
        try:
            running = await self._reattach(workspace_id, record)
            if running is None:
                await configured(self.requests).forget(record.request_id)
                return None
            return await self._result(record, running, at_least=_LATE_RESULT)
        except Exception:
            await self._end(record)
            raise

    async def cancel_command(self, request_id: str) -> None:
        """End a command, if there is one, and drop its result."""
        record = await configured(self.requests).end_command(request_id)
        if record is not None:
            await self._end(record)

    async def settle_command(self, request_id: str) -> None:
        """Let the guest forget a command whose result arrived."""
        running = self._running.pop(request_id, None)
        settled = False
        try:
            await configured(self.requests).settle_command(request_id)
            settled = True
        finally:
            if running is not None:
                await self._let_go(running, forget=settled)

    @staticmethod
    async def _let_go(running: _Running, *, forget: bool) -> None:
        """Leave a command that is over; the guest forgets one that is settled.

        It does that with any 15 minutes after nobody is attached to it any more.
        """
        runtime = running.runtime
        leave = runtime.process_release if forget else runtime.process_detach
        try:
            await leave(running.handle)
        except Exception:
            logger.info("harness_command_release_failed", exc_info=True)

    async def detach(self) -> None:
        """Leave all commands to the runner's next process."""
        await self._endings.stop()
        running, self._running = self._running, {}
        await asyncio.gather(
            *(each.runtime.process_detach(each.handle) for each in running.values()),
            return_exceptions=True,
        )

    # --- Start and result ---------------------------------------------------------

    async def _start(
        self,
        runtime: RuntimeBackend,
        record: CommandRecord,
        command: GuestCommand,
    ) -> ProcessHandle:
        try:
            return await runtime.start_command(
                record.instance_id, command, record.control_path, record.guest_token
            )
        except Exception:
            # It may run although its start could not be confirmed.
            handle = await self._find_started(runtime, record)
            if handle is None:
                raise
            return handle

    @staticmethod
    async def _find_started(
        runtime: RuntimeBackend, record: CommandRecord
    ) -> ProcessHandle | None:
        try:
            return await runtime.attach_process(record.instance_id, record.control_path)
        except Exception:
            logger.debug("harness_command_not_started", exc_info=True)
            return None

    async def _result(
        self, record: CommandRecord, running: _Running, *, at_least: float = 0.0
    ) -> CommandResult:
        """Wait for the result until the command's deadline."""
        self._running[record.request_id] = running
        exit_code, output = await asyncio.wait_for(
            running.runtime.command_result(running.handle, HARNESS_OUTPUT_LIMIT),
            max(record.deadline - CLOCK.now(), at_least),
        )
        stdout, stderr = self._parse_harness_exec_output(output)
        sizes = _SIZES_RE.search(output[-256:])
        if sizes is not None:
            stdout = self._mark_omitted(stdout, int(sizes.group(1)))
            stderr = self._mark_omitted(stderr, int(sizes.group(2)))
        return CommandResult(exit_code, stdout, stderr)

    async def _reattach(
        self, workspace_id: uuid.UUID, record: CommandRecord
    ) -> _Running | None:
        """Attach as soon as the guest answers; None if it never started."""
        try:
            info, runtime = self._targets.running(workspace_id)
        except (ValueError, RuntimeError) as exc:
            raise CommandInterruptedError from exc
        if info.instance_id != record.instance_id:
            raise CommandInterruptedError
        pause = _FIRST_RETRY
        while True:
            try:
                return await self._attach_if_started(runtime, record)
            except CommandInterruptedError:
                raise
            except Exception:
                logger.info(
                    "harness_command_adoption_pending",
                    request_id=record.request_id,
                    exc_info=True,
                )
            if CLOCK.now() > record.deadline:
                raise asyncio.TimeoutError
            await asyncio.sleep(pause)
            pause = min(2 * pause, _LONGEST_RETRY)

    @staticmethod
    async def _attach_if_started(
        runtime: RuntimeBackend, record: CommandRecord
    ) -> _Running | None:
        """Attach to a command; None if its guest never got it."""
        try:
            handle = await attach_if_started(
                runtime, record.instance_id, record.control_path, record.guest_token
            )
        except ProcessGoneError as gone:
            raise CommandInterruptedError from gone
        if handle is None:
            return None
        logger.info("harness_command_adopted", request_id=record.request_id)
        return _Running(runtime, handle)

    # --- End ----------------------------------------------------------------------

    async def _end(self, record: CommandRecord) -> None:
        """End a command; the proof may arrive after this returned."""
        await asyncio.wait({self._end_later(record)}, timeout=_END_TIMEOUT)

    def _end_later(self, record: CommandRecord) -> asyncio.Task[None]:
        return self._endings.start(partial(self._end_until_proven, record))

    async def _end_until_proven(self, record: CommandRecord) -> None:
        requests = configured(self.requests)
        await note_ending(requests.end_command(record.request_id))
        await end_process(
            self._targets,
            record.workspace_id,
            record.instance_id,
            record.control_path,
        )
        await self.settle_command(record.request_id)

    # --- Output -------------------------------------------------------------------

    def _wrap(self, command: HarnessCommand) -> GuestCommand:
        """Return the shell wrapper that keeps the command's two streams apart."""
        if isinstance(command.command, str):
            argv: list[str] = ["bash", "-lc", command.command]
        else:
            argv = [str(arg) for arg in command.command]
            if not argv:
                raise ValueError("command must not be empty")
        marker_out = "OPENCURIA_STDOUT"
        marker_err = "OPENCURIA_STDERR"
        inner = " ".join(shlex.quote(arg) for arg in argv)
        source = (
            f"if [ -f {shlex.quote(self._credential_env_file)} ]; then "
            f". {shlex.quote(self._credential_env_file)}; fi; "
        )
        wrapper = (
            f"{source}"
            # Also a command that is ended leaves nothing behind.
            f'__oc_out=; __oc_err=; trap \'rm -f "$__oc_out" "$__oc_err"\' EXIT; '
            f"trap 'exit 143' TERM; "
            f"__oc_out=$(mktemp); __oc_err=$(mktemp); "
            f'sh -c {shlex.quote(inner)} >"$__oc_out" 2>"$__oc_err"; '
            f"__oc_code=$?; "
            f'echo {marker_out}; tail -c {HARNESS_STREAM_LIMIT} "$__oc_out" | base64; '
            f'echo {marker_err}; tail -c {HARNESS_STREAM_LIMIT} "$__oc_err" | base64; '
            f'echo "EXIT:$__oc_code"; '
            f'echo "SIZES:$(wc -c <"$__oc_out") $(wc -c <"$__oc_err")"; '
            f"exit $__oc_code"
        )
        return GuestCommand(
            argv=["sh", "-lc", wrapper],
            max_output=HARNESS_OUTPUT_LIMIT,
            workdir=sanitize_exec_workdir(command.workdir),
            env=command.env,
        )

    @staticmethod
    def _mark_omitted(text: str, size: int) -> str:
        """Prefix a stream cut to its tail with the number of omitted bytes."""
        omitted = size - HARNESS_STREAM_LIMIT
        if omitted <= 0:
            return text
        return f"[… {omitted} earlier bytes of output omitted]\n{text}"

    @staticmethod
    def _parse_harness_exec_output(output: str) -> tuple[str, str]:
        """Split tagged exec wrapper output into (stdout, stderr)."""
        marker_out = "OPENCURIA_STDOUT"
        marker_err = "OPENCURIA_STDERR"
        out_marker = output.find(marker_out)
        err_marker = output.find(marker_err)
        if out_marker < 0 or err_marker < 0:
            return output, ""
        stdout_start = out_marker + len(marker_out)
        stderr_start = err_marker + len(marker_err)
        stdout_end = output.find(marker_err, stdout_start)
        stderr_end = output.find("EXIT:", stderr_start)

        def _decode(start: int, end: int) -> str:
            payload = output[start : end if end >= 0 else len(output)]
            # Native decoding skips ASCII whitespace without a per-line list
            # or an ASCII bytes copy. Retain split()'s Unicode whitespace
            # handling for non-ASCII frames, including its validation errors.
            if not payload.isascii():
                payload = "".join(payload.split())
            return binascii.a2b_base64(payload).decode("utf-8", errors="replace")

        return _decode(stdout_start, stdout_end), _decode(stderr_start, stderr_end)
