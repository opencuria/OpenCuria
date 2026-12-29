"""Runner configuration via pydantic-settings.

All settings are loaded from environment variables with the prefix RUNNER_
and optionally from a .env file in the runner directory.
"""

import ipaddress
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

#: Schemes the Socket.IO client accepts for the backend URL.
_SECURE_SCHEMES = frozenset({"https", "wss"})
_PLAIN_SCHEMES = frozenset({"http", "ws"})


def is_loopback_host(host: str) -> bool:
    """Whether *host* names this machine (``localhost`` or a loopback IP)."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def parse_allowed_networks(value: str) -> tuple[ipaddress.IPv4Network, ...]:
    """Parse comma-separated IPv4 CIDRs; raise ``ValueError`` on anything else."""
    networks: list[ipaddress.IPv4Network] = []
    for item in value.split(","):
        text = item.strip()
        if not text:
            continue
        network = ipaddress.ip_network(text, strict=False)
        if network.version != 4:
            raise ValueError(f"Only IPv4 networks can be allowed: {text}")
        networks.append(ipaddress.IPv4Network(network))
    return tuple(dict.fromkeys(networks))


class RunnerSettings(BaseSettings):
    """Central configuration for the runner process."""

    model_config = SettingsConfigDict(
        env_prefix="RUNNER_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    state_dir: str = str(Path.home() / ".local/share/opencuria/runner")

    # Backend connection. The runner token travels on every (re)connect, so
    # plain http:// or ws:// is accepted only for a loopback backend or with
    # allow_insecure_backend set explicitly.
    backend_url: str = "wss://api.opencuria.example.com"
    allow_insecure_backend: bool = False
    api_token: str = ""
    socketio_path: str = "/ws/runner"

    # Where the self-update gets signed releases. Only this host decides that; the
    # installer uses the same variables.
    release_pointers: str = Field(
        default="https://raw.githubusercontent.com/opencuria/OpenCuria/releases",
        validation_alias="OPENCURIA_RELEASE_POINTERS",
    )
    release_files: str = Field(
        default="https://github.com/opencuria/OpenCuria/releases/download",
        validation_alias="OPENCURIA_RELEASE_FILES",
    )

    # QEMU/KVM settings
    qemu_image_cache_dir: str = "/var/lib/opencuria/images"
    qemu_disk_dir: str = "/var/lib/opencuria/disks"
    qemu_snapshot_dir: str = "/var/lib/opencuria/snapshots"
    qemu_vcpus: int = 2
    qemu_memory_mb: int = 4096
    qemu_disk_size_gb: int = 50
    # Temporary image-build guests have a separate bounded resource budget.
    qemu_build_vcpus: int = Field(default=1, gt=0)
    qemu_build_memory_mb: int = Field(default=2048, gt=0)
    qemu_build_concurrency: int = Field(default=2, gt=0)
    qemu_build_queue_timeout: float = Field(default=1800, gt=0)
    qemu_build_script_timeout: float = Field(default=7200, gt=0)
    qemu_ssh_key_path: str = str(Path.home() / ".local/share/opencuria/ssh/runner_key")
    qemu_ssh_user: str = "root"
    qemu_ssh_timeout: int = 60  # seconds to wait for VM SSH readiness
    qemu_cloud_init_timeout: int = Field(default=300, gt=0)
    # Windows 11 guests: an administrator-provided installation ISO (local path
    # or http(s) URL) and its optional SHA-256. Without it Windows images cannot
    # be built; Linux images are unaffected.
    windows_iso: str = ""
    windows_iso_sha256: str = ""
    qemu_windows_install_timeout: float = Field(default=14400, gt=0)
    qemu_generalize_timeout: float = Field(default=3600, gt=0)

    # Workspace guests reach the internet but not this host or private,
    # link-local or multicast networks. Comma-separated IPv4 CIDRs they may
    # reach as well, e.g. a LAN package mirror, Git server or KMS host.
    workspace_allowed_cidrs: str = ""

    credential_sync_timeout: float = Field(default=120, gt=0)

    # Heartbeat
    inventory_interval: int = 120
    heartbeat_interval: float = 15  # seconds between heartbeats to backend

    # Durable ownership maintenance runs even while disconnected.
    desktop_lease_interval: float = 15
    desktop_lease_timeout: float = 10
    desktop_lease_workers: int = 4
    stream_shutdown_timeout: float = 10

    # Terminals outlive connections. The backend tells on every heartbeat which
    # ones have a client; the runner closes those without one after a while, idle
    # (0 disables) and surplus ones by itself.
    terminal_detached_timeout: float = Field(default=900, gt=0)
    terminal_idle_timeout: float = Field(default=3600, ge=0)
    terminal_max_per_workspace: int = Field(default=4, gt=0)
    terminal_sweep_interval: float = Field(default=15, gt=0)

    # Logging
    log_level: str = "INFO"
    log_format: Literal["json", "console"] = "console"

    @field_validator("workspace_allowed_cidrs")
    @classmethod
    def _valid_allowed_cidrs(cls, value: str) -> str:
        """Fail at startup on a malformed allowed network."""
        parse_allowed_networks(value)
        return value

    @property
    def workspace_allowed_networks(self) -> tuple[ipaddress.IPv4Network, ...]:
        """Networks guests may reach besides the internet."""
        return parse_allowed_networks(self.workspace_allowed_cidrs)

    @model_validator(mode="after")
    def _require_secure_backend(self) -> "RunnerSettings":
        """Reject backend URLs that would send the runner token in cleartext."""
        parts = urlsplit(self.backend_url)
        scheme = parts.scheme.lower()
        if scheme not in _SECURE_SCHEMES | _PLAIN_SCHEMES or not parts.hostname:
            raise ValueError(
                "RUNNER_BACKEND_URL must be an https:// or wss:// URL with a host"
            )
        if (
            scheme in _PLAIN_SCHEMES
            and not is_loopback_host(parts.hostname)
            and not self.allow_insecure_backend
        ):
            raise ValueError(
                "RUNNER_BACKEND_URL uses plain HTTP to a remote host; use https:// "
                "or set RUNNER_ALLOW_INSECURE_BACKEND=true"
            )
        return self
