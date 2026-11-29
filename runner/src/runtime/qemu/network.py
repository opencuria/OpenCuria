"""Per-workspace isolated /30 networks behind the guest egress filter."""

from __future__ import annotations

import asyncio
import ipaddress
import subprocess
import xml.etree.ElementTree as ET

import libvirt
import structlog

from .host import QemuHost
from .network_filter import (
    WORKSPACE_FILTER,
    EgressPolicy,
    GuestNetwork,
    ephemeral_port_range,
    host_ipv4_addresses,
    workspace_filter_xml,
)

logger = structlog.get_logger(__name__)


class QemuNetwork(QemuHost):
    """Allocate, inspect and remove the dedicated network of each guest."""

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
            root = ET.fromstring(net.XMLDesc(0))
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
            root = ET.fromstring(net.XMLDesc(0))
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
                reserved.append(ipaddress.IPv4Network(f"{address}/{prefix}", strict=False))

        return reserved

    @staticmethod
    def _host_ipv4_interfaces() -> list[ipaddress.IPv4Interface]:
        """Return every IPv4 address of this host with its prefix (blocking)."""
        result = subprocess.run(
            ["ip", "-o", "-f", "inet", "addr", "show"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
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

        The rules name this host's current addresses, so every new guest
        network refreshes them; libvirt re-applies a redefined filter to
        running guests.
        """
        xml = workspace_filter_xml(
            EgressPolicy(
                host_addresses=host_ipv4_addresses(self._host_ipv4_interfaces()),
                allowed_networks=self._settings.workspace_allowed_networks,
                ephemeral_ports=ephemeral_port_range(),
            )
        )
        if self.__dict__.get("_workspace_filter_xml") == xml:
            return
        self._libvirt_conn().nwfilterDefineXML(xml)
        self.__dict__["_workspace_filter_xml"] = xml
        logger.info("workspace_filter_defined", filter=WORKSPACE_FILTER)

    async def prepare_host(self) -> None:
        """Define the host-wide libvirt objects guests rely on (runner start)."""
        await asyncio.to_thread(self._sync_workspace_filter)

    def _pick_workspace_subnet(self) -> tuple[str, str, str]:
        """Find an unused /30 subnet in 10.100.0.0/16.

        Scans existing opencuria workspace networks and picks the first
        unused /30 block.  Within each /30::

            base      = 10.100.X.(4k)
            gateway   = 10.100.X.(4k+1)   ← host / NAT router
            vm_ip     = 10.100.X.(4k+2)   ← the guest VM
            broadcast = 10.100.X.(4k+3)

        Returns ``(gateway_ip, vm_ip, netmask)`` for the chosen block.
        """
        existing_gateways = self._get_existing_workspace_gateways()
        reserved_networks = self._get_reserved_ipv4_networks()
        for third in range(0, 256):
            for block_k in range(0, 64):  # 64 /30 blocks per /24
                gateway = f"10.100.{third}.{block_k * 4 + 1}"
                vm_ip = f"10.100.{third}.{block_k * 4 + 2}"
                candidate = ipaddress.IPv4Network(f"{gateway}/30", strict=False)
                if gateway in existing_gateways:
                    continue
                if any(candidate.overlaps(network) for network in reserved_networks):
                    continue
                return gateway, vm_ip, "255.255.255.252"
        raise RuntimeError(
            "No available /30 subnet in 10.100.0.0/16 — all 16 384 blocks in use"
        )

    async def _create_workspace_network(
        self, instance_id: str, *, dhcp: bool = False
    ) -> GuestNetwork:
        """Create a dedicated isolated /30 NAT network for this workspace.

        Each workspace gets its own libvirt network with a unique /30 subnet
        in the ``10.100.0.0/16`` range.  The network uses NAT so the VM
        can reach the internet, but VMs on different networks cannot reach
        each other because they are on separate bridge interfaces. With
        ``dhcp`` the network leases exactly the deterministic guest address,
        so a guest that configures its NIC by DHCP gets the same IP. Guest
        interfaces attach through the egress filter, synced here first.
        """

        def _create() -> tuple[str, str]:
            conn = self._libvirt_conn()
            if any(
                domain.name() == self._domain_name(instance_id)
                for domain in conn.listAllDomains(0)
            ):
                raise FileExistsError("Workspace domain already exists")
            gateway, vm_ip, netmask = self._pick_workspace_subnet()
            self._sync_workspace_filter()
            net_name = self._workspace_network_name(instance_id)
            lease = (
                f"<dhcp><range start='{vm_ip}' end='{vm_ip}'/></dhcp>" if dhcp else ""
            )
            net_xml = f"""\
<network>
  <name>{net_name}</name>
  <bridge stp='on' delay='0'/>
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
            root = ET.fromstring(net.XMLDesc(0))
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
        """Return the VM IP used by the runner desktop proxy.

        """
        del workspace_id
        return self._get_workspace_vm_ip(instance_id)
