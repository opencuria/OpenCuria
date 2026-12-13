"""Workspace guests reach the internet, never the host or private networks."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock
from xml.etree.ElementTree import Element

import pytest
from defusedxml.ElementTree import fromstring as parse_xml
from pydantic import ValidationError

from src.config import RunnerSettings, parse_allowed_networks
from src.runtime.qemu.host import DomainSpec, build_domain_xml
from src.runtime.qemu.network_filter import (
    BLOCKED_NETWORKS,
    WORKSPACE_FILTER,
    WORKSPACE_POOL,
    EgressPolicy,
    GuestNetwork,
    ephemeral_port_range,
    interface_xml,
    workspace_bridge_name,
    workspace_filter_xml,
)
from src.runtime.qemu.runtime import QemuRuntime
from tests.support.qemu import xml_attr, xml_node

GATEWAY = "10.100.3.5"
SUBNET = ("10.100.0.1", "10.100.0.2", "255.255.255.252")
NETWORK = GuestNetwork(name="opencuria-ws-1", gateway=GATEWAY, address="10.100.3.6")
POLICY = EgressPolicy(
    host_addresses=(
        ipaddress.IPv4Address("10.20.0.7"),
        ipaddress.IPv4Address("203.0.113.9"),
    ),
    allowed_networks=(ipaddress.IPv4Network("10.20.0.0/16"),),
    ephemeral_ports=(32768, 60999),
)


def _verdict(
    xml: str, dst: str, *, proto: str = "tcp", sport: int = 40000, dport: int = 443
) -> str:
    """Evaluate the guest-originated rules like ebtables: first match wins."""
    rules = sorted(
        parse_xml(xml).findall("rule"),
        key=lambda rule: int(rule.get("priority", "0")),
    )
    for rule in rules:
        assert rule.get("direction") == "out"
        match = xml_node(rule, "ip").attrib
        if "dstipaddr" in match:
            address = match["dstipaddr"].replace("$GATEWAY", GATEWAY)
            network = ipaddress.IPv4Network(f"{address}/{match.get('dstipmask', 32)}")
            if ipaddress.IPv4Address(dst) not in network:
                continue
        if "protocol" in match and match["protocol"] != proto:
            continue
        if "srcportstart" in match and sport != int(match["srcportstart"]):
            continue
        low = int(match.get("dstportstart", 0))
        high = int(match.get("dstportend", low or 65535))
        if not low <= dport <= high:
            continue
        return rule.get("action", "")
    return "accept"


@pytest.mark.parametrize(
    ("dst", "packet", "verdict"),
    [
        ("93.184.216.34", {}, "accept"),
        ("1.1.1.1", {"proto": "udp", "dport": 53}, "accept"),
        (GATEWAY, {"proto": "udp", "dport": 53}, "return"),
        (GATEWAY, {"proto": "tcp", "dport": 53}, "return"),
        ("255.255.255.255", {"proto": "udp", "sport": 68, "dport": 67}, "return"),
        (GATEWAY, {"sport": 22, "dport": 51000}, "return"),
        (GATEWAY, {"sport": 6901, "dport": 40000}, "return"),
        ("10.20.4.4", {}, "return"),
        # Attacks: metadata, host services, private ranges, spoofed replies.
        ("169.254.169.254", {"dport": 80}, "drop"),
        (GATEWAY, {"dport": 8000}, "drop"),
        (GATEWAY, {"sport": 22, "dport": 6379}, "drop"),
        (GATEWAY, {"proto": "udp", "sport": 22, "dport": 40000}, "drop"),
        ("10.20.0.7", {"dport": 22}, "drop"),
        ("203.0.113.9", {"dport": 443}, "drop"),
        ("172.18.0.3", {"dport": 6379}, "drop"),
        ("192.168.1.1", {}, "drop"),
        ("10.100.3.10", {"dport": 22}, "drop"),
        ("100.64.1.1", {}, "drop"),
        ("127.0.0.1", {}, "drop"),
        ("224.0.0.251", {"proto": "udp", "dport": 5353}, "drop"),
        ("255.255.255.255", {"proto": "udp", "dport": 9}, "drop"),
        # DHCP is UDP from the client port to the server port only.
        ("255.255.255.255", {"proto": "tcp", "sport": 68, "dport": 67}, "drop"),
        ("255.255.255.255", {"proto": "udp", "sport": 9999, "dport": 67}, "drop"),
        ("255.255.255.255", {"proto": "udp", "sport": 68, "dport": 9}, "drop"),
        # DNS and the runner's replies go to the gateway only, replies only
        # from the guest ports the runner connects to.
        ("10.20.0.7", {"proto": "tcp", "dport": 53}, "drop"),
        ("192.168.1.1", {"proto": "tcp", "dport": 53}, "drop"),
        ("192.168.1.1", {"sport": 22, "dport": 51000}, "drop"),
        (GATEWAY, {"sport": 40000, "dport": 51000}, "drop"),
    ],
)
def test_guest_egress_verdicts(dst: str, packet: dict[str, Any], verdict: str) -> None:
    assert _verdict(workspace_filter_xml(POLICY), dst, **packet) == verdict


@pytest.mark.parametrize(
    ("dst", "packet", "verdict"),
    [
        # The newest bridge is not among the observed host addresses yet.
        ("10.100.0.9", {"dport": 8000}, "drop"),
        ("10.100.0.5", {"dport": 22}, "drop"),
        ("10.100.255.254", {"proto": "udp", "dport": 53}, "drop"),
        (GATEWAY, {"proto": "udp", "dport": 53}, "return"),
        (GATEWAY, {"sport": 22, "dport": 51000}, "return"),
        ("10.20.0.7", {}, "drop"),
        ("10.20.4.4", {}, "return"),
    ],
)
def test_a_wide_allowed_network_never_opens_the_workspace_pool(
    dst: str, packet: dict[str, Any], verdict: str
) -> None:
    policy = EgressPolicy(
        host_addresses=(
            ipaddress.IPv4Address("10.20.0.7"),
            ipaddress.IPv4Address("10.100.0.5"),
        ),
        allowed_networks=parse_allowed_networks("10.0.0.0/8"),
    )
    assert _verdict(workspace_filter_xml(policy), dst, **packet) == verdict


def test_workspace_bridges_leave_the_filter_unchanged() -> None:
    def xml(*addresses: str) -> str:
        return workspace_filter_xml(
            EgressPolicy(
                host_addresses=tuple(map(ipaddress.IPv4Address, addresses)),
                allowed_networks=POLICY.allowed_networks,
            )
        )

    assert xml("10.20.0.7", "10.100.0.1", "10.100.7.9") == xml("10.20.0.7")
    assert xml("10.20.0.7") != xml("10.20.0.8")


#: libvirt refuses to redefine a filter under another UUID, so it never changes.
FILTER_UUID = "e7e4e276-3d5f-55a5-937f-bcc1eb2f0d89"


def _texts(root: Element) -> list[str]:
    """Return the non-blank text of every element but ``uuid``, tails included."""
    return [
        text.strip()
        for element in root.iter()
        for text in (
            (element.tail,) if element.tag == "uuid" else (element.text, element.tail)
        )
        if text and text.strip()
    ]


def test_filter_builds_on_clean_traffic_with_a_stable_identity() -> None:
    root = parse_xml(workspace_filter_xml(POLICY))
    assert root.findtext("uuid") == FILTER_UUID
    assert parse_xml(workspace_filter_xml(POLICY, name="other")).findtext("uuid") != (
        FILTER_UUID
    )
    assert _texts(root) == []
    assert root.get("name") == WORKSPACE_FILTER
    assert (root.get("chain"), root.get("priority")) == ("ipv4-egress", "-690")
    assert [ref.get("filter") for ref in root.findall("filterref")] == ["clean-traffic"]
    other = workspace_filter_xml(EgressPolicy(host_addresses=()))
    assert parse_xml(other).findtext("uuid") == root.findtext("uuid")
    assert {rule.get("action") for rule in root.findall("rule")} == {"return", "drop"}
    blocked = {
        (xml_node(rule, "ip").get("dstipaddr"), xml_node(rule, "ip").get("dstipmask"))
        for rule in root.findall("rule[@action='drop']")
    }
    for network in BLOCKED_NETWORKS:
        assert (str(network.network_address), str(network.prefixlen)) in blocked


def test_rules_that_match_ports_name_their_protocol() -> None:
    """ebtables matches ports only together with the TCP or UDP protocol."""
    root = parse_xml(workspace_filter_xml(POLICY))
    ports = ("srcportstart", "dstportstart", "dstportend")
    port_rules = [
        xml_node(rule, "ip").attrib
        for rule in root.findall("rule")
        if any(port in xml_node(rule, "ip").attrib for port in ports)
    ]

    assert len(port_rules) == 5
    assert all(match.get("protocol") in {"tcp", "udp"} for match in port_rules)


def test_guest_interface_references_the_filter_with_its_addresses() -> None:
    root = parse_xml(
        build_domain_xml(
            DomainSpec(
                name="opencuria-workspace-1",
                vcpus=1,
                memory_mb=512,
                disk_path="/d.qcow2",
                cloud_init_iso="/s.iso",
                network=NETWORK,
            )
        )
    )
    interface = xml_node(root, "./devices/interface")
    assert xml_attr(interface, "source", "network") == NETWORK.name
    ref = xml_node(interface, "filterref")
    assert ref.get("filter") == WORKSPACE_FILTER
    params = {p.get("name"): p.get("value") for p in ref.findall("parameter")}
    assert params == {"IP": NETWORK.address, "GATEWAY": NETWORK.gateway}
    assert xml_attr(interface, "model", "type") == "virtio"
    assert _texts(parse_xml(interface_xml(NETWORK))) == []
    for name in ("a'b", 'a"b', "a'\"<&>b"):
        hostile = interface_xml(GuestNetwork(name, "1.1.1.1", "2.2.2.2"))
        assert xml_attr(parse_xml(hostile), "source", "network") == name


def test_allowed_networks_are_ipv4_cidrs_only() -> None:
    assert parse_allowed_networks(" 10.1.0.0/16, 192.168.5.7 ,,10.1.0.0/16") == (
        ipaddress.IPv4Network("10.1.0.0/16"),
        ipaddress.IPv4Network("192.168.5.7/32"),
    )
    for value in ("fd00::/8", "10.1.0.0/33", "mirror.lan"):
        with pytest.raises(
            ValueError,
            match=r"does not appear to be an IPv4 or IPv6 network|Only IPv4 networks",
        ):
            parse_allowed_networks(value)
    with pytest.raises(ValidationError):
        RunnerSettings(workspace_allowed_cidrs="10.0.0.0/8,nope")
    settings = RunnerSettings(workspace_allowed_cidrs="10.9.0.0/24")
    assert settings.workspace_allowed_networks == (
        ipaddress.IPv4Network("10.9.0.0/24"),
    )


def test_ephemeral_port_range_is_read_from_the_host(tmp_path) -> None:
    path = tmp_path / "range"
    path.write_text("1024\t2048\n")
    assert ephemeral_port_range(path) == (1024, 2048)
    for valid in ((1, 65535), (5000, 5000)):
        path.write_text(f"{valid[0]} {valid[1]}\n")
        assert ephemeral_port_range(path) == valid
    for low, high in ((4000, 100), (0, 100), (1, 65536)):
        path.write_text(f"{low} {high}\n")
        with pytest.raises(
            ValueError, match=f"^Invalid ephemeral port range: {low} {high}$"
        ):
            ephemeral_port_range(path)


@dataclass
class _Host:
    """A runtime with mocked libvirt and host firewall guard."""

    runtime: QemuRuntime
    conn: MagicMock
    guard: MagicMock


def _runtime(addresses: list[str]) -> _Host:
    runtime = object.__new__(QemuRuntime)
    runtime._settings = RunnerSettings.model_validate(
        {"workspace_allowed_cidrs": "10.9.0.0/24"}
    )
    host = _Host(runtime, MagicMock(), MagicMock())
    runtime._libvirt_conn = lambda: host.conn
    runtime._host_input_guard = host.guard
    runtime._host_ipv4_interfaces = lambda: [
        ipaddress.IPv4Interface(address) for address in addresses
    ]
    return host


def test_filter_is_defined_once_and_again_when_host_addresses_change() -> None:
    host = _runtime(["10.0.0.6/24", "127.0.0.1/8", "10.100.0.1/30"])
    runtime = host.runtime
    runtime._sync_workspace_filter()
    runtime._host_ipv4_interfaces = lambda: [
        ipaddress.IPv4Interface(address)
        for address in ("10.0.0.6/24", "127.0.0.1/8", "10.100.0.1/30", "10.100.0.5/30")
    ]
    runtime._sync_workspace_filter()  # a new workspace bridge changes nothing
    define = host.conn.nwfilterDefineXML
    assert define.call_count == 1
    xml = define.call_args.args[0]
    assert "dstipaddr='10.0.0.6'" in xml
    assert "dstipaddr='10.9.0.0'" in xml
    assert f"dstipaddr='{WORKSPACE_POOL.network_address}'" in xml
    assert "dstipaddr='10.100.0.1'" not in xml

    runtime._host_ipv4_interfaces = lambda: [ipaddress.IPv4Interface("10.0.0.8/24")]
    runtime._sync_workspace_filter()
    assert define.call_count == 2
    assert "dstipaddr='10.0.0.8'" in define.call_args.args[0]


def test_guest_subnets_come_from_the_filtered_pool() -> None:
    host = _runtime(["10.100.0.5/30", "192.0.2.10/24"])
    runtime = host.runtime
    existing = MagicMock()
    existing.name.return_value = "opencuria-ws-old"
    existing.XMLDesc.return_value = (
        "<network><ip address='10.100.0.1' netmask='255.255.255.252'/></network>"
    )
    host.conn.listAllNetworks.return_value = [existing]

    gateway, vm_ip, netmask = runtime._pick_workspace_subnet()

    assert (gateway, vm_ip, netmask) == ("10.100.0.9", "10.100.0.10", "255.255.255.252")
    assert ipaddress.IPv4Network(f"{gateway}/{netmask}", strict=False).subnet_of(
        WORKSPACE_POOL
    )


async def test_new_guest_networks_sync_the_filter_before_defining(monkeypatch) -> None:
    host = _runtime(["192.0.2.10/24"])
    runtime, conn = host.runtime, host.conn
    conn.listAllDomains.return_value = []
    conn.listAllNetworks.return_value = []
    runtime._pick_workspace_subnet = lambda: SUBNET
    order: list[str] = []
    conn.nwfilterDefineXML.side_effect = lambda xml: order.append("filter")
    host.guard.apply.side_effect = lambda: order.append("guard")
    conn.networkDefineXML.side_effect = lambda xml: (
        order.append("network") or MagicMock()
    )

    network = await runtime._create_workspace_network("ws-1")

    assert network == GuestNetwork("opencuria-ws-ws-1", "10.100.0.1", "10.100.0.2")
    assert order == ["filter", "guard", "network"]
    xml = conn.networkDefineXML.call_args.args[0]
    assert "<bridge name='ocws-0' stp='on' delay='0'/>" in xml
    await runtime.prepare_host()
    # Unchanged filter rules are not redefined; the guard is re-asserted.
    assert order == ["filter", "guard", "network", "guard"]


async def test_failed_filter_definition_creates_no_network() -> None:
    host = _runtime(["192.0.2.10/24"])
    runtime, conn = host.runtime, host.conn
    conn.listAllDomains.return_value = []
    runtime._pick_workspace_subnet = lambda: SUBNET
    conn.nwfilterDefineXML.side_effect = RuntimeError("nwfilter driver unavailable")

    with pytest.raises(RuntimeError, match="nwfilter"):
        await runtime._create_workspace_network("ws-1")
    conn.networkDefineXML.assert_not_called()


def test_bridges_are_named_by_their_block_within_the_interface_limit() -> None:
    assert workspace_bridge_name("10.100.0.1") == "ocws-0"
    assert workspace_bridge_name(GATEWAY) == "ocws-193"
    last = workspace_bridge_name(str(WORKSPACE_POOL.broadcast_address - 2))
    assert last == "ocws-16383"
    assert len(last) <= 15
    with pytest.raises(ValueError, match="Gateway outside the workspace pool"):
        workspace_bridge_name("192.168.122.1")
