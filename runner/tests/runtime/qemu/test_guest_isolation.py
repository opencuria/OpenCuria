"""Host-wide guest isolation: host addresses, the egress filter and the guard."""

from __future__ import annotations

import ipaddress
from types import SimpleNamespace

import pytest
from structlog.testing import capture_logs

from src.runtime.qemu import guest_isolation
from src.runtime.qemu.guest_isolation import QemuGuestIsolation
from src.runtime.qemu.network_filter import (
    WORKSPACE_FILTER,
    EgressPolicy,
    workspace_filter_xml,
)
from tests.support.qemu import make_runtime

INVALID = r"^Invalid host IPv4 interface observation$"


def _host(*interfaces: str) -> list[ipaddress.IPv4Interface]:
    return [ipaddress.IPv4Interface(interface) for interface in interfaces]


def _ip_addr_show(
    monkeypatch: pytest.MonkeyPatch, output: str
) -> list[tuple[list[str], float]]:
    """Answer ``ip addr show`` with *output*; record every call."""
    calls: list[tuple[list[str], float]] = []

    def run(argv: list[str], *, timeout: float) -> SimpleNamespace:
        calls.append((argv, timeout))
        return SimpleNamespace(stdout=output)

    monkeypatch.setattr(guest_isolation, "run_host_program", run)
    monkeypatch.setattr(guest_isolation, "host_program", lambda name: f"/sbin/{name}")
    return calls


def test_host_interfaces_come_from_ip_addr_show(monkeypatch):
    calls = _ip_addr_show(
        monkeypatch,
        "1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever\n"
        "2: eth0    inet 10.0.0.7/20 brd 10.0.15.255 scope global eth0\n"
        "3: br0 inet 192.0.2.1/24\n",
    )

    assert QemuGuestIsolation._host_ipv4_interfaces() == _host(
        "127.0.0.1/8", "10.0.0.7/20", "192.0.2.1/24"
    )
    assert calls == [(["/sbin/ip", "-o", "-f", "inet", "addr", "show"], 10)]


def test_an_unreadable_host_interface_fails_closed(monkeypatch):
    _ip_addr_show(monkeypatch, "2: eth0 inet\n")

    with pytest.raises(RuntimeError, match=INVALID):
        QemuGuestIsolation._host_ipv4_interfaces()


def test_the_egress_filter_is_redefined_only_when_its_rules_change(
    tmp_path, monkeypatch
):
    runtime = make_runtime(tmp_path)
    hosts = ["192.0.2.10/24"]
    runtime._host_ipv4_interfaces = lambda: _host(*hosts)
    monkeypatch.setattr(guest_isolation, "ephemeral_port_range", lambda: (40000, 50000))

    with capture_logs() as logs:
        runtime._sync_workspace_filter()
        runtime._sync_workspace_filter()
    define = runtime.conn.nwfilterDefineXML
    assert define.call_count == 1
    assert define.call_args.args == (
        workspace_filter_xml(
            EgressPolicy(
                host_addresses=(ipaddress.IPv4Address("192.0.2.10"),),
                allowed_networks=runtime._settings.workspace_allowed_networks,
                ephemeral_ports=(40000, 50000),
            )
        ),
    )
    assert logs == [
        {
            "event": "workspace_filter_defined",
            "log_level": "info",
            "filter": WORKSPACE_FILTER,
        }
    ]

    hosts.append("198.51.100.7/24")
    runtime._sync_workspace_filter()
    assert define.call_count == 2
    assert "198.51.100.7" in define.call_args.args[0]


def test_a_failed_definition_is_tried_again(tmp_path):
    runtime = make_runtime(tmp_path)
    runtime._host_ipv4_interfaces = lambda: _host("192.0.2.10/24")
    runtime.conn.nwfilterDefineXML.side_effect = [RuntimeError("busy"), None]

    with pytest.raises(RuntimeError, match="busy"):
        runtime._sync_workspace_filter()
    runtime._sync_workspace_filter()
    assert runtime.conn.nwfilterDefineXML.call_count == 2


async def test_no_guest_starts_without_the_host_input_guard(tmp_path):
    runtime = make_runtime(tmp_path)
    runtime._host_ipv4_interfaces = lambda: _host("192.0.2.10/24")
    runtime.guard.apply.side_effect = RuntimeError("nft unavailable")

    with pytest.raises(RuntimeError, match="nft unavailable"):
        await runtime.prepare_host()
    runtime.conn.nwfilterDefineXML.assert_called_once()
