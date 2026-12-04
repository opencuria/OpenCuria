"""Structured harness command execution with separated output streams.

:class:`HarnessExecService` wraps commands and decodes tagged stdout/stderr
using the shared execution and path helpers.
"""

from __future__ import annotations

import binascii
import re
import shlex
import uuid
from collections.abc import Callable

import structlog

from src.models import WorkspaceInfo
from src.runtime.base import RuntimeBackend, base64_output_limit
from src.runtime.fencing import live_interaction

from .capture_fence import CaptureFence
from .credentials import WORKSPACE_CREDENTIAL_ENV_FILE
from .workspace_helpers import sanitize_exec_workdir as _sanitize_exec_workdir

logger = structlog.get_logger(__name__)

#: Bytes kept per stream: the tail, like the backend shows command output.
#: Both streams JSON-escaped stay below the Socket.IO frame limit.
HARNESS_STREAM_LIMIT = 1024 * 1024
#: Wrapper output the runner accepts: both encoded tails plus markers and
#: login-shell noise. A guest that sends more fails the command.
HARNESS_OUTPUT_LIMIT = 2 * base64_output_limit(HARNESS_STREAM_LIMIT) + 64 * 1024
#: Longest harness command the runner waits for: the backend's bash limit
#: (1200 s) plus transport slack. Expiry closes the command's channel.
HARNESS_EXEC_MAX_TIMEOUT = 1230.0
_SIZES_RE = re.compile(r"\nSIZES:\s*(\d+)\s+(\d+)\s*$")


class HarnessExecService:
    """Owns structured harness command execution.

    Runtime backends and workspace lookup functions are injected by the
    runner composition root. The workdir sanitizer and credential env-file
    path default to their canonical runner values.
    """

    def __init__(
        self,
        runtime: RuntimeBackend | None = None,
        get_cached: Callable[[uuid.UUID], WorkspaceInfo] | None = None,
        get_runtime: Callable[[uuid.UUID], RuntimeBackend] | None = None,
        sanitize_exec_workdir: Callable[[str], str] | None = None,
        credential_env_file: str | None = None,
    ) -> None:
        self.capture_fence: CaptureFence | None = None
        self._runtime = runtime
        self._get_cached = get_cached
        self._get_runtime = get_runtime
        self._sanitize_exec_workdir = (
            sanitize_exec_workdir
            if sanitize_exec_workdir is not None
            else _sanitize_exec_workdir
        )
        self._credential_env_file = (
            WORKSPACE_CREDENTIAL_ENV_FILE
            if credential_env_file is None
            else credential_env_file
        )

    @live_interaction
    async def exec_harness_command(
        self,
        workspace_id: uuid.UUID,
        command: list[str] | str,
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
    ) -> tuple[int, str, str]:
        """Execute a harness command with separated stdout and stderr.

        Runs the command via a shell wrapper that multiplexes the two
        streams into tagged base64 frames, then decodes them back into
        separate buffers. Each stream keeps its last ``HARNESS_STREAM_LIMIT``
        bytes; a cut stream starts with a note on the omitted bytes. Returns
        ``(exit_code, stdout, stderr)``.
        """
        safe_workdir = self._sanitize_exec_workdir(workdir)
        if self._get_cached is None or self._get_runtime is None:
            raise RuntimeError("HarnessExecService has no workspace lookup configured")
        info = self._get_cached(workspace_id)
        runtime = self._get_runtime(workspace_id)
        if not info.instance_id:
            raise RuntimeError("Workspace has no instance assigned")
        if isinstance(command, str):
            argv: list[str] = ["bash", "-lc", command]
        else:
            argv = [str(arg) for arg in command]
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
            f"__oc_out=$(mktemp); __oc_err=$(mktemp); "
            f'sh -c {shlex.quote(inner)} >"$__oc_out" 2>"$__oc_err"; '
            f"__oc_code=$?; "
            f'echo {marker_out}; tail -c {HARNESS_STREAM_LIMIT} "$__oc_out" | base64; '
            f'echo {marker_err}; tail -c {HARNESS_STREAM_LIMIT} "$__oc_err" | base64; '
            f'echo "EXIT:$__oc_code"; '
            f'echo "SIZES:$(wc -c <"$__oc_out") $(wc -c <"$__oc_err")"; '
            f'rm -f "$__oc_out" "$__oc_err"; '
            f"exit $__oc_code"
        )
        exit_code, output = await runtime.exec_command_wait(
            info.instance_id,
            command=["sh", "-lc", wrapper],
            workdir=safe_workdir,
            env=env,
            max_output=HARNESS_OUTPUT_LIMIT,
        )
        stdout, stderr = self._parse_harness_exec_output(output)
        sizes = _SIZES_RE.search(output[-256:])
        if sizes is not None:
            stdout = self._mark_omitted(stdout, int(sizes.group(1)))
            stderr = self._mark_omitted(stderr, int(sizes.group(2)))
        return exit_code, stdout, stderr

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


__all__ = [
    "HARNESS_EXEC_MAX_TIMEOUT",
    "HARNESS_OUTPUT_LIMIT",
    "HARNESS_STREAM_LIMIT",
    "HarnessExecService",
]
