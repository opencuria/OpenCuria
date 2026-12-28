"""Guest SSH transports: host-key trust, generation fencing and readiness."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import Protocol, TypeVar

import asyncssh
import structlog

from src.config import RunnerSettings
from src.runtime.base import (
    PROBE_OUTPUT_LIMIT,
    CommandOutputLimitError,
    GuestLifecycleChangedError,
)

from .guest_os import GuestBootstrapError, GuestOS, guest_for
from .network import QemuNetwork
from .storage import write_private_file

logger = structlog.get_logger(__name__)


#: SSH processes opened in binary mode (``encoding=None``), as behind every
#: handle this runtime returns. AsyncSSH cannot infer the stream type from
#: ``encoding``, so each opened process declares it.
GuestProcess = asyncssh.SSHClientProcess[bytes]

#: Bytes read per call from a bounded command's stdout or stderr.
_EXEC_READ_CHUNK = 64 * 1024
_SSH_KEEPALIVE_INTERVAL = 30
_SSH_KEEPALIVE_COUNT_MAX = 5
_SSH_CLOSE_TIMEOUT = 2.0
#: Everything a guest streams passes through this cipher. With the AES
#: instructions of the runner's CPU it costs about a third less CPU time than
#: AsyncSSH's first choice, ChaCha20-Poly1305; the defaults stay as fallback.
_SSH_CIPHERS = "^aes256-gcm@openssh.com"
#: Transport failures after which a guest may still become reachable.
_TRANSPORT_ERRORS = (OSError, asyncssh.Error, asyncio.TimeoutError)


class _Channel(Protocol):
    """What owns an opened SSH channel (a process or a session)."""

    def close(self) -> None:
        """Close the channel."""


_Opened = TypeVar("_Opened", bound=_Channel)


async def open_channel(opening: Awaitable[_Opened]) -> _Opened:
    """Await an SSH channel being opened; a cancelled caller still closes it.

    AsyncSSH leaves a channel open when the coroutine opening it is cancelled
    after the guest accepted it (its open confirmation or exec reply is on the
    way), so the guest command would run on with nobody reading it. The
    opening finishes in its own task, which closes the channel if the caller
    is gone by then.
    """
    task = asyncio.ensure_future(opening)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:

        def close_once_open(done: asyncio.Future[_Opened]) -> None:
            if not done.cancelled() and done.exception() is None:
                done.result().close()

        task.add_done_callback(close_once_open)
        raise


class LoginShellError(RuntimeError):
    """The guest's login shell ended without running the command."""

    def __init__(self) -> None:
        super().__init__("The guest's login shell did not run the command")


class OutputMark:
    """Tells a command's output from what its login shell printed before.

    The guest's server runs commands with the user's login shell, and that one
    reads files like ``.bashrc`` first, which may print anything.
    """

    def __init__(self) -> None:
        self._mark = secrets.token_hex(16)

    def before(self, command: str) -> str:
        """Return *command* with the mark as first output on both streams."""
        # Without the trace of a shell that prints its commands (``set -x``).
        quiet = "{ set +x; } 2>/dev/null"
        return f"{quiet}; printf {self._mark}; printf {self._mark} >&2; {command}"

    async def skip_to(self, stream: asyncssh.SSHReader[bytes]) -> None:
        """Drop what *stream* has up to the mark (64 KiB at most)."""
        try:
            await stream.readuntil(self._mark.encode())
        except asyncio.IncompleteReadError:
            # Raises the end of the transport instead, if that is the reason.
            await stream.read(1)
            raise LoginShellError from None

    def after(self, output: str) -> str:
        """Return what follows the mark in all of a stream's output."""
        return output.partition(self._mark)[2]


async def read_bounded(
    process: GuestProcess, max_output: int, mark: OutputMark | None = None
) -> tuple[bytes, bytes]:
    """Drain stdout and stderr, each from *mark* on.

    Raises:
        CommandOutputLimitError: Together they exceed *max_output*.
    """
    remaining = max_output

    async def drain(stream: asyncssh.SSHReader[bytes]) -> bytes:
        nonlocal remaining
        if mark is not None:
            await mark.skip_to(stream)
        data = bytearray()
        while chunk := await stream.read(_EXEC_READ_CHUNK):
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
    finally:
        for reader in readers:
            reader.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
    return stdout, stderr


def _transient_transport_failure(exc: RuntimeError) -> bool:
    """Whether *exc* wraps a transport failure other than a host-key mismatch."""
    cause = exc.__cause__
    return isinstance(cause, _TRANSPORT_ERRORS) and not isinstance(
        cause, asyncssh.HostKeyNotVerifiable
    )


@dataclass
class _SSHState:
    """Stable per-instance ownership, retained across lifecycle invalidations."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    connection: asyncssh.SSHClientConnection | None = None
    generation: int = 0
    blocked: bool = False


class QemuSSH(QemuNetwork):
    """Share one fenced SSH transport per guest and wait for first boot."""

    def __init__(self, settings: RunnerSettings) -> None:
        super().__init__(settings)
        self._ssh_states: dict[str, _SSHState] = {}

    def _load_tofu_key(
        self, instance_id: str, ip: str
    ) -> asyncssh.SSHKnownHosts | None:
        """Return a known-hosts validator for reconnect verification.

        Loads the stored host key (memory cache → disk file) and wraps it
        in an ``SSHKnownHosts`` object that asyncssh uses to verify the
        server's identity.  Returns ``None`` if no key has been stored yet
        (i.e. this is the very first connection — TOFU applies).
        """
        entry = self._host_key_cache.get(instance_id)
        if not entry:
            key_file = self._host_key_file(instance_id)
            if key_file.exists():
                entry = key_file.read_text().strip()
                self._host_key_cache[instance_id] = entry

        if not entry:
            return None

        # The entry is stored as "ip keytype base64key"; substitute the
        # current IP so the lookup always matches (IP is static but defensive).
        parts = entry.split(" ", 1)
        if len(parts) == 2:
            entry = f"{ip} {parts[1]}"

        try:
            return asyncssh.import_known_hosts(entry)
        except ValueError:
            # A malformed stored key is treated like no stored key: forget it,
            # so the next successful connect pins the server's key again.
            self._host_key_cache.pop(instance_id, None)
            logger.warning("vm_host_key_invalid", instance_id=instance_id)
            return None

    async def _save_tofu_key(
        self,
        instance_id: str,
        ip: str,
        conn: asyncssh.SSHClientConnection,
    ) -> None:
        """Persist the server's host key after the first successful connect.

        Stores the key both in the in-memory cache and on disk so that all
        subsequent connections can verify the VM's identity (TOFU model).
        """
        try:
            server_key = conn.get_server_host_key()
            if server_key is None:
                return
            key_bytes = server_key.export_public_key()
            key_str = key_bytes.decode().strip()
            entry = f"{ip} {key_str}"

            self._host_key_cache[instance_id] = entry
            # Pinned atomically: a crash mid-write never leaves a broken
            # entry, which would be forgotten and pinned again on next use.
            write_private_file(self._host_key_file(instance_id), entry + "\n")

            logger.info(
                "vm_host_key_saved",
                instance_id=instance_id,
                ip=ip,
                key_type=key_str.split()[0] if " " in key_str else "unknown",
            )
        except (OSError, ValueError) as exc:
            logger.warning(
                "vm_host_key_save_failed",
                instance_id=instance_id,
                error=str(exc),
            )

    def _ssh_state(self, instance_id: str) -> _SSHState:
        """Keep lock identity stable for queued acquires across stop/recreate."""
        state = self._ssh_states.get(instance_id)
        if state is None:
            state = _SSHState()
            self._ssh_states[instance_id] = state
        return state

    @staticmethod
    def _check_ssh_generation(state: _SSHState, generation: int) -> None:
        if state.blocked or state.generation != generation:
            raise GuestLifecycleChangedError("SSH lifecycle changed while connecting")

    @staticmethod
    async def _close_ssh_connection(conn: asyncssh.SSHClientConnection) -> None:
        """Close an owned transport without delaying lifecycle work indefinitely."""
        conn.close()
        try:
            await asyncio.wait_for(conn.wait_closed(), timeout=_SSH_CLOSE_TIMEOUT)
        except (OSError, asyncssh.Error, asyncio.TimeoutError):
            conn.abort()
        except asyncio.CancelledError:
            conn.abort()
            raise

    async def _invalidate_ssh(self, instance_id: str) -> None:
        """Fence late connects before awaiting deliberate transport shutdown."""
        state = self._ssh_state(instance_id)
        state.generation += 1
        state.blocked = True
        conn, state.connection = state.connection, None
        if conn is not None:
            await self._close_ssh_connection(conn)

    async def _connect_ssh(
        self,
        instance_id: str,
        state: _SSHState,
        generation: int,
        timeout: float,
    ) -> asyncssh.SSHClientConnection:
        """Connect under the state lock; never publish a stale candidate."""
        self._check_ssh_generation(state, generation)
        cached = state.connection
        if cached is not None and not cached.is_closed():
            return cached
        state.connection = None
        conn = await self._dial_ssh(instance_id, state, generation, timeout)
        state.connection = conn
        return conn

    async def _dial_ssh(
        self,
        instance_id: str,
        state: _SSHState,
        generation: int,
        timeout: float,
    ) -> asyncssh.SSHClientConnection:
        """Authenticate with one host-key policy, keepalive and generation fence."""
        ip = await self._get_vm_ip(instance_id)
        self._check_ssh_generation(state, generation)
        known_hosts = await asyncio.to_thread(self._load_tofu_key, instance_id, ip)
        self._check_ssh_generation(state, generation)
        try:
            conn = await asyncssh.connect(
                ip,
                username=self._ssh_user,
                client_keys=[str(self._ssh_key_path)],
                known_hosts=known_hosts,
                encryption_algs=_SSH_CIPHERS,
                connect_timeout=timeout,
                keepalive_interval=_SSH_KEEPALIVE_INTERVAL,
                keepalive_count_max=_SSH_KEEPALIVE_COUNT_MAX,
            )
        except asyncssh.HostKeyNotVerifiable as exc:
            raise RuntimeError(
                f"SSH host key mismatch for VM {instance_id} ({ip}) — "
                "possible MITM or VM was recreated. "
                f"Delete {self._host_key_file(instance_id)} to reset."
            ) from exc
        try:
            self._check_ssh_generation(state, generation)
            if not self._host_key_cache.get(instance_id):
                await self._save_tofu_key(instance_id, ip, conn)
            self._check_ssh_generation(state, generation)
        except BaseException:
            await self._close_ssh_connection(conn)
            raise
        return conn

    async def _wait_for_ssh(self, instance_id: str) -> str:
        """Enable SSH after VM startup and wait for authenticated readiness.

        Initial setup and subsequent starts share connection ownership and
        persisted host-key verification with normal reconnects. Only explicit
        startup reopens admission after a lifecycle invalidation.
        """
        state = self._ssh_state(instance_id)
        generation = state.generation
        state.blocked = False
        # Guests are recorded when this runtime defines or starts them.
        guest = guest_for(self._guest_cache.get(instance_id))
        ssh_timeout = max(self._ssh_timeout, guest.ssh_timeout_floor)
        deadline = asyncio.get_running_loop().time() + ssh_timeout
        async with state.lock:
            self._check_ssh_generation(state, generation)
            while (remaining := deadline - asyncio.get_running_loop().time()) > 0:
                try:
                    await self._connect_ssh(
                        instance_id, state, generation, min(5, remaining)
                    )
                    vm_ip = await asyncio.to_thread(
                        self._get_workspace_vm_ip, instance_id
                    )
                except _TRANSPORT_ERRORS:
                    self._check_ssh_generation(state, generation)
                else:
                    logger.info("vm_ssh_ready", instance_id=instance_id, ip=vm_ip)
                    return vm_ip
                remaining = deadline - asyncio.get_running_loop().time()
                await asyncio.sleep(min(2, max(0, remaining)))
                self._check_ssh_generation(state, generation)
        raise RuntimeError(
            f"VM {instance_id} did not become reachable via SSH within {ssh_timeout}s"
        )

    async def _wait_for_cloud_init(self, instance_id: str) -> None:
        """Wait for first-boot completion before provisioning or admitting work.

        SSH can start before the guest's first-boot configuration finishes
        (cloud-init's final modules and SSH restart on Linux, the bootstrap
        task on Windows). Only this read-only status probe may be retried after
        a bootstrap disconnect; the actual image script is issued exactly once
        afterwards.
        """
        guest = await self._resolve_guest(instance_id)
        timeout = max(
            getattr(self._settings, "qemu_cloud_init_timeout", 300),
            guest.first_boot_timeout_floor,
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while (remaining := deadline - loop.time()) > 0:
            if await self._first_boot_finished(instance_id, guest, min(10, remaining)):
                return
            await asyncio.sleep(min(1, max(0, deadline - loop.time())))
        raise RuntimeError(f"Guest cloud-init did not complete within {timeout}s")

    async def _first_boot_finished(
        self, instance_id: str, guest: GuestOS, timeout: float
    ) -> bool:
        """Probe first-boot state once; an interrupted transport means not yet."""
        try:
            state = guest.first_boot_state(
                *await asyncio.wait_for(
                    self._run_first_boot_probe(instance_id, guest), timeout
                )
            )
        except GuestBootstrapError as exc:
            raise RuntimeError(str(exc)) from exc
        except _TRANSPORT_ERRORS:
            # cloud-init's final ssh restart can close the first transport.
            # The next acquisition reconnects once it is observed closed.
            return False
        except RuntimeError as exc:
            if not _transient_transport_failure(exc):
                raise
            return False
        except (ValueError, TypeError) as exc:
            raise RuntimeError("Invalid guest cloud-init status") from exc
        if state == "degraded":
            logger.warning("vm_cloud_init_degraded", instance_id=instance_id)
        return state in ("done", "degraded")

    async def _run_first_boot_probe(
        self, instance_id: str, guest: GuestOS
    ) -> tuple[int | None, str]:
        """Run the guest's read-only first-boot status command."""
        ssh = await self._get_ssh(instance_id)
        mark = OutputMark()
        command = mark.before(guest.first_boot_probe())
        exit_status, output = await self._run_guest(ssh, command, check=False)
        return exit_status, mark.after(output)

    @staticmethod
    async def _run_guest(
        ssh: asyncssh.SSHClientConnection, command: str, *, check: bool
    ) -> tuple[int | None, str]:
        """Return a guest command's exit status and stdout.

        Callers set the deadline; a cancelled one closes the command. More
        output than a probe has fails it.
        """
        process: GuestProcess = await open_channel(
            ssh.create_process(command, encoding=None)
        )
        try:
            stdout, _ = await read_bounded(process, PROBE_OUTPUT_LIMIT)
            await process.wait(check=check)
            return process.exit_status, stdout.decode("utf-8", "replace")
        finally:
            process.close()

    async def _get_ssh(self, instance_id: str) -> asyncssh.SSHClientConnection:
        """Reuse open transports; only reconnect after an observed disconnect.

        Exec/channel failures say nothing about transport liveness. Protocol
        keepalives detect silent failures without consuming a session channel
        or tearing down streams because a guest command was slow. No issued
        command is ever replayed on the replacement transport.
        """
        state = self._ssh_state(instance_id)
        generation = state.generation
        self._check_ssh_generation(state, generation)
        async with state.lock:
            try:
                return await self._connect_ssh(instance_id, state, generation, 10)
            except _TRANSPORT_ERRORS as exc:
                raise RuntimeError(
                    f"SSH reconnect to VM {instance_id} failed: {exc}"
                ) from exc

    async def _get_vm_ip(self, instance_id: str) -> str:
        """Get the IP address of a running VM.

        With per-workspace isolated networks the VM IP is always deterministic
        (second host in the /30 block) and can be read directly from the
        network's libvirt XML — no DHCP lease lookup required.
        """
        return await asyncio.to_thread(self._get_workspace_vm_ip, instance_id)
