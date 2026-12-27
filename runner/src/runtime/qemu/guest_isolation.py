"""The host-wide isolation every guest network depends on.

The egress filter (``network_filter``) keeps guests off the host and private
networks; the host input guard (``host_input_guard``) drops what guest bridges
send to the host that is not a reply. No guest network is created before both
are asserted.
"""

from __future__ import annotations

import asyncio
import ipaddress

import structlog
from typing_extensions import override

from .host import QemuHost
from .host_commands import host_program, run_host_program
from .network_filter import (
    WORKSPACE_FILTER,
    EgressPolicy,
    ephemeral_port_range,
    host_ipv4_addresses,
    workspace_filter_xml,
)

logger = structlog.get_logger(__name__)


class QemuGuestIsolation(QemuHost):
    """Assert the guest egress filter and the host input guard (fail-closed)."""

    #: Egress filter XML this process defined last; ``None`` before the first.
    _workspace_filter_xml: str | None = None

    @staticmethod
    def _host_ipv4_interfaces() -> list[ipaddress.IPv4Interface]:
        """Return every IPv4 address of this host with its prefix (blocking)."""
        result = run_host_program(
            [host_program("ip"), "-o", "-f", "inet", "addr", "show"], timeout=10
        )
        interfaces: list[ipaddress.IPv4Interface] = []
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) < 4:
                raise RuntimeError("Invalid host IPv4 interface observation")
            interfaces.append(ipaddress.IPv4Interface(parts[3]))
        return interfaces

    def _sync_workspace_filter(self) -> None:
        """Define the guest egress filter when its rules changed (blocking).

        Runs at runner start and before every new guest network, which
        refreshes the host addresses outside the workspace pool and the
        ephemeral port range. The rules change, and libvirt re-applies them
        to every running guest, only when one of those did.
        """
        xml = workspace_filter_xml(
            EgressPolicy(
                host_addresses=host_ipv4_addresses(self._host_ipv4_interfaces()),
                allowed_networks=self._settings.workspace_allowed_networks,
                ephemeral_ports=ephemeral_port_range(),
            )
        )
        if xml == self._workspace_filter_xml:
            return
        self._libvirt_conn().nwfilterDefineXML(xml)
        self._workspace_filter_xml = xml
        logger.info("workspace_filter_defined", filter=WORKSPACE_FILTER)

    def _sync_guest_isolation(self) -> None:
        """Assert the egress filter and the host input guard (blocking).

        Raises when either cannot be asserted: no guest starts without both.
        """
        self._sync_workspace_filter()
        self._host_input_guard.apply()

    @override
    async def prepare_host(self) -> None:
        """Assert the host-wide guest isolation (runner start, fail-closed)."""
        await super().prepare_host()
        await asyncio.to_thread(self._sync_guest_isolation)
