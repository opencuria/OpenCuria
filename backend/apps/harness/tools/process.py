"""Background-process tools for the agent harness.

The synchronous ``bash`` tool stays unchanged; long-running servers and
watchers are managed through these six thin tools instead. Monitoring
is status-only: agents read log content on demand with the ``read``
tool using the ``log_path`` returned by ``process_start``/``process_get``.
"""

from __future__ import annotations

import abc
from collections.abc import Awaitable
from typing import Any, TypeVar

import structlog
from pydantic import BaseModel, Field
from typing_extensions import override

from apps.harness.access.base import HARNESS_WORKSPACE_ROOT, RunnerAccessorError
from apps.harness.access.guest import LINUX_GUEST, GuestPlatform
from apps.harness.access.process_launch import BackgroundProcessLaunch
from apps.harness.browser.local_login_files import TestLoginFinder, WorkdirLogins
from apps.harness.browser.local_logins import format_hint
from apps.runners.enums import ProcessKind
from common.exceptions import ServiceError

from .base import ArgsT, Tool, ToolContext, ToolError, ToolResult, command_target


class ProcessStartArgs(BaseModel):
    """Arguments for the process_start tool."""

    command: str = Field(description="Shell command to run in the background.")
    workdir: str = Field(default=HARNESS_WORKSPACE_ROOT)
    env: dict[str, str] = Field(default_factory=dict[str, str])
    name: str = Field(
        description=(
            "Process name: the identity per workspace. Reusing an existing "
            "name restarts the same application in place (stable id, new "
            "log, run count +1, command/workdir overwritten)."
        )
    )
    for_user: bool = Field(
        default=False,
        description=(
            "Leave this running after you finish so the user can use it "
            "(e.g. an app they will test). Default false: this is your "
            "work process and is stopped when the run ends."
        ),
    )


class ProcessListArgs(BaseModel):
    """Arguments for the process_list tool (no arguments)."""


class ProcessRefArgs(BaseModel):
    """Arguments naming one background process."""

    process_id: str = Field(description="Background process UUID or exact name.")


class ProcessGetArgs(ProcessRefArgs):
    """Arguments for the process_get tool."""


class ProcessStopArgs(ProcessRefArgs):
    """Arguments for the process_stop tool."""


class ProcessRestartArgs(ProcessRefArgs):
    """Arguments for the process_restart tool."""


class ProcessDeleteArgs(ProcessRefArgs):
    """Arguments for the process_delete tool."""


log = structlog.get_logger(__name__)

#: What a failed process call raises (runner errors, timeouts, bad input).
_PROCESS_FAILURES = (RunnerAccessorError, TimeoutError, ValueError)
#: Errors of an invalid test-login file named in the result at most.
_NOTE_ERRORS = 3
#: Failures of the test-login lookup, which then adds no note.
_LOOKUP_FAILURES = (ServiceError, RuntimeError, TimeoutError, OSError, ValueError)

_Record = dict[str, Any]
_T = TypeVar("_T")
_RefT = TypeVar("_RefT", bound=ProcessRefArgs)


def _status_line(record: _Record) -> str:
    """Render one compact status line for a process record."""
    name = str(record.get("name") or "")
    process_id = str(record.get("process_id", ""))
    head = f"{name} {process_id}".strip() if name else process_id
    kind = str(record.get("kind") or "")
    if kind == "persistent":
        head = f"{head} [user]" if head else "[user]"
    parts = [
        head,
        str(record.get("status", "unknown")),
        f"pid={record.get('pid')}",
        f"exit_code={record.get('exit_code')}",
    ]
    run_count = record.get("run_count")
    if run_count is not None:
        parts.append(f"run={run_count}")
    preview_url = record.get("preview_url")
    if preview_url:
        parts.append(f"preview={preview_url}")
    command = str(record.get("command", "") or "")
    if command:
        parts.append(command)
    return " ".join(part for part in parts if part).rstrip()


def _run_count(record: _Record) -> int:
    """Return the record's run count (defaults to 1 when missing)."""
    try:
        return int(record.get("run_count") or 1)
    except (TypeError, ValueError):
        return 1


_FOLLOW_UP = "Status via process_get, stop via process_stop. Logs: read {log_path}."


def _started(
    record: _Record, *, name: str, kind: ProcessKind, for_user: bool
) -> ToolResult:
    """Describe a started (or restarted) process to the model."""
    process_id = str(record.get("process_id", ""))
    pid = record.get("pid")
    log_path = str(record.get("log_path", ""))
    run_count = _run_count(record)
    lifetime_hint = (
        " It will keep running after this run so the user can use it."
        if for_user
        else " It is a work process and will be stopped when this run finishes."
    )
    started = (
        f"Restarted background process '{name}' (run {run_count}, "
        f"id {process_id}, pid {pid})."
        if run_count > 1
        else f"Started background process {process_id} (pid {pid})."
    )
    preview_url = str(record.get("preview_url") or "")
    preview = (
        f" Web preview for the user (after their OpenCuria login): {preview_url}"
        if preview_url
        else ""
    )
    follow_up = _FOLLOW_UP.format(log_path=log_path)
    return ToolResult(
        output=f"{started}{lifetime_hint}{preview} {follow_up}",
        metadata={
            "process_id": process_id,
            "pid": pid,
            "log_path": log_path,
            "status": str(record.get("status", "")),
            "name": str(record.get("name", "") or name),
            "run_count": run_count,
            "kind": str(record.get("kind", "") or kind),
            "preview_url": preview_url or None,
        },
    )


class _ProcessTool(Tool[ArgsT]):
    """A background-process tool; bad arguments and failed calls are tool errors."""

    permission_key = "process"

    def _validated(self, args: BaseModel | dict[str, object]) -> ArgsT:
        try:
            return self.coerce_args(args)
        except ValueError as exc:
            raise ToolError(str(exc), tool=self.name) from exc

    async def _call(self, operation: Awaitable[_T]) -> _T:
        """Await an accessor call, reporting its failure as a tool error."""
        try:
            return await operation
        except _PROCESS_FAILURES as exc:
            raise ToolError(str(exc), tool=self.name) from exc


class ProcessStartTool(_ProcessTool[ProcessStartArgs]):
    """Start a detached background process in the workspace."""

    name = "process_start"
    description = (
        "Start a background process for your work; it is stopped when "
        "this run finishes. Set for_user=true only when the user should "
        "keep using it after you finish; for a web app the result then "
        "names its preview URL when web previews are on. The preview "
        "behaves like a browser in the workspace: start every server the "
        "app needs (e.g. frontend and API) with for_user=true, and its "
        "pages reach them on localhost. The name is the identity per "
        "workspace (same name restarts in place). Returns id, pid, and log "
        "path; status via process_get, logs via read."
    )
    args_schema = ProcessStartArgs

    def __init__(self, finder: WorkdirLogins | None = None) -> None:
        self.finder: WorkdirLogins = finder or TestLoginFinder()

    @override
    def title(self, args: ProcessStartArgs) -> str:
        """Return a short title for a process_start invocation."""
        command = args.command.strip().splitlines()[0] if args.command else ""
        if args.for_user:
            return f"Keep {command[:80]}"
        return f"Start {command[:80]}"

    @override
    async def execute(
        self, args: BaseModel | dict[str, object], ctx: ToolContext
    ) -> ToolResult:
        """Start a background process via the workspace accessor."""
        validated = self._validated(args)
        if not validated.command.strip():
            raise ToolError("command must not be empty", tool=self.name)
        name = (validated.name or "").strip()
        if not name:
            raise ToolError("name must not be empty", tool=self.name)
        workdir, env = command_target(self.name, validated.workdir, validated.env, ctx)
        kind = ProcessKind.PERSISTENT if validated.for_user else ProcessKind.TEMP
        record = await self._call(
            ctx.accessor.process_start(
                BackgroundProcessLaunch(
                    validated.command,
                    name=name,
                    workdir=workdir,
                    env=env,
                    session_id=ctx.session_id or None,
                    kind=kind,
                )
            )
        )
        result = _started(record, name=name, kind=kind, for_user=validated.for_user)
        if validated.for_user and result.metadata["preview_url"]:
            note = await self._test_logins_note(
                ctx, workdir, new_preview=result.metadata["run_count"] == 1
            )
            result = ToolResult(output=result.output + note, metadata=result.metadata)
        return result

    async def _test_logins_note(
        self, ctx: ToolContext, workdir: str, *, new_preview: bool
    ) -> str:
        """Say where the app's test logins go while its repository has no valid file.

        The format once per new preview, the errors of an invalid file on
        every start, nothing once the file is valid. The lookup is best
        effort: a failure adds nothing.
        """
        try:
            found = await self.finder.for_workdir(ctx.accessor, workdir)
        except _LOOKUP_FAILURES as exc:
            log.info("test_logins_lookup_failed", error_type=type(exc).__name__)
            return ""
        if found.valid:
            return ""
        if found.present:
            shown = list(found.errors[:_NOTE_ERRORS])
            if len(found.errors) > _NOTE_ERRORS:
                shown.append(f"{len(found.errors) - _NOTE_ERRORS} more")
            return f" {found.path} is invalid: {'; '.join(shown)}."
        return f" {format_hint(found.path)}" if new_preview else ""


class ProcessListTool(_ProcessTool[ProcessListArgs]):
    """List background processes of the workspace."""

    name = "process_list"
    description = (
        "List background processes of the workspace with status, pid, "
        "exit code, and command. for_user processes are marked [user]."
    )
    args_schema = ProcessListArgs

    @override
    def title(self, args: ProcessListArgs) -> str:
        """Return a short title for a process_list invocation."""
        return "List processes"

    @override
    async def execute(
        self, args: BaseModel | dict[str, object], ctx: ToolContext
    ) -> ToolResult:
        """List background processes via the workspace accessor."""
        self.coerce_args(args)
        records = await self._call(
            ctx.accessor.process_list(session_id=ctx.session_id or None)
        )
        if not records:
            return ToolResult(
                output="No background processes running.",
                metadata={"count": 0, "processes": []},
            )
        return ToolResult(
            output="\n".join(_status_line(record) for record in records),
            metadata={"count": len(records), "processes": records},
        )


class _ProcessIdTool(_ProcessTool[_RefT]):
    """A tool acting on one background process named by ``process_id``."""

    @abc.abstractmethod
    def _operate(self, ctx: ToolContext, key: str) -> Awaitable[_Record]:
        """Start the accessor call for the process *key*."""

    @abc.abstractmethod
    def _result(self, record: _Record, key: str) -> ToolResult:
        """Describe the call's outcome to the model."""

    @override
    async def execute(
        self, args: BaseModel | dict[str, object], ctx: ToolContext
    ) -> ToolResult:
        """Run the tool's accessor call for the named process."""
        key = self._validated(args).process_id.strip()
        if not key:
            raise ToolError("process_id must not be empty", tool=self.name)
        return self._result(await self._call(self._operate(ctx, key)), key)


class ProcessGetTool(_ProcessIdTool[ProcessGetArgs]):
    """Return the status of one background process."""

    name = "process_get"
    description = (
        "Get the status of one background process (status, pid, exit "
        "code, log path). Takes the process UUID or its exact name."
    )
    args_schema = ProcessGetArgs

    @override
    def title(self, args: ProcessGetArgs) -> str:
        """Return a short title for a process_get invocation."""
        return f"Process {args.process_id}"

    @override
    def _operate(self, ctx: ToolContext, key: str) -> Awaitable[_Record]:
        return ctx.accessor.process_get(key, session_id=ctx.session_id or None)

    @override
    def _result(self, record: _Record, key: str) -> ToolResult:
        return ToolResult(output=_status_line(record), metadata=dict(record))


class ProcessStopTool(_ProcessIdTool[ProcessStopArgs]):
    """Stop a background process the way the workspace guest OS ends it."""

    name = "process_stop"
    args_schema = ProcessStopArgs

    def __init__(self, guest: GuestPlatform = LINUX_GUEST) -> None:
        self.description = (
            f"Stop a background process ({guest.process_stop}). "
            "Takes the process UUID or its exact name. "
            "Already-finished processes are returned unchanged."
        )

    @override
    def title(self, args: ProcessStopArgs) -> str:
        """Return a short title for a process_stop invocation."""
        return f"Stop {args.process_id}"

    @override
    def _operate(self, ctx: ToolContext, key: str) -> Awaitable[_Record]:
        return ctx.accessor.process_stop(key, session_id=ctx.session_id or None)

    @override
    def _result(self, record: _Record, key: str) -> ToolResult:
        process_id = str(record.get("process_id", key))
        status = str(record.get("status", ""))
        if status in ("exited", "killed", "failed"):
            output = (
                f"Process {process_id} already exited "
                f"(status {status}, exit_code {record.get('exit_code')})."
            )
        else:
            output = f"Stopped background process {process_id} (status {status})."
        return ToolResult(output=output, metadata=dict(record))


class ProcessRestartTool(_ProcessIdTool[ProcessRestartArgs]):
    """Restart a background process on the same row (stable id, new log)."""

    name = "process_restart"
    description = (
        "Restart a background process on the same row (stable id, new "
        "log). Takes the process UUID or its exact name and reuses the "
        "stored command/workdir. Returns the new pid, run count, and "
        "log path; check status with process_get."
    )
    args_schema = ProcessRestartArgs

    @override
    def title(self, args: ProcessRestartArgs) -> str:
        """Return a short title for a process_restart invocation."""
        return f"Restart {args.process_id}"

    @override
    def _operate(self, ctx: ToolContext, key: str) -> Awaitable[_Record]:
        return ctx.accessor.process_restart(key, session_id=ctx.session_id or None)

    @override
    def _result(self, record: _Record, key: str) -> ToolResult:
        log_path = str(record.get("log_path", ""))
        output = (
            f"Restarted background process '{record.get('name', '') or key}' "
            f"(run {_run_count(record)}, id {record.get('process_id', key)}, "
            f"pid {record.get('pid')}). {_FOLLOW_UP.format(log_path=log_path)}"
        )
        return ToolResult(output=output, metadata=dict(record))


class ProcessDeleteTool(_ProcessIdTool[ProcessDeleteArgs]):
    """Delete a background process from the workspace list."""

    name = "process_delete"
    description = (
        "Delete a background process from the list (stops it first if "
        "running). Takes the process UUID or its exact name."
    )
    args_schema = ProcessDeleteArgs

    @override
    def title(self, args: ProcessDeleteArgs) -> str:
        """Return a short title for a process_delete invocation."""
        return f"Delete {args.process_id}"

    @override
    def _operate(self, ctx: ToolContext, key: str) -> Awaitable[_Record]:
        return ctx.accessor.process_delete(key)

    @override
    def _result(self, record: _Record, key: str) -> ToolResult:
        process_id = str(record.get("process_id", key))
        return ToolResult(
            output=f"Deleted background process {process_id}.",
            metadata=dict(record),
        )
