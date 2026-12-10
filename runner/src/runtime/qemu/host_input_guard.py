"""Host input guard: guests reach this host only with replies, DNS and DHCP.

The guest bridge filter (``network_filter``) is stateless, so it lets guest
TCP from the SSH and desktop ports through to the host's ephemeral ports. A
root guest could bind those ports and connect to host services in that range.
Packets addressed to the host pass its IP input path, where conntrack works
without ``br_netfilter``: this nftables table drops every packet from a
workspace bridge that neither belongs to a connection the host opened
(runner SSH and desktop) nor is a DNS or DHCP request.

The table is the runner's own (``inet``: IPv4 and IPv6). A drop in any table
is final and an accept only ends this table, so the guard holds whatever
order libvirt, Docker, UFW or firewalld give their rules, and it never opens
what they block. Each apply replaces the table in one atomic transaction.
"""

from __future__ import annotations

import os
import subprocess
import threading
from collections.abc import Callable, Sequence

import structlog

from .host_commands import host_program, run_host_program
from .network_filter import WORKSPACE_BRIDGE_PREFIX

logger = structlog.get_logger(__name__)

#: nftables table (family ``inet``) the guard owns.
GUARD_TABLE = "opencuria_guest_input"

#: Runs ``argv`` with ``stdin`` as input; raises when the command fails.
CommandRunner = Callable[[Sequence[str], str], None]

# Shells started without root's login PATH miss the sbin directories.
_SBIN_DIRS = ("/usr/sbin", "/sbin")
_TIMEOUT_SECONDS = 30


class HostInputGuardError(RuntimeError):
    """The guard could not be asserted; guests must not start without it."""


def guard_ruleset(bridge_prefix: str = WORKSPACE_BRIDGE_PREFIX) -> str:
    """Render the nft script that atomically replaces the guard table.

    Adding, deleting and defining the table in one batch leaves exactly one
    copy of the rules, whether or not the table existed before.
    """
    table = f"inet {GUARD_TABLE}"
    return (
        f"table {table}\n"
        f"delete table {table}\n"
        f"table {table} {{\n"
        "  chain input {\n"
        "    type filter hook input priority filter; policy accept;\n"
        f'    iifname "{bridge_prefix}*" jump guest\n'
        "  }\n"
        "  chain guest {\n"
        "    ct state established,related accept\n"
        "    udp sport 68 udp dport 67 accept\n"
        "    udp dport 53 accept\n"
        "    tcp dport 53 accept\n"
        "    drop\n"
        "  }\n"
        "}\n"
    )


def find_nft(path: str | None = None) -> str:
    """Return the absolute ``nft`` executable, also searching the sbin directories.

    Without ``PATH`` the search uses the system default path, as running a
    program does; empty and relative entries (the working directory) are
    never searched (``host_program``).
    """
    search = path if path is not None else os.environ.get("PATH", os.defpath)
    try:
        return host_program("nft", search_path=os.pathsep.join([search, *_SBIN_DIRS]))
    except FileNotFoundError:
        raise HostInputGuardError("nft not found; install nftables") from None


def run_command(argv: Sequence[str], stdin: str) -> None:
    """Run ``argv`` with ``stdin`` (blocking); raise with its error output."""
    try:
        run_host_program(argv, timeout=_TIMEOUT_SECONDS, stdin=stdin)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip() or f"exit status {exc.returncode}"
        raise HostInputGuardError(f"{argv[0]} failed: {detail}") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise HostInputGuardError(f"{argv[0]} failed: {exc}") from exc


class HostInputGuard:
    """Assert the guard table on this host; every apply is idempotent."""

    def __init__(
        self,
        run: CommandRunner = run_command,
        locate: Callable[[], str] = find_nft,
    ) -> None:
        self._run = run
        self._locate = locate
        self._lock = threading.Lock()
        self._applied = False

    def apply(self) -> None:
        """Replace the guard table (blocking); raise ``HostInputGuardError``."""
        with self._lock:
            self._run([self._locate(), "-f", "-"], guard_ruleset())
            log = logger.debug if self._applied else logger.info
            self._applied = True
        log("host_input_guard_applied", table=GUARD_TABLE)


__all__ = [
    "GUARD_TABLE",
    "CommandRunner",
    "HostInputGuard",
    "HostInputGuardError",
    "find_nft",
    "guard_ruleset",
    "run_command",
]
