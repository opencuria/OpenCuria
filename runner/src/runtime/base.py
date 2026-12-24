"""Abstract base class for runtime backends.

The runtime backend is responsible for managing the lifecycle of isolated
QEMU/KVM virtual machines.  Concrete implementations
must implement every abstract method defined here.
"""

from __future__ import annotations

import abc
import json
from collections.abc import AsyncIterable, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .managed_process import (
    TOKEN_PROBE_CODE,
    ProcessLaunch,
    managed_close_argv,
    validate_guest_token,
)

#: Output limits of guest commands (stdout and stderr together, bytes). Guest
#: binaries are untrusted: every caller states how much output it can use, and
#: more fails the command instead of growing runner memory.
PROBE_OUTPUT_LIMIT = 64 * 1024
COMMAND_OUTPUT_LIMIT = 1024 * 1024
#: Desktop clipboard text read back from a guest.
CLIPBOARD_OUTPUT_LIMIT = 2 * 1024 * 1024


class GuestLifecycleChangedError(RuntimeError):
    """The VM stopped or restarted while a guest command was being started.

    The command did not run; whether it would have succeeded is unknown.
    """


class CommandOutputLimitError(RuntimeError):
    """A guest command wrote more output than its caller accepts."""

    def __init__(self, limit: int) -> None:
        super().__init__(f"Command output exceeded {limit} bytes")
        self.limit = limit


class TcpForwardingRefusedError(RuntimeError):
    """The guest's transport opens no more TCP connections (a relay process must)."""


def base64_output_limit(raw_bytes: int) -> int:
    """Bytes ``base64`` prints for *raw_bytes* (76-column lines with newlines)."""
    encoded = (raw_bytes + 2) // 3 * 4
    return encoded + (encoded + 75) // 76


@dataclass(frozen=True)
class WorkspaceConfig:
    """Parameters for creating a new workspace environment.

    ``image`` is a QCOW2 base image path. Each VM gets its own libvirt network
    and overlay disk.
    """

    workspace_id: str
    image: str
    qemu_vcpus: int | None = None
    qemu_memory_mb: int | None = None
    qemu_disk_size_gb: int | None = None
    #: Guest OS the control plane expects; the image manifest is authoritative.
    guest_os: str | None = None


@dataclass(frozen=True)
class RuntimeStatus:
    """Status information returned by the runtime."""

    instance_id: str
    status: str  # normalised: "running", "exited", "created", "dead"
    name: str | None = None


#: Instance id prefixes of the disposable guests that build and capture images.
TEMPORARY_GUEST_PREFIXES = ("image-build-", "image-capture-")


@dataclass(frozen=True)
class RuntimeWorkspaceInfo:
    """Workspace information discovered from the runtime.

    Used by ``list_workspaces`` to reconstruct workspace state from
    libvirt metadata and status without needing a local database.
    """

    workspace_id: str
    instance_id: str
    status: str  # normalised: "running", "exited", etc.
    name: str | None = None
    guest_os: str = "linux"


@dataclass
class ProcessHandle:
    """Opaque handle for a generic non-TTY bidirectional process stream.

    Created by ``spawn_process``; drive I/O with ``process_read`` /
    ``process_write`` / ``process_close`` / ``process_wait``.

    ``instance_id`` identifies the libvirt domain. ``handle`` stores the
    transport's I/O object.
    ``metadata`` holds runtime-specific data (exec id, pidfile, …).
    """

    instance_id: str
    handle: object
    metadata: dict[str, object] = field(default_factory=dict[str, object])
    closed: bool = field(default=False, init=False)


#: Reports progress lines of a long runtime operation (image builds).
ProgressCallback = Callable[[str], Awaitable[None]]


@dataclass(frozen=True)
class GuestCommand:
    """A command to run to completion in a guest, with stdin closed."""

    argv: list[str]
    #: Output bytes after which the command's channel closes.
    max_output: int
    workdir: str | None = None
    #: May carry credentials: never part of a repr.
    env: dict[str, str] | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ImageBuild:
    """An image definition to build in a disposable guest, and its target."""

    #: Base image, e.g. ``ubuntu:24.04`` or a Windows 11 edition.
    base_distro: str
    #: Script run inside the build guest (bash on Linux, PowerShell on Windows).
    init_script: str
    #: Managed path the finished image is published at.
    image_path: str
    #: Durable operation that owns the build guest.
    operation_id: str | None
    image_instance_id: str | None


@dataclass(frozen=True)
class PtyLaunch:
    """An interactive terminal to open: window size, command and environment."""

    cols: int = 80
    rows: int = 24
    workdir: str | None = None
    #: May carry credentials: never part of a repr.
    env: dict[str, str] | None = field(default=None, repr=False)
    #: argv of the terminal program; a login shell when ``None``.
    command: list[str] | None = None


@dataclass
class PtyHandle:
    """Opaque handle for an interactive PTY session.

    Created by ``exec_pty`` and passed to ``pty_read``/``pty_write``/
    ``pty_resize``/``pty_close``.

    ``instance_id`` identifies the libvirt domain. ``handle`` stores the
    asyncssh process. ``metadata`` holds additional transport data.
    """

    instance_id: str
    handle: object
    metadata: dict[str, object] = field(default_factory=dict[str, object])
    closed: bool = field(default=False, init=False)


@dataclass(frozen=True)
class ImageInstanceInfo:
    """Metadata for an image instance captured from a workspace.

    ``image_ref`` is the runner reference the control plane stores and later
    passes back to delete the image or clone workspaces from it.
    """

    image_ref: str
    workspace_id: str
    name: str
    created_at: datetime
    size_bytes: int | None = None
    min_disk_size_gb: int | None = None
    virtual_size_bytes: int | None = None


@dataclass
class StorageResource:
    """One observed storage object; null sizes never mean zero."""

    resource_id: str
    kind: str
    managed: bool
    aliases: list[str] = field(default_factory=list[str])
    dependencies: list[str] = field(default_factory=list[str])
    state: str = "unknown"
    allocated_bytes: int | None = None
    logical_bytes: int | None = None
    virtual_bytes: int | None = None
    shared_bytes: int | None = None
    reclaimable_bytes: int | None = None
    provenance: str = "inspection"
    metadata: dict[str, object] = field(default_factory=dict[str, object])


@dataclass
class RuntimeInventory:
    """Observed physical storage graph of one runtime."""

    complete: bool = False
    collected_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    resources: list[StorageResource] = field(default_factory=list[StorageResource])
    errors: list[str] = field(default_factory=list[str])
    #: Capacity of each host filesystem holding runtime storage: id and path
    #: (str), capacity, available and used bytes (int).
    filesystems: list[dict[str, str | int]] = field(
        default_factory=list[dict[str, str | int]]
    )
    foreign_resource_count: int = 0


class RuntimeBackend(abc.ABC):
    """Abstract interface for workspace runtime management.

    Keeps workspace operations independent of the QEMU/libvirt transport.
    """

    # --- Lifecycle ------------------------------------------------------------

    @abc.abstractmethod
    async def create_workspace(self, config: WorkspaceConfig) -> str:
        """Create and start a new workspace environment.

        Returns the libvirt domain name.
        """

    @abc.abstractmethod
    async def stop_workspace(self, instance_id: str) -> None:
        """Stop a running workspace."""

    @abc.abstractmethod
    async def start_workspace(self, instance_id: str) -> None:
        """Start a previously stopped workspace."""

    @abc.abstractmethod
    async def remove_workspace(self, instance_id: str) -> None:
        """Remove the workspace and clean up resources."""

    async def reconfigure_workspace(
        self,
        instance_id: str,
        *,
        qemu_vcpus: int,
        qemu_memory_mb: int,
        qemu_disk_size_gb: int,
        restart: bool,
    ) -> None:
        """Reconfigure workspace resources.

        Runtimes that do not support reconfiguration should raise
        ``NotImplementedError``.
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support reconfigure_workspace"
        )

    async def validate_reconfigure(
        self,
        instance_id: str,
        *,
        qemu_vcpus: int,
        qemu_memory_mb: int,
        qemu_disk_size_gb: int,
    ) -> None:
        """Refuse a resource change before any effect.

        Raise ``OperationRejectedError`` for values ``reconfigure_workspace`` would
        reject; the default accepts everything.
        """
        del instance_id, qemu_vcpus, qemu_memory_mb, qemu_disk_size_gb

    async def inventory(self) -> RuntimeInventory:
        """Return a full physical graph or explicit incomplete inspection."""
        return RuntimeInventory(errors=["Inventory unsupported"])

    # --- Inspection -----------------------------------------------------------

    @abc.abstractmethod
    async def workspace_exists(self, instance_id: str) -> bool:
        """Check whether the workspace environment still exists."""

    @abc.abstractmethod
    async def get_workspace_status(self, instance_id: str) -> RuntimeStatus:
        """Return current status information for the workspace."""

    @abc.abstractmethod
    async def list_workspaces(self) -> list[RuntimeWorkspaceInfo]:
        """Discover all opencuria workspaces managed by this runtime.

        Returns workspace info reconstructed from metadata/labels.
        """

    # --- Execution ------------------------------------------------------------

    async def exec_command_wait(
        self,
        instance_id: str,
        command: list[str],
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        *,
        max_output: int,
    ) -> tuple[int, str]:
        """Execute a command and wait for completion.

        Returns (exit_code, stdout followed by stderr). More than *max_output*
        bytes of output close the command's channel and raise
        :class:`CommandOutputLimitError`; so does cancelling the caller (without
        the error), so a deadline around the call also ends the command.
        """
        return await self._run_command(
            instance_id, GuestCommand(command, max_output, workdir, env)
        )

    @abc.abstractmethod
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        """Run *command* as :meth:`exec_command_wait` describes."""

    async def exec_with_input(
        self,
        instance_id: str,
        command: list[str],
        data: bytes,
        workdir: str | None = None,
        *,
        max_output: int,
    ) -> tuple[int, str, str]:
        """Run a command with ``data`` on stdin (secrets never in argv).

        Output is bounded like :meth:`exec_command_wait`.
        """
        raise NotImplementedError("Runtime does not support stdin execution")

    @abc.abstractmethod
    async def put_archive(
        self,
        instance_id: str,
        path: str,
        data: bytes | AsyncIterable[bytes],
    ) -> None:
        """Extract a tar archive stream into *path* inside the workspace.

        Blocks of an iterable are read as fast as the guest takes them, so a
        large archive never has to be in memory.
        """

    # --- Generic non-TTY bidirectional process streams ---------------------

    # Limits shared by all runtime implementations of the generic stream
    # transport (MCP stdio / workspace-local TCP relay).  Chunk sizes are
    # bounded so one peer can never force unbounded buffering.
    STREAM_CHUNK_SIZE = 1024 * 1024

    @property
    def supports_managed_process(self) -> bool:
        """Whether durable fenced stream launch/close is implemented."""
        return False

    async def probe_managed_token(self, instance_id: str) -> dict[str, str]:
        """Read boot + PID1 starttime before a managed launch is committed."""
        code, output = await self.exec_command_wait(
            instance_id,
            ["python3", "-c", TOKEN_PROBE_CODE],
            max_output=PROBE_OUTPUT_LIMIT,
        )
        if code != 0:
            raise RuntimeError("Managed guest token probe failed")
        return validate_guest_token(json.loads(output))

    async def spawn_process(
        self, instance_id: str, launch: ProcessLaunch
    ) -> ProcessHandle:
        """Spawn a non-TTY bidirectional process inside the workspace.

        ``launch`` names the argv (never shell-joined by the caller), its
        working directory and child-only environment (least privilege:
        persistent workspace credentials are NOT sourced). Managed launches
        carry the runner-selected durable guest control directory, persisted
        before spawning, and the guest incarnation token sampled before the
        managed intent commit (never supplied by an external RPC); isolated
        launches name the agent or helper profile and the runner-selected
        temporary home.

        Returns a ``ProcessHandle`` with split stdout/stderr streams.
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support spawn_process"
        )

    async def open_tcp(self, instance_id: str, host: str, port: int) -> ProcessHandle:
        """Connect to ``host:port`` from inside the guest without a guest process.

        The handle's stdout and stdin carry the connection's bytes; it has no
        stderr and no exit code. The guest resolves *host*.

        Raises:
            TcpForwardingRefusedError: The transport opens no connections in
                this guest, or none for now.
            RuntimeError: The connection failed.
        """
        raise TcpForwardingRefusedError(
            f"{self.__class__.__name__} cannot connect to {host}:{port} "
            f"in {instance_id}"
        )

    async def process_read(
        self,
        handle: ProcessHandle,
        stream: str = "stdout",
        size: int = 65536,
    ) -> bytes:
        """Read raw bytes from *stream* (``"stdout"``/``"stderr"``).

        Blocks until data is available.  Returns ``b""`` on EOF.
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support process_read"
        )

    async def process_write(self, handle: ProcessHandle, data: bytes) -> None:
        """Write raw bytes to the process stdin."""
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support process_write"
        )

    async def process_write_eof(self, handle: ProcessHandle) -> None:
        """Half-close the process stdin (graceful EOF)."""
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support process_write_eof"
        )

    async def process_wait(self, handle: ProcessHandle) -> int | None:
        """Wait for the process tree to exit; return the exit code."""
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support process_wait"
        )

    async def close_managed_process(
        self,
        instance_id: str,
        control_path: str,
    ) -> bool:
        """Fence late starts and verify group termination; raise if unknown."""
        code, _ = await self.exec_command_wait(
            instance_id,
            managed_close_argv(control_path),
            max_output=PROBE_OUTPUT_LIMIT,
        )
        if code != 0:
            raise RuntimeError("Managed stream termination unverified")
        return True

    async def process_detach(self, handle: ProcessHandle) -> None:
        """Release local transport only after lifecycle proves guest death.

        Must never exec or signal the guest. Unsupported runtimes fail closed.
        """
        raise NotImplementedError("Local stream detach unsupported")

    async def process_close(self, handle: ProcessHandle) -> bool | None:
        """Terminate the tree and release transport resources.

        Managed handles return True only after confirmed fenced group closure,
        or raise on unknown outcome; unmanaged handles return None.
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support process_close"
        )

    def is_transport_failure(self, error: BaseException) -> bool:
        """Whether *error* means the guest transport refused or lost the call.

        Such failures (e.g. an exhausted guest session limit) say nothing
        about the command itself and are reported as an unreachable
        workspace instead of a command failure.
        """
        del error
        return False

    # --- PTY / interactive terminal -----------------------------------------

    @abc.abstractmethod
    async def exec_pty(
        self, instance_id: str, launch: PtyLaunch | None = None
    ) -> PtyHandle:
        """Create an interactive PTY shell inside the workspace.

        Returns a ``PtyHandle`` that can be used for bidirectional I/O.
        """

    @abc.abstractmethod
    async def pty_read(self, handle: PtyHandle, size: int = 4096) -> bytes:
        """Read raw bytes from the PTY. Blocks until data is available.

        Returns ``b""`` when the PTY is closed / EOF.
        """

    @abc.abstractmethod
    async def pty_write(self, handle: PtyHandle, data: bytes) -> None:
        """Write raw bytes (stdin) to the PTY."""

    @abc.abstractmethod
    async def pty_resize(self, handle: PtyHandle, cols: int, rows: int) -> None:
        """Resize the PTY window."""

    @abc.abstractmethod
    async def pty_close(self, handle: PtyHandle) -> None:
        """Close the PTY and release resources."""

    # --- Image instances -----------------------------------------------------

    async def create_image_instance(
        self,
        instance_id: str,
        name: str,
        *,
        image_instance_id: str | None = None,
        operation_id: str | None = None,
        credential_clean: bool = False,
    ) -> ImageInstanceInfo:
        """Capture the workspace as the image instance ``image_instance_id``."""
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support image instances"
        )

    async def delete_image_instance(self, image_ref: str) -> None:
        """Delete a previously created image instance."""
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support image instances"
        )

    async def create_workspace_from_image_instance(
        self, image_ref: str, config: WorkspaceConfig
    ) -> str:
        """Create a new workspace from an image instance.

        Returns the instance ID of the new workspace.
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support image instances"
        )
