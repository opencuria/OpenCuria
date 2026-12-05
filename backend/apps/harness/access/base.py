"""WorkspaceAccessor ABC and process stream contracts for harness workspace access.

All harness tools reach workspace files and processes exclusively through
this interface. Relative file paths resolve from ``/workspace``; exec working
directories may be any absolute path in the workspace VM/container.
Stdout and stderr of executed commands stay strictly separated.
"""

from __future__ import annotations

import abc
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from . import file_types
from .guest import HARNESS_WORKSPACE_ROOT, LINUX_GUEST, GuestPlatform
from .safe_files import read_file_no_follow

ProcessProfile = Literal["agent", "helper"]

#: Sends a catalogue event (or a call without waiting) to the workspace's runner.
EmitFn = Callable[..., Awaitable[None]]
#: Calls a catalogue event of the workspace's runner and returns its ack.
CallFn = Callable[..., Awaitable[dict[str, Any]]]

#: Env vars never forwarded to the workspace (injected shell/runtime
#: hijack surface). Matched case-insensitively by prefix; exact names
#: in :data:`BLOCKED_ENV_EXACT` are always denied.
BLOCKED_ENV_PREFIXES = (
    "LD_",
    "PYTHON",
    "PATH",
    "HOME",
    "SHELL",
    "IFS",
    "ENV",
    "BASH_ENV",
    # Git runs programs named by many GIT_* variables (GIT_SSH_COMMAND,
    # GIT_EXTERNAL_DIFF, GIT_ASKPASS, GIT_EXEC_PATH, GIT_CONFIG_*, GIT_DIR
    # with a crafted config, ...); only GIT_SAFE_ENV below passes.
    "GIT_",
)

#: Exact env names denied even if a prefix rule is relaxed later.
BLOCKED_ENV_EXACT = {
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "PATH",
    "PYTHONPATH",
    "PYTHONHOME",
    "HOME",
    "SHELL",
    "GIT_SSH_COMMAND",
    "GIT_EXTERNAL_DIFF",
    "GIT_ASKPASS",
    "GIT_EXEC_PATH",
}

#: Git identity and prompt variables that never name a program or a path.
GIT_SAFE_ENV = frozenset(
    {
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_AUTHOR_DATE",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "GIT_COMMITTER_DATE",
        "GIT_TERMINAL_PROMPT",
    }
)

#: Portable shell identifier; anything else could inject into ``export``.
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def validate_harness_env(env: dict[str, str] | None) -> dict[str, str]:
    """Return a copy of *env* with dangerous keys rejected.

    Args:
        env: Caller-provided extra environment (``None`` means empty).

    Raises:
        ValueError: If a key is not a shell identifier, matches
            :data:`BLOCKED_ENV_EXACT` or a prefix in
            :data:`BLOCKED_ENV_PREFIXES` (case-insensitive, except
            :data:`GIT_SAFE_ENV`), or a value is not a string or holds NUL.
    """
    if not env:
        return {}
    for key, value in env.items():
        if not isinstance(key, str) or not _ENV_NAME.fullmatch(key):
            raise ValueError(
                f"env var name {key!r} is invalid: use letters, digits and "
                "underscores, not starting with a digit"
            )
        if not isinstance(value, str) or "\x00" in value:
            raise ValueError(f"env var '{key}' needs a string value without NUL")
        upper = key.upper()
        blocked = upper in BLOCKED_ENV_EXACT or (
            upper not in GIT_SAFE_ENV
            and any(upper.startswith(prefix) for prefix in BLOCKED_ENV_PREFIXES)
        )
        if blocked:
            raise ValueError(
                f"env var '{key}' is blocked: it would override "
                "shell/runtime search paths, home/shell resolution or the "
                "programs git runs"
            )
    return dict(env)


def sanitize_harness_path(path: str, guest: GuestPlatform = LINUX_GUEST) -> str:
    """Normalize a harness file path in the workspace VM.

    Args:
        path: Absolute or workspace-relative path requested by a tool.
        guest: Guest whose native path spellings map to ``/workspace``.

    Returns:
        The normalized absolute path (relative paths start at ``/workspace``).

    Raises:
        ValueError: If the path is empty, contains control characters, or is
            a guest-native path outside the workspace.
    """
    if not path or not path.strip() or "\x00" in path or "\n" in path:
        raise ValueError(f"Invalid path: {path}")
    mapped = guest.to_workspace_path(path)
    if mapped is None:
        raise ValueError(f"Path is outside {HARNESS_WORKSPACE_ROOT}: {path}")
    candidate = mapped if os.path.isabs(mapped) else f"/workspace/{mapped}"
    return os.path.normpath(candidate)


#: Characters a working directory may not contain: control characters and
#: everything a shell treats specially inside or around quotes.
_UNSAFE_WORKDIR = re.compile(r"[\x00-\x1f\x7f'\"`$\\]")


def sanitize_exec_workdir(path: str, guest: GuestPlatform = LINUX_GUEST) -> str:
    """Normalize an exec working directory (not sandboxed to /workspace).

    Relative paths resolve against ``/workspace`` and may escape it
    after ``normpath``. Absolute paths anywhere in the workspace
    filesystem are allowed. Empty input defaults to ``/workspace``.
    Guest-native spellings of workspace paths map to ``/workspace``.

    Raises:
        ValueError: If the path is not absolute after normalization,
            contains control characters, quotes, backticks, ``$`` or
            backslashes (after mapping guest-native spellings), or is a
            guest-native path outside the workspace.
    """
    raw_input = path or ""
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in raw_input):
        raise ValueError(f"Invalid workdir: {path!r}")
    raw = guest.to_workspace_path(raw_input.strip() or HARNESS_WORKSPACE_ROOT)
    if raw is None:
        raise ValueError(f"Invalid workdir: {path!r}")
    candidate = raw if os.path.isabs(raw) else f"{HARNESS_WORKSPACE_ROOT}/{raw}"
    normalized = os.path.normpath(candidate)
    if not os.path.isabs(normalized) or _UNSAFE_WORKDIR.search(normalized):
        raise ValueError(f"Invalid workdir: {path!r}")
    return normalized


@dataclass(frozen=True)
class ExecResult:
    """Buffered result of a command execution."""

    exit_code: int
    stdout: str = ""
    stderr: str = ""


class StreamClosedError(RuntimeError):
    """Raised when a workspace byte stream is closed or fails."""


class RunnerAccessorError(RuntimeError):
    """Raised when the runner reports a harness operation failure."""


class WorkspaceByteStream(abc.ABC):
    """Abstract bidirectional byte stream into the workspace.

    One instance backs exactly one runner ``workspace:stream_*``
    connection (stdio process or workspace-local TCP relay).  Bytes
    written with :meth:`send` travel as ``workspace:stream_input``;
    runner ``workspace:stream_output`` chunks surface via
    :meth:`receive`.  Stderr is surfaced through the optional
    ``on_stderr`` callback (logging only — never mixed into stdout).
    """

    #: Max raw bytes per stream chunk in either direction. Every chunk is one
    #: ACKed runner round trip, so file transfers need large ones; the runner
    #: still forwards small reads at once.
    MAX_CHUNK_SIZE = 1024 * 1024

    def __init__(self, workspace_id: str, connection_id: str) -> None:
        self.workspace_id = workspace_id
        self.connection_id = connection_id

    @abc.abstractmethod
    async def receive(self) -> bytes:
        """Return the next stdout chunk; ``b""`` marks clean EOF."""

    @abc.abstractmethod
    async def send(self, data: bytes) -> None:
        """Write at most ``MAX_CHUNK_SIZE`` raw bytes to the stream stdin."""

    @abc.abstractmethod
    async def send_eof(self) -> None:
        """Half-close the stream stdin (graceful EOF)."""

    @abc.abstractmethod
    async def aclose(self) -> None:
        """Close the stream (idempotent; remote close follows)."""

    @abc.abstractmethod
    async def wait_closed(self) -> int | None:
        """Wait for the remote close; return exit code when known."""


class WorkspaceAccessor(abc.ABC):
    """Abstract workspace access for the agent harness."""

    #: Guest OS of the workspace; implementations without one serve Linux.
    guest: GuestPlatform = LINUX_GUEST

    def __init__(self, workspace_id: str) -> None:
        self.workspace_id = workspace_id

    @abc.abstractmethod
    async def exec_wait(
        self,
        command: list[str] | str,
        workdir: str = HARNESS_WORKSPACE_ROOT,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> ExecResult:
        """Execute a command and return the buffered result."""

    @abc.abstractmethod
    async def read_file(
        self,
        path: str,
        max_size: int | None = None,
    ) -> file_types.FileContent:
        """Read a file from the sandboxed workspace."""

    async def read_file_no_follow(
        self,
        path: str,
        max_size: int | None = None,
    ) -> file_types.FileContent:
        """Read a regular workspace file without following any symlink.

        This media-specific primitive uses the existing binary-safe process
        stream and is intentionally separate from the general ``read_file``
        contract. Paths must be lexically normalized and remain below
        ``/workspace``; every path component is opened with no-follow flags.
        """
        return await read_file_no_follow(
            self, path, max_size, root=HARNESS_WORKSPACE_ROOT
        )

    @abc.abstractmethod
    async def write_file(
        self,
        path: str,
        content: bytes,
        mode: int = 0o644,
    ) -> None:
        """Write a file atomically into the sandboxed workspace."""

    @abc.abstractmethod
    async def list_dir(self, path: str) -> list[file_types.DirEntry]:
        """List directory entries inside the sandboxed workspace."""

    @abc.abstractmethod
    async def desktop_action(
        self,
        action: str,
        args: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Run a desktop automation action in the workspace.

        Forwards to the runner via ``harness:desktop_action`` /
        ``harness:desktop_action_result``. Returns the runner result dict
        (e.g. ``ok``, ``image_b64``, ``width``, ``height`` for screenshots).
        Raises on runner-reported ``error``.
        """

    @abc.abstractmethod
    async def process_start(
        self,
        command: str,
        workdir: str = HARNESS_WORKSPACE_ROOT,
        env: dict[str, str] | None = None,
        name: str = "",
        *,
        session_id: str | None = None,
        kind: str = "persistent",
    ) -> dict[str, Any]:
        """Start a detached background process in the workspace.

        ``name`` is the identity per workspace (required by the tool
        layer): reusing an existing name restarts the same application
        in place (stable id, new log, run count +1, command/workdir
        overwritten). Returns a JSON-serializable dict (``process_id``,
        ``status``, ``pid``, ``exit_code``, ``log_path``, ``run_count``,
        ``kind``, ...). The backend assigns the process id; logs stay in
        the workspace and are read back via ``read_file`` using the
        returned ``log_path``.

        ``kind="temp"`` starts a session-scoped row (requires
        ``session_id``) that the harness cleanup hook stops when the
        owning run finishes.
        """

    @abc.abstractmethod
    async def process_list(
        self, *, session_id: str | None = None
    ) -> list[dict[str, Any]]:
        """List background processes of the workspace (newest first).

        ``session_id`` scopes temp rows to the owning agent session.
        """

    @abc.abstractmethod
    async def process_get(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Return one background process scoped to the workspace.

        ``process_id`` accepts the process UUID or its exact name. Temp
        rows only resolve within their owning session.
        """

    @abc.abstractmethod
    async def process_stop(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Stop a background process (SIGTERM, then SIGKILL after grace).

        ``process_id`` accepts the process UUID or its exact name. Temp
        rows only resolve within their owning session.
        """

    @abc.abstractmethod
    async def process_restart(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Restart a background process on the same row (stable id, new log).

        ``process_id`` accepts the process UUID or its exact name; the
        stored command/workdir are reused. Temp rows only restart from
        within their owning session.
        """

    @abc.abstractmethod
    async def process_delete(self, process_id: str) -> dict[str, Any]:
        """Delete a background process from the list (stops first if running).

        ``process_id`` accepts the process UUID or its exact name.
        Returns ``{"process_id": ..., "deleted": True}``.
        """

    async def ensure_runtime_artifact(
        self, artifact_id: str, version: str
    ) -> dict[str, Any]:
        """Provision a trusted, pinned executable inside this workspace."""
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support runtime artifacts"
        )

    async def open_process(
        self,
        command: list[str],
        workdir: str = HARNESS_WORKSPACE_ROOT,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
        *,
        owner: dict[str, str] | None = None,
        process_profile: ProcessProfile | None = None,
    ) -> WorkspaceByteStream:
        """Open stdio with optional ownership and an isolated process profile.

        Agent leases default to the agent profile. Helpers must explicitly select
        ``helper`` and use an empty environment under the same agent lease.
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support open_process"
        )

    async def open_tcp(
        self,
        host: str,
        port: int,
        tls: bool = False,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> WorkspaceByteStream:
        """Open a workspace-local TCP stream (DNS+connect inside workspace)."""
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support open_tcp"
        )


class MissingAccessor(WorkspaceAccessor):
    """Fallback accessor that fails loudly when no accessor is wired."""

    async def exec_wait(
        self, command, workdir=HARNESS_WORKSPACE_ROOT, env=None, timeout=None
    ):
        """Raise (no workspace connected)."""
        raise RuntimeError("No workspace accessor configured")

    async def read_file(self, path, max_size=None):
        """Raise (no workspace connected)."""
        raise RuntimeError("No workspace accessor configured")

    async def write_file(self, path, content, mode=0o644):
        """Raise (no workspace connected)."""
        raise RuntimeError("No workspace accessor configured")

    async def list_dir(self, path):
        """Raise (no workspace connected)."""
        raise RuntimeError("No workspace accessor configured")

    async def desktop_action(self, action, args=None, timeout=None):
        """Raise (no workspace connected)."""
        raise RuntimeError("No workspace accessor configured")

    async def process_start(
        self,
        command,
        workdir="/workspace",
        env=None,
        name="",
        *,
        session_id=None,
        kind="persistent",
    ):
        """Raise (no workspace connected)."""
        raise RuntimeError("No workspace accessor configured")

    async def process_list(self, *, session_id=None):
        """Raise (no workspace connected)."""
        raise RuntimeError("No workspace accessor configured")

    async def process_get(self, process_id, *, session_id=None):
        """Raise (no workspace connected)."""
        raise RuntimeError("No workspace accessor configured")

    async def process_stop(self, process_id, *, session_id=None):
        """Raise (no workspace connected)."""
        raise RuntimeError("No workspace accessor configured")

    async def process_restart(self, process_id, *, session_id=None):
        """Raise (no workspace connected)."""
        raise RuntimeError("No workspace accessor configured")

    async def process_delete(self, process_id):
        """Raise (no workspace connected)."""
        raise RuntimeError("No workspace accessor configured")

    async def open_process(
        self, command, workdir="/workspace", env=None, timeout=None, *, owner=None
    ):
        """Raise (no workspace connected)."""
        raise RuntimeError("No workspace accessor configured")

    async def open_tcp(self, host, port, tls=False, server_hostname=None, timeout=None):
        """Raise (no workspace connected)."""
        raise RuntimeError("No workspace accessor configured")


#: Opens workspace access for a workspace id; sync or async (tests fake it).
AccessorFactory = Callable[[str], Awaitable[WorkspaceAccessor] | WorkspaceAccessor]
