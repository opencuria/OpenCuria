"""Guests reach this host only with replies, DNS and DHCP (host input guard)."""

from __future__ import annotations

import os
import shutil
import subprocess
from fnmatch import fnmatch
from unittest.mock import MagicMock

import libvirt
import pytest
import structlog

from src.runtime.qemu import host_input_guard
from src.runtime.qemu.host_commands import host_program, run_host_program
from src.runtime.qemu.host_input_guard import (
    GUARD_TABLE,
    HostInputGuard,
    HostInputGuardError,
    find_nft,
    guard_ruleset,
    run_command,
)
from src.runtime.qemu.network_filter import (
    WORKSPACE_BRIDGE_PREFIX,
    workspace_bridge_name,
)
from tests.support.qemu import state_runtime

TABLE = f"inet {GUARD_TABLE}"
NFT = "/usr/sbin/nft"


class FakeNft:
    """``nft -f -`` over table name -> rule lines, one atomic batch per call."""

    def __init__(self, tables: dict[str, list[str]] | None = None) -> None:
        self.tables = tables or {}
        self.calls: list[list[str]] = []

    def __call__(self, argv, stdin: str) -> None:
        self.calls.append(list(argv))
        assert argv[1:] == ["-f", "-"]
        tables = {name: list(rules) for name, rules in self.tables.items()}
        body: list[str] | None = None
        depth = 0
        for line in (line.strip() for line in stdin.splitlines()):
            if body is not None:
                depth += line.endswith("{") - (line == "}")
                if depth:
                    body.append(line)
                else:
                    body = None
            elif line.startswith("delete table "):
                if tables.pop(line.removeprefix("delete table "), None) is None:
                    raise HostInputGuardError("No such file or directory")
            elif line.endswith("{"):
                # Defining an existing table appends to it, like nft.
                body = tables.setdefault(line.removeprefix("table ")[:-2], [])
                depth = 1
            else:
                tables.setdefault(line.removeprefix("table "), [])
        if body is not None:
            # nft refuses the whole batch when a block is never closed.
            raise HostInputGuardError("syntax error, unexpected end of file")
        self.tables = tables


def _chains(ruleset: str) -> dict[str, list[str]]:
    chains: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in (line.strip() for line in ruleset.splitlines()):
        if line.startswith("chain "):
            current = chains.setdefault(line.split()[1], [])
        elif line == "}":
            current = None
        elif current is not None and not line.startswith("type "):
            current.append(line)
    return chains


def _matches(conditions: list[str], packet: dict[str, object]) -> bool:
    index = 0
    while index < len(conditions):
        word = conditions[index]
        if word == "iifname":
            matched = fnmatch(str(packet["iif"]), conditions[index + 1].strip('"'))
            index += 2
        elif word == "ct":  # ct state <states>
            matched = packet["state"] in conditions[index + 2].split(",")
            index += 3
        elif word in ("tcp", "udp"):  # <protocol> sport|dport <port>
            field, port = conditions[index + 1], int(conditions[index + 2])
            matched = packet["proto"] == word and packet[field] == port
            index += 3
        else:
            raise AssertionError(f"unknown match {conditions}")
        if not matched:
            return False
    return True


def _verdict(ruleset: str, packet: dict[str, object], chain: str = "input") -> str:
    """Evaluate the guard's base chain like nft: first terminal verdict wins."""
    chains = _chains(ruleset)
    for rule in chains[chain]:
        *conditions, verdict = rule.split()
        if conditions[-1:] == ["jump"]:
            conditions, verdict = conditions[:-1], f"jump {verdict}"
        if not _matches(conditions, packet):
            continue
        if verdict.startswith("jump "):
            result = _verdict(ruleset, packet, verdict.split()[1])
            if result != "continue":
                return result
            continue
        return verdict
    return "accept" if chain == "input" else "continue"


BRIDGE = workspace_bridge_name("10.100.0.13")


@pytest.mark.parametrize(
    ("packet", "verdict"),
    [
        # Replies to the runner's SSH and desktop connections.
        ({"state": "established", "sport": 22, "dport": 51000}, "accept"),
        ({"state": "established", "sport": 6901, "dport": 40000}, "accept"),
        ({"state": "related", "proto": "icmp"}, "accept"),
        ({"proto": "udp", "dport": 53}, "accept"),
        ({"proto": "tcp", "dport": 53}, "accept"),
        ({"proto": "udp", "sport": 68, "dport": 67}, "accept"),
        # New connections to the host, also from the runner's guest ports.
        ({"sport": 6901, "dport": 45000}, "drop"),
        ({"sport": 22, "dport": 51000}, "drop"),
        ({"dport": 8000}, "drop"),
        ({"state": "invalid", "sport": 6901, "dport": 45000}, "drop"),
        ({"proto": "udp", "sport": 5353, "dport": 67}, "drop"),
        ({"proto": "udp", "dport": 123}, "drop"),
        # Other interfaces, such as an uplink inside the pool, stay untouched.
        ({"iif": "enp1s0", "dport": 22}, "accept"),
        ({"iif": "virbr0", "dport": 8000}, "accept"),
    ],
)
def test_guard_drops_new_guest_connections_to_the_host(
    packet: dict[str, object], verdict: str
) -> None:
    packet = {
        "iif": BRIDGE,
        "state": "new",
        "proto": "tcp",
        "sport": 40000,
        "dport": 45000,
        **packet,
    }
    assert _verdict(guard_ruleset(), packet) == verdict


def test_guard_matches_every_workspace_bridge_only() -> None:
    chains = _chains(guard_ruleset())
    assert chains["input"] == [f'iifname "{WORKSPACE_BRIDGE_PREFIX}*" jump guest']
    assert chains["guest"][0] == "ct state established,related accept"
    assert chains["guest"][-1] == "drop"
    hook = "type filter hook input priority filter; policy accept;"
    assert hook in guard_ruleset()


def test_apply_replaces_the_table_and_a_second_apply_adds_nothing() -> None:
    nft = FakeNft({TABLE: ["chain input {", "accept"]})  # a stale ruleset
    guard = HostInputGuard(run=nft, locate=lambda: NFT)

    guard.apply()
    first = {name: list(rules) for name, rules in nft.tables.items()}
    guard.apply()

    assert nft.tables == first
    assert list(nft.tables) == [TABLE]
    rules = nft.tables[TABLE]
    assert rules.count("drop") == 1
    assert "accept" not in rules
    assert nft.calls == [[NFT, "-f", "-"]] * 2
    fresh = FakeNft()
    HostInputGuard(run=fresh, locate=lambda: NFT).apply()
    assert fresh.tables == first


def test_guard_failures_propagate_without_partial_rules() -> None:
    def missing() -> str:
        raise HostInputGuardError("nft not found; install nftables")

    nft = FakeNft()
    with pytest.raises(HostInputGuardError, match="install nftables"):
        HostInputGuard(run=nft, locate=missing).apply()
    assert nft.calls == []

    def rejected(argv, stdin) -> None:
        raise HostInputGuardError("nft failed: Operation not permitted")

    with pytest.raises(HostInputGuardError, match="not permitted"):
        HostInputGuard(run=rejected, locate=lambda: NFT).apply()


def _executable(directory, name: str = "nft"):
    directory.mkdir(exist_ok=True)
    program = directory / name
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    return program


def test_nft_is_found_in_sbin_without_it_on_path(tmp_path, monkeypatch) -> None:
    sbin = tmp_path / "sbin"
    sbin.mkdir()
    monkeypatch.setattr(host_input_guard, "_SBIN_DIRS", (str(sbin),))
    with pytest.raises(HostInputGuardError, match=r"^nft not found; install nftables$"):
        find_nft(path=str(tmp_path))
    nft = _executable(sbin)
    assert find_nft(path=str(tmp_path)) == str(nft)


def test_nft_is_searched_on_the_given_path_then_on_path(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(host_input_guard, "_SBIN_DIRS", (str(tmp_path / "sbin"),))
    given = _executable(tmp_path / "given")
    on_path = _executable(tmp_path / "bin")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    assert find_nft(path=str(tmp_path / "given")) == str(given)
    assert find_nft() == str(on_path)


def test_without_path_nft_comes_from_the_default_path_never_the_cwd(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(host_input_guard, "_SBIN_DIRS", (str(tmp_path / "sbin"),))
    monkeypatch.setattr(os, "defpath", str(tmp_path / "bin"))
    monkeypatch.delenv("PATH")
    _executable(tmp_path / "work")
    monkeypatch.chdir(tmp_path / "work")

    with pytest.raises(HostInputGuardError, match=r"^nft not found; install nftables$"):
        find_nft()
    default = _executable(tmp_path / "bin")
    assert find_nft() == str(default)


def test_command_failures_carry_the_error_output(tmp_path) -> None:
    run_command(["sh", "-c", 'test "$(cat)" = rules'], "rules")
    with pytest.raises(HostInputGuardError, match="sh failed: boom"):
        run_command(["sh", "-c", "echo boom >&2; exit 3"], "")
    with pytest.raises(HostInputGuardError, match=r"^sh failed: exit status 3$"):
        run_command(["sh", "-c", "exit 3"], "")
    with pytest.raises(HostInputGuardError, match="failed"):
        run_command([str(tmp_path / "missing")], "")


def test_a_hanging_command_fails_after_the_timeout(monkeypatch) -> None:
    monkeypatch.setattr(host_input_guard, "_TIMEOUT_SECONDS", 0.2)

    with pytest.raises(HostInputGuardError, match=r"^sleep failed: .*timed out"):
        run_command(["sleep", "5"], "")


def test_the_first_apply_is_logged_as_info_later_ones_as_debug() -> None:
    guard = HostInputGuard(run=FakeNft(), locate=lambda: NFT)

    with structlog.testing.capture_logs() as logs:
        guard.apply()
        guard.apply()
        guard.apply()

    assert logs == [
        {"event": "host_input_guard_applied", "table": GUARD_TABLE, "log_level": level}
        for level in ("info", "debug", "debug")
    ]


async def test_runner_start_fails_closed_without_the_guard(tmp_path) -> None:
    runtime, _, _ = state_runtime(tmp_path, libvirt.VIR_DOMAIN_SHUTOFF)
    runtime._sync_workspace_filter = MagicMock()
    runtime.guard.apply.side_effect = HostInputGuardError("no nft")

    with pytest.raises(HostInputGuardError):
        await runtime.prepare_host()
    runtime._sync_workspace_filter.assert_called_once_with()


async def test_every_start_asserts_the_guard_before_booting(tmp_path) -> None:
    runtime, domain, _ = state_runtime(tmp_path, libvirt.VIR_DOMAIN_SHUTOFF)
    order: list[str] = []
    runtime.guard.apply.side_effect = lambda: order.append("guard")
    domain.create.side_effect = lambda: order.append("boot")

    await runtime.start_workspace("ws-1")
    assert order == ["guard", "boot"]


async def test_a_guest_never_boots_when_the_guard_fails(tmp_path) -> None:
    runtime, domain, _ = state_runtime(tmp_path, libvirt.VIR_DOMAIN_SHUTOFF)
    runtime.guard.apply.side_effect = HostInputGuardError("flushed")

    with pytest.raises(HostInputGuardError):
        await runtime.start_workspace("ws-1")
    domain.create.assert_not_called()


def _private_namespaces() -> bool:
    if os.geteuid() != 0 or not shutil.which("unshare"):
        return False
    try:
        run_host_program([host_program("unshare"), "--net", "true"], timeout=10)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return False
    return True


@pytest.mark.skipif(not _private_namespaces(), reason="needs root and unshare")
def test_nft_applies_the_ruleset_once_in_a_private_namespace(tmp_path) -> None:
    try:
        nft = find_nft()
    except HostInputGuardError:
        pytest.skip("needs nft")
    rules = tmp_path / "guard.nft"
    rules.write_text(guard_ruleset())
    # Only a fresh network namespace is changed, never the host's ruleset.
    result = run_host_program(
        [
            host_program("unshare"),
            "--net",
            "--",
            "sh",
            "-c",
            '"$0" -f "$1" && "$0" -f "$1" && "$0" list ruleset',
            nft,
            str(rules),
        ],
        timeout=30,
    )
    assert result.stdout.count(f"table {TABLE}") == 1
    assert result.stdout.count("ct state established,related accept") == 1
    assert result.stdout.count(f'iifname "{WORKSPACE_BRIDGE_PREFIX}*" jump guest') == 1


def test_an_empty_path_entry_never_finds_nft_in_the_working_directory(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(host_input_guard, "_SBIN_DIRS", (str(tmp_path / "sbin"),))
    _executable(tmp_path / "work")
    monkeypatch.chdir(tmp_path / "work")

    for search in ("", f"{tmp_path / 'bin'}{os.pathsep}", f".{os.pathsep}"):
        monkeypatch.setenv("PATH", search)
        with pytest.raises(HostInputGuardError, match=r"^nft not found"):
            find_nft()
    sbin = _executable(tmp_path / "sbin")
    assert find_nft() == str(sbin)
