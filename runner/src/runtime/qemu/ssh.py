"""Guest SSH transports: host-key trust, generation fencing and readiness."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import asyncssh
import structlog

from src.config import RunnerSettings

from .guest_os import GuestBootstrapError, guest_for
from .network import QemuNetwork

logger = structlog.get_logger(__name__)


_SSH_KEEPALIVE_INTERVAL = 30
_SSH_KEEPALIVE_COUNT_MAX = 5
_SSH_CLOSE_TIMEOUT = 2.0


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
        except Exception:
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
            key_file = self._host_key_file(instance_id)
            key_file.write_text(entry + "\n")
            key_file.chmod(0o600)

            logger.info(
                "vm_host_key_saved",
                instance_id=instance_id,
                ip=ip,
                key_type=key_str.split()[0] if " " in key_str else "unknown",
            )
        except Exception as exc:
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
            raise RuntimeError("SSH lifecycle changed while connecting")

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
            return conn
        except BaseException:
            await self._close_ssh_connection(conn)
            raise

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
                    logger.info("vm_ssh_ready", instance_id=instance_id, ip=vm_ip)
                    return vm_ip
                except (OSError, asyncssh.Error, asyncio.TimeoutError):
                    self._check_ssh_generation(state, generation)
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
            try:

                async def probe():
                    ssh = await self._get_ssh(instance_id)
                    return await ssh.run(guest.first_boot_probe(), check=False)

                result = await asyncio.wait_for(probe(), min(10, remaining))
                state = guest.first_boot_state(
                    result.exit_status, str(result.stdout or "")
                )
                if state == "degraded":
                    logger.warning("vm_cloud_init_degraded", instance_id=instance_id)
                if state in ("done", "degraded"):
                    return
            except GuestBootstrapError as exc:
                raise RuntimeError(str(exc)) from exc
            except (OSError, asyncssh.Error, asyncio.TimeoutError):
                # cloud-init's final ssh restart can close the first transport.
                # The next acquisition reconnects once it is observed closed.
                pass
            except RuntimeError as exc:
                cause = exc.__cause__
                if not isinstance(
                    cause, (OSError, asyncssh.Error, asyncio.TimeoutError)
                ):
                    raise
                if isinstance(cause, asyncssh.HostKeyNotVerifiable):
                    raise
            except (ValueError, TypeError) as exc:
                raise RuntimeError("Invalid guest cloud-init status") from exc
            await asyncio.sleep(min(1, max(0, deadline - loop.time())))
        raise RuntimeError(f"Guest cloud-init did not complete within {timeout}s")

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
            except (OSError, asyncssh.Error, asyncio.TimeoutError) as exc:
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
