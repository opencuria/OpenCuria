"""Egress policy of workspace guests: one libvirt nwfilter on every guest NIC.

Guests run untrusted code and agents. They reach the internet, DNS and DHCP
on their gateway, and answer the connections the runner opens to them (SSH
and the desktop). Everything else towards this host, private, shared,
link-local, loopback, multicast and reserved IPv4 space is dropped unless an
operator allows a network explicitly (``RUNNER_WORKSPACE_ALLOWED_CIDRS``).

The rules are bridge (ebtables) rules, so they hold without ``br_netfilter``.
They are stateless: replies to the runner pass only from the guest's SSH and
desktop ports to the host's ephemeral port range, and the host input guard
(``host_input_guard``) drops what of that is not a reply. ``clean-traffic``
adds MAC, IP and ARP anti-spoofing and drops IPv6 and all other non-IPv4
traffic.
"""

from __future__ import annotations

import ipaddress
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

#: Filter referenced by every guest interface (workspaces, builds, clones).
WORKSPACE_FILTER = "opencuria-workspace"

#: Every guest network is a /30 in this pool, its gateway is a host address.
WORKSPACE_POOL = ipaddress.IPv4Network("10.100.0.0/16")

#: Name prefix of every guest network bridge; the host input guard matches it.
WORKSPACE_BRIDGE_PREFIX = "ocws-"

#: Guest-originated traffic to these networks is dropped.
BLOCKED_NETWORKS: tuple[ipaddress.IPv4Network, ...] = tuple(
    ipaddress.IPv4Network(network)
    for network in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "224.0.0.0/4",
        "240.0.0.0/4",
    )
)

#: Guest ports the runner connects to: SSH and the KasmVNC desktop.
RUNNER_GUEST_PORTS = (22, 6901)

_PORT_RANGE_FILE = Path("/proc/sys/net/ipv4/ip_local_port_range")
# ebtables runs this chain after clean-traffic's anti-spoofing (-710) and
# before its IPv4 accept (-650); "return" hands allowed frames back to it.
_CHAIN = "ipv4-egress"
_CHAIN_PRIORITY = -690


@dataclass(frozen=True)
class GuestNetwork:
    """The dedicated libvirt network of one guest and its addresses."""

    name: str
    gateway: str
    address: str


@dataclass(frozen=True)
class EgressPolicy:
    """Host facts and operator choices the filter is rendered from."""

    host_addresses: tuple[ipaddress.IPv4Address, ...]
    allowed_networks: tuple[ipaddress.IPv4Network, ...] = ()
    ephemeral_ports: tuple[int, int] = (32768, 60999)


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


def ephemeral_port_range(path: Path = _PORT_RANGE_FILE) -> tuple[int, int]:
    """Return the host's ephemeral source port range (runner connections)."""
    low, high = (int(value) for value in path.read_text().split())
    if not 1 <= low <= high <= 65535:
        raise ValueError(f"Invalid ephemeral port range: {low} {high}")
    return low, high


def host_ipv4_addresses(
    interfaces: Iterable[ipaddress.IPv4Interface],
) -> tuple[ipaddress.IPv4Address, ...]:
    """Return the distinct addresses of the host's IPv4 interfaces."""
    return tuple(sorted({interface.ip for interface in interfaces}))


def workspace_bridge_name(gateway: str) -> str:
    """Return the bridge of the guest network with this gateway.

    The index of the /30 block in the pool keeps the name unique and within
    the 15-byte interface name limit (``ocws-16383``).
    """
    address = ipaddress.IPv4Address(gateway)
    if address not in WORKSPACE_POOL:
        raise ValueError(f"Gateway outside the workspace pool: {gateway}")
    index = (int(address) - int(WORKSPACE_POOL.network_address)) // 4
    return f"{WORKSPACE_BRIDGE_PREFIX}{index}"


def _attr(value: object) -> str:
    """Return *value* as a single-quoted, escaped XML attribute value."""
    return "'" + escape(str(value), {"'": "&apos;", '"': "&quot;"}) + "'"


def _rule(action: str, priority: int, **match: object) -> str:
    attributes = " ".join(f"{key}={_attr(value)}" for key, value in match.items())
    return (
        f"  <rule action='{action}' direction='out' priority='{priority}'>\n"
        f"    <ip {attributes}/>\n"
        "  </rule>\n"
    )


def _network(network: ipaddress.IPv4Network) -> dict[str, object]:
    return {"dstipaddr": network.network_address, "dstipmask": network.prefixlen}


def workspace_filter_xml(policy: EgressPolicy, *, name: str = WORKSPACE_FILTER) -> str:
    """Render the guest egress filter (idempotent: fixed UUID per name)."""
    low, high = policy.ephemeral_ports
    rules = [
        # DHCP from the guest (Windows leases its fixed address).
        _rule("return", 100, protocol="udp", srcportstart=68, dstportstart=67),
        _rule("return", 110, protocol="udp", dstipaddr="$GATEWAY", dstportstart=53),
        _rule("return", 110, protocol="tcp", dstipaddr="$GATEWAY", dstportstart=53),
    ]
    # Replies to the runner's SSH and desktop connections. Stateless, so a
    # guest can also open connections from these ports; the host input guard
    # drops those because they are not replies.
    rules.extend(
        _rule(
            "return",
            120,
            protocol="tcp",
            dstipaddr="$GATEWAY",
            srcportstart=port,
            dstportstart=low,
            dstportend=high,
        )
        for port in RUNNER_GUEST_PORTS
    )
    rules.append(_rule("drop", 200, dstipaddr="$GATEWAY"))
    # One static rule covers every workspace gateway, including bridges that
    # appear after the filter was defined. Listing pool addresses one by one
    # would change the filter, and re-apply it to all guests, per network.
    rules.append(_rule("drop", 205, **_network(WORKSPACE_POOL)))
    rules.extend(
        _rule("drop", 210, dstipaddr=address)
        for address in policy.host_addresses
        if address not in WORKSPACE_POOL
    )
    rules.extend(_rule("return", 300, **_network(n)) for n in policy.allowed_networks)
    rules.extend(_rule("drop", 400, **_network(n)) for n in BLOCKED_NETWORKS)
    filter_uuid = uuid.uuid5(
        uuid.NAMESPACE_URL, f"https://opencuria.dev/nwfilter/{name}"
    )
    return (
        f"<filter name={_attr(name)} chain='{_CHAIN}' priority='{_CHAIN_PRIORITY}'>\n"
        f"  <uuid>{filter_uuid}</uuid>\n"
        "  <filterref filter='clean-traffic'/>\n"
        f"{''.join(rules)}"
        "</filter>\n"
    )


def interface_xml(network: GuestNetwork, *, filter_name: str = WORKSPACE_FILTER) -> str:
    """Return the guest NIC definition bound to the egress filter."""
    return (
        "    <interface type='network'>\n"
        f"      <source network={_attr(network.name)}/>\n"
        "      <model type='virtio'/>\n"
        f"      <filterref filter={_attr(filter_name)}>\n"
        f"        <parameter name='IP' value={_attr(network.address)}/>\n"
        f"        <parameter name='GATEWAY' value={_attr(network.gateway)}/>\n"
        "      </filterref>\n"
        "    </interface>\n"
    )


__all__ = [
    "BLOCKED_NETWORKS",
    "RUNNER_GUEST_PORTS",
    "WORKSPACE_BRIDGE_PREFIX",
    "WORKSPACE_FILTER",
    "WORKSPACE_POOL",
    "EgressPolicy",
    "GuestNetwork",
    "ephemeral_port_range",
    "host_ipv4_addresses",
    "interface_xml",
    "parse_allowed_networks",
    "workspace_bridge_name",
    "workspace_filter_xml",
]
