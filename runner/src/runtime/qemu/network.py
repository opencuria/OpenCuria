"""Per-workspace isolated /30 networks behind the guest egress filter."""

from __future__ import annotations

import asyncio
import ipaddress
import xml.etree.ElementTree as ET

import libvirt
import structlog
from defusedxml.ElementTree import fromstring as parse_xml

from .host import QemuHost
from .host_commands import host_program, run_host_program
from .network_filter import (
    WORKSPACE_FILTER,
    WORKSPACE_POOL,
    EgressPolicy,
    GuestNetwork,
    ephemeral_port_range,
    host_ipv4_addresses,
    workspace_bridge_name,
    workspace_filter_xml,
)

logger = structlog.get_logger(__name__)


class QemuNetwork(QemuHost):
    """Allocate, inspect and remove the dedicated network of each guest."""

    #: Egress filter XML this process defined last; ``None`` before the first.
    _workspace_filter_xml: str | None = None

    def _workspace_network_name(self, instance_id: str) -> str:
        """Libvirt network name for this workspace's isolated network."""
        return f"opencuria-ws-{instance_id}"

    def _get_existing_workspace_gateways(self) -> set[str]:
        """Return gateway IPs of all active opencuria workspace networks."""
        conn = self._libvirt_conn()
        gateways: set[str] = set()
        for net in conn.listAllNetworks(0):
            if not net.name().startswith("opencuria-ws-"):
                continue
            root = parse_xml(net.XMLDesc(0))
            for ip_elem in root.findall("./ip"):
                addr = ip_elem.get("address")
                if addr:
                    gateways.add(addr)
        return gateways

    def _get_reserved_ipv4_networks(self) -> list[ipaddress.IPv4Network]:
        """Collect host + libvirt IPv4 networks that must not be reused.

        This prevents libvirt define/create failures when a candidate subnet
        overlaps with the host uplink (for example ``enp1s0``) or another
        existing libvirt network.
        """
        # Incomplete host or libvirt observations never prove a subnet free.
        reserved = [interface.network for interface in self._host_ipv4_interfaces()]

        for net in self._libvirt_conn().listAllNetworks(0):
            root = parse_xml(net.XMLDesc(0))
            for ip_elem in root.findall("./ip"):
                address = ip_elem.get("address")
                if not address or ip_elem.get("family") == "ipv6":
                    continue
                parsed = ipaddress.ip_address(address)
                if parsed.version != 4:
                    continue
                prefix = ip_elem.get("prefix") or ip_elem.get("netmask")
                if not prefix:
                    raise RuntimeError("Libvirt IPv4 network prefix is unknown")
                reserved.append(
                    ipaddress.IPv4Network(f"{address}/{prefix}", strict=False)
                )

        return reserved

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

    async def prepare_host(self) -> None:
        """Assert the host-wide guest isolation (runner start, fail-closed)."""
        await asyncio.to_thread(self._sync_guest_isolation)

    def _pick_workspace_subnet(self) -> tuple[str, str, str]:
        """Find the first unused /30 subnet in the workspace pool.

        Within each /30 the first host address is the gateway (host and NAT
        router) and the second the guest. Blocks used by workspace networks
        or overlapping any host or libvirt network are skipped.

        Returns ``(gateway_ip, vm_ip, netmask)`` for the chosen block.
        """
        existing_gateways = self._get_existing_workspace_gateways()
        reserved_networks = self._get_reserved_ipv4_networks()
        for block in WORKSPACE_POOL.subnets(new_prefix=30):
            gateway = str(block.network_address + 1)
            if gateway in existing_gateways:
                continue
            if any(block.overlaps(network) for network in reserved_networks):
                continue
            return gateway, str(block.network_address + 2), str(block.netmask)
        raise RuntimeError(f"No available /30 subnet in {WORKSPACE_POOL}")

    async def _create_workspace_network(
        self, instance_id: str, *, dhcp: bool = False
    ) -> GuestNetwork:
        """Create a dedicated isolated /30 NAT network for this workspace.

        Each workspace gets its own libvirt network with a unique /30 subnet
        in ``WORKSPACE_POOL``.  The network uses NAT so the VM
        can reach the internet, but VMs on different networks cannot reach
        each other because they are on separate bridge interfaces. With
        ``dhcp`` the network leases exactly the deterministic guest address,
        so a guest that configures its NIC by DHCP gets the same IP. Guest
        interfaces attach through the egress filter and the bridge is named
        for the host input guard; both are asserted here first.
        """

        def _create() -> tuple[str, str]:
            conn = self._libvirt_conn()
            if any(
                domain.name() == self._domain_name(instance_id)
                for domain in conn.listAllDomains(0)
            ):
                raise FileExistsError("Workspace domain already exists")
            gateway, vm_ip, netmask = self._pick_workspace_subnet()
            self._sync_guest_isolation()
            net_name = self._workspace_network_name(instance_id)
            bridge = workspace_bridge_name(gateway)
            lease = (
                f"<dhcp><range start='{vm_ip}' end='{vm_ip}'/></dhcp>" if dhcp else ""
            )
            net_xml = f"""\
<network>
  <name>{net_name}</name>
  <bridge name='{bridge}' stp='on' delay='0'/>
  <forward mode='nat'>
    <nat>
      <port start='1024' end='65535'/>
    </nat>
  </forward>
  <dns enable='yes' forwardPlainNames='yes'/>
  <ip address='{gateway}' netmask='{netmask}'>{lease}</ip>
</network>"""
            conn = self._libvirt_conn()
            if any(net.name() == net_name for net in conn.listAllNetworks(0)):
                raise FileExistsError(f"Workspace network already exists: {net_name}")
            net = conn.networkDefineXML(net_xml)
            net.setAutostart(1)
            net.create()
            return gateway, vm_ip

        gateway, vm_ip = await asyncio.to_thread(_create)
        network = GuestNetwork(
            name=self._workspace_network_name(instance_id),
            gateway=gateway,
            address=vm_ip,
        )
        logger.info(
            "vm_network_created",
            instance_id=instance_id,
            network=network.name,
            gateway=gateway,
            vm_ip=vm_ip,
        )
        return network

    async def _destroy_workspace_network(self, instance_id: str) -> None:
        """Stop and undefine the per-workspace libvirt network."""
        net_name = self._workspace_network_name(instance_id)

        def _destroy() -> None:
            conn = self._libvirt_conn()
            try:
                net = conn.networkLookupByName(net_name)
            except libvirt.libvirtError as exc:
                if exc.get_error_code() == libvirt.VIR_ERR_NO_NETWORK:
                    return
                raise
            if net.isActive():
                net.destroy()
            net.undefine()
            if any(net.name() == net_name for net in conn.listAllNetworks(0)):
                raise RuntimeError("Network removal could not be verified")

        await asyncio.to_thread(_destroy)
        logger.info("vm_network_destroyed", instance_id=instance_id, network=net_name)

    def _get_workspace_vm_ip(self, instance_id: str) -> str:
        """Derive the VM's IP from its dedicated libvirt network XML.

        The gateway address is stored in the network definition; the VM IP
        is always ``gateway + 1`` within the /30 block.
        """
        net_name = self._workspace_network_name(instance_id)
        conn = self._libvirt_conn()
        try:
            net = conn.networkLookupByName(net_name)
            root = parse_xml(net.XMLDesc(0))
            for ip_elem in root.findall("./ip"):
                gw = ip_elem.get("address", "")
                if gw:
                    parts = gw.split(".")
                    if len(parts) == 4:
                        vm_fourth = int(parts[3]) + 1
                        return f"{parts[0]}.{parts[1]}.{parts[2]}.{vm_fourth}"
        except (libvirt.libvirtError, ET.ParseError, ValueError):
            pass
        raise RuntimeError(
            f"Cannot determine VM IP for workspace {instance_id} "
            f"(network '{net_name}' not found or has no IP)"
        )

    def get_guest_ip(self, instance_id: str, workspace_id: str) -> str:
        """Return the VM IP used by the runner desktop proxy."""
        del workspace_id
        return self._get_workspace_vm_ip(instance_id)
