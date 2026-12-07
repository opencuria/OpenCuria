"""Per-workspace guest networks: /30 allocation, lifecycle, guest IP, egress filter."""

from __future__ import annotations

import ipaddress
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import libvirt
import pytest

from src.runtime.qemu import network as qemu_network
from src.runtime.qemu.network_filter import WORKSPACE_POOL
from src.runtime.qemu.runtime import QemuRuntime
from tests.support.qemu import (
    make_runtime,
)


@pytest.mark.parametrize(
    "failure", ["enumeration", "xml", "host", "malformed-host", "unknown-prefix"]
)
async def test_subnet_allocation_fails_closed_on_incomplete_network_observation(
    builder, monkeypatch, failure
):
    r = builder
    connection = MagicMock()
    network = MagicMock()
    network.name.return_value = "opencuria-ws-existing"
    network.XMLDesc.return_value = (
        "<network><ip address='10.100.0.1' netmask='255.255.255.252'/></network>"
    )
    connection.listAllNetworks.return_value = [network]
    connection.listAllDomains.return_value = []
    r._libvirt_conn = lambda: connection
    if failure == "enumeration":
        connection.listAllNetworks.side_effect = libvirt.libvirtError("unavailable")
    elif failure == "xml":
        network.XMLDesc.side_effect = libvirt.libvirtError("unavailable")
    elif failure == "host":
        monkeypatch.setattr(
            qemu_network,
            "run_host_program",
            MagicMock(side_effect=OSError("unavailable")),
        )
    elif failure == "malformed-host":
        monkeypatch.setattr(
            qemu_network,
            "run_host_program",
            MagicMock(return_value=SimpleNamespace(stdout="malformed")),
        )
    else:
        network.XMLDesc.return_value = "<network><ip address='10.100.0.1'/></network>"
    with pytest.raises((RuntimeError, OSError, libvirt.libvirtError)):
        await r._create_workspace_network("new")
    connection.networkDefineXML.assert_not_called()


def _host(*interfaces: str) -> list[ipaddress.IPv4Interface]:
    return [ipaddress.IPv4Interface(interface) for interface in interfaces]


@pytest.fixture
def networks(builder):
    """The builder runtime on a fixed host; removes the networks a test made."""
    builder._host_ipv4_interfaces = lambda: _host("192.168.1.10/24")
    made: list[str] = []
    yield builder, made
    connection = builder._libvirt_conn()
    for instance_id in made:
        name = builder._workspace_network_name(instance_id)
        if name in {network.name() for network in connection.listAllNetworks(0)}:
            network = connection.networkLookupByName(name)
            if network.isActive():
                network.destroy()
            network.undefine()


def _instance(made: list[str]) -> str:
    made.append(uuid.uuid4().hex[:12])
    return made[-1]


async def test_each_workspace_gets_its_own_free_slash_30(networks):
    runtime, made = networks
    connection = runtime._libvirt_conn()
    taken = runtime._get_existing_workspace_gateways()

    first = await runtime._create_workspace_network(_instance(made))
    second = await runtime._create_workspace_network(_instance(made))

    for network in (first, second):
        gateway = ipaddress.IPv4Address(network.gateway)
        assert gateway in WORKSPACE_POOL
        assert str(gateway) not in taken
        assert ipaddress.IPv4Address(network.address) == gateway + 1
        assert runtime.get_guest_ip(made[0 if network is first else 1], "ws") == (
            network.address
        )
    assert first.gateway != second.gateway
    xml = connection.networkLookupByName(first.name).XMLDesc(0)
    assert "<forward mode='nat'>" in xml
    assert "<dhcp>" not in xml
    assert connection.networkLookupByName(first.name).isActive()


async def test_dhcp_leases_exactly_the_guest_address(networks):
    runtime, made = networks

    network = await runtime._create_workspace_network(_instance(made), dhcp=True)

    xml = runtime._libvirt_conn().networkLookupByName(network.name).XMLDesc(0)
    assert f"<range start='{network.address}' end='{network.address}'" in xml


def test_blocks_used_by_workspaces_or_overlapping_host_networks_are_skipped(builder):
    builder._get_existing_workspace_gateways = lambda: {"10.100.0.1"}
    builder._get_reserved_ipv4_networks = lambda: [
        ipaddress.IPv4Network("10.100.0.4/31"),
        ipaddress.IPv4Network("10.100.0.8/29"),
    ]

    assert builder._pick_workspace_subnet() == (
        "10.100.0.17",
        "10.100.0.18",
        "255.255.255.252",
    )


def test_a_full_pool_fails_instead_of_reusing_a_subnet(builder):
    builder._get_existing_workspace_gateways = set
    builder._get_reserved_ipv4_networks = lambda: [WORKSPACE_POOL]

    with pytest.raises(RuntimeError, match="No available /30 subnet"):
        builder._pick_workspace_subnet()


def test_reserved_networks_combine_host_and_libvirt_ipv4_networks(builder):
    builder._host_ipv4_interfaces = lambda: _host("10.100.0.5/30")

    reserved = builder._get_reserved_ipv4_networks()

    assert ipaddress.IPv4Network("10.100.0.4/30") in reserved
    assert ipaddress.IPv4Network("192.168.122.0/24") in reserved


def test_host_interfaces_come_from_ip_addr_show(monkeypatch):
    output = (
        "1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever\n"
        "2: eth0    inet 10.0.0.7/20 brd 10.0.15.255 scope global eth0\n"
    )
    monkeypatch.setattr(
        qemu_network,
        "run_host_program",
        lambda argv, timeout: SimpleNamespace(stdout=output),
    )

    assert QemuRuntime._host_ipv4_interfaces() == _host("127.0.0.1/8", "10.0.0.7/20")


async def test_an_existing_domain_blocks_a_new_network(networks):
    runtime, made = networks
    instance_id = _instance(made)
    connection = runtime._libvirt_conn()
    domain = connection.defineXML(
        f"<domain type='test'><name>{runtime._domain_name(instance_id)}</name>"
        "<memory>8192</memory><os><type>hvm</type></os></domain>"
    )
    try:
        with pytest.raises(FileExistsError, match="Workspace domain already exists"):
            await runtime._create_workspace_network(instance_id)
    finally:
        domain.undefine()
    assert runtime._workspace_network_name(instance_id) not in {
        network.name() for network in connection.listAllNetworks(0)
    }


async def test_destroying_a_network_removes_it_and_tolerates_absence(networks):
    runtime, made = networks
    instance_id = _instance(made)
    network = await runtime._create_workspace_network(instance_id)

    await runtime._destroy_workspace_network(instance_id)
    await runtime._destroy_workspace_network(instance_id)

    names = {item.name() for item in runtime._libvirt_conn().listAllNetworks(0)}
    assert network.name not in names
    with pytest.raises(RuntimeError, match="Cannot determine VM IP"):
        runtime.get_guest_ip(instance_id, "ws")


def test_the_egress_filter_is_redefined_only_when_its_rules_change(tmp_path):
    runtime = make_runtime(tmp_path)
    hosts = ["192.0.2.10/24"]
    runtime._host_ipv4_interfaces = lambda: _host(*hosts)

    runtime._sync_workspace_filter()
    runtime._sync_workspace_filter()
    assert runtime.conn.nwfilterDefineXML.call_count == 1

    hosts.append("198.51.100.7/24")
    runtime._sync_workspace_filter()
    assert runtime.conn.nwfilterDefineXML.call_count == 2
    assert "198.51.100.7" in runtime.conn.nwfilterDefineXML.call_args.args[0]


async def test_no_guest_starts_without_the_host_input_guard(tmp_path):
    runtime = make_runtime(tmp_path)
    runtime._host_ipv4_interfaces = lambda: _host("192.0.2.10/24")
    runtime.guard.apply.side_effect = RuntimeError("nft unavailable")

    with pytest.raises(RuntimeError, match="nft unavailable"):
        await runtime.prepare_host()
    runtime.conn.nwfilterDefineXML.assert_called_once()
