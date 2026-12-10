"""Trust on first use: the pinned guest host key, its loading and its saving."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import asyncssh
import pytest
import structlog.testing

from src.runtime.qemu import ssh as qemu_ssh
from src.runtime.qemu import storage
from src.runtime.qemu.runtime import QemuRuntime

IP = "127.0.0.1"


@pytest.fixture
def runtime(tmp_path: Path) -> QemuRuntime:
    runtime = object.__new__(QemuRuntime)
    runtime._ssh_states = {}
    runtime._ssh_key_path = tmp_path / "key"
    runtime._ssh_user = "root"
    runtime._ssh_timeout = 1
    runtime._disk_dir = tmp_path
    runtime._host_key_cache = {}
    runtime._get_workspace_vm_ip = MagicMock(return_value=IP)
    return runtime


def server_key() -> asyncssh.SSHKey:
    return asyncssh.generate_private_key("ssh-ed25519").convert_to_public()


def connection(key: object) -> MagicMock:
    conn = MagicMock()
    conn.is_closed.return_value = False
    conn.wait_closed = AsyncMock()
    if isinstance(key, BaseException):
        conn.get_server_host_key.side_effect = key
    else:
        conn.get_server_host_key.return_value = key
    return conn


def pinned(key: asyncssh.SSHKey, ip: str = IP) -> str:
    return f"{ip} {key.export_public_key().decode().strip()}"


def trusted_keys(known_hosts: asyncssh.SSHKnownHosts | None) -> list[bytes]:
    assert known_hosts is not None
    return [key.public_data for key in known_hosts.match(IP, "", 22)[0]]


def key_file_mode(runtime: QemuRuntime) -> int:
    return stat.S_IMODE(runtime._host_key_file("vm").stat().st_mode)


async def connect_with(runtime: QemuRuntime, conn: MagicMock) -> AsyncMock:
    connect = AsyncMock(return_value=conn)
    with patch("src.runtime.qemu.ssh.asyncssh.connect", new=connect):
        assert await runtime._get_ssh("vm") is conn
    return connect


async def test_first_connect_pins_the_server_key_privately(runtime) -> None:
    key = server_key()
    # A permissive umask, so only the runtime's own mode makes the file private.
    previous = os.umask(0o022)
    try:
        with structlog.testing.capture_logs() as logs:
            connect = await connect_with(runtime, connection(key))
    finally:
        os.umask(previous)
    assert connect.await_args is not None
    assert connect.await_args.kwargs["known_hosts"] is None
    assert runtime._host_key_file("vm").read_text() == pinned(key) + "\n"
    assert key_file_mode(runtime) == 0o600
    assert runtime._host_key_cache["vm"] == pinned(key)
    assert [(e["event"], e["log_level"], e["key_type"]) for e in logs] == [
        ("vm_host_key_saved", "info", "ssh-ed25519")
    ]


async def test_a_server_without_a_host_key_pins_nothing(runtime) -> None:
    await connect_with(runtime, connection(None))
    assert not runtime._host_key_file("vm").exists()
    assert runtime._host_key_cache == {}


def test_the_stored_key_verifies_the_current_guest_address(runtime) -> None:
    key = server_key()
    # The address in the file is replaced by the guest's current one.
    runtime._host_key_file("vm").write_text(pinned(key, "10.9.9.9") + "\n")
    assert trusted_keys(runtime._load_tofu_key("vm", IP)) == [key.public_data]
    assert runtime._host_key_cache["vm"] == pinned(key, "10.9.9.9")
    runtime._host_key_file("vm").unlink()
    # Later loads use the cached entry.
    assert trusted_keys(runtime._load_tofu_key("vm", IP)) == [key.public_data]


def test_without_a_stored_key_trust_starts_on_first_use(runtime) -> None:
    assert runtime._load_tofu_key("vm", IP) is None
    runtime._host_key_file("vm").write_text("\n")
    assert runtime._load_tofu_key("vm", IP) is None


async def test_a_refused_stored_key_counts_as_none_and_is_pinned_again(
    runtime,
) -> None:
    # A truncated write that left only the address: asyncssh refuses it.
    runtime._host_key_file("vm").write_text(IP + "\n")
    with structlog.testing.capture_logs() as logs:
        assert runtime._load_tofu_key("vm", IP) is None
    assert [(e["event"], e["log_level"]) for e in logs] == [
        ("vm_host_key_invalid", "warning")
    ]
    key = server_key()
    connect = await connect_with(runtime, connection(key))
    assert connect.await_args is not None
    assert connect.await_args.kwargs["known_hosts"] is None
    # Like a first connect, the server's key replaces the refused entry ...
    assert runtime._host_key_file("vm").read_text() == pinned(key) + "\n"
    # ... so every later connect verifies it again.
    assert trusted_keys(runtime._load_tofu_key("vm", IP)) == [key.public_data]


def test_a_stored_entry_without_a_usable_key_trusts_no_server(runtime) -> None:
    runtime._host_key_file("vm").write_text(f"{IP} ssh-ed25519 AAAA\n")
    assert trusted_keys(runtime._load_tofu_key("vm", IP)) == []


def test_an_unreadable_stored_key_fails_instead_of_trusting_any_server(
    runtime,
) -> None:
    runtime._host_key_file("vm").mkdir()
    with pytest.raises(IsADirectoryError):
        runtime._load_tofu_key("vm", IP)


def test_only_a_refused_entry_counts_as_no_stored_key(runtime, monkeypatch) -> None:
    runtime._host_key_file("vm").write_text(pinned(server_key()) + "\n")
    monkeypatch.setattr(
        qemu_ssh.asyncssh,
        "import_known_hosts",
        MagicMock(side_effect=TypeError("parser bug")),
    )
    with pytest.raises(TypeError, match="parser bug"):
        runtime._load_tofu_key("vm", IP)


async def test_a_key_that_cannot_be_written_is_logged_and_kept_in_memory(
    runtime, tmp_path
) -> None:
    runtime._disk_dir = tmp_path / "missing"
    key = server_key()
    with structlog.testing.capture_logs() as logs:
        await connect_with(runtime, connection(key))
    assert [(e["event"], e["log_level"]) for e in logs] == [
        ("vm_host_key_save_failed", "warning")
    ]
    assert "No such file or directory" in logs[0]["error"]
    # This runner process still verifies the key on every reconnect.
    assert runtime._host_key_cache["vm"] == pinned(key)


async def test_a_key_that_cannot_be_exported_is_logged(runtime) -> None:
    key = MagicMock()
    key.export_public_key.side_effect = asyncssh.KeyExportError("unsupported key")
    with structlog.testing.capture_logs() as logs:
        await connect_with(runtime, connection(key))
    assert [(e["event"], e["log_level"], e["error"]) for e in logs] == [
        ("vm_host_key_save_failed", "warning", "unsupported key")
    ]
    assert runtime._host_key_cache == {}
    assert not runtime._host_key_file("vm").exists()


async def test_an_unexpected_save_failure_closes_the_unpinned_connection(
    runtime,
) -> None:
    conn = connection(AttributeError("no transport"))
    connect = AsyncMock(return_value=conn)
    with (
        patch("src.runtime.qemu.ssh.asyncssh.connect", new=connect),
        pytest.raises(AttributeError, match="no transport"),
    ):
        await runtime._get_ssh("vm")
    conn.close.assert_called_once()
    assert runtime._ssh_state("vm").connection is None
    assert runtime._host_key_cache == {}


async def test_a_failed_pin_leaves_the_previous_key_and_no_temporary_file(
    runtime, monkeypatch
) -> None:
    previous = pinned(server_key())
    key_file = runtime._host_key_file("vm")
    key_file.write_text(previous + "\n")

    def crash(*args: object) -> None:
        raise OSError("disk full during rename")

    monkeypatch.setattr(storage.os, "replace", crash)
    with structlog.testing.capture_logs() as logs:
        await runtime._save_tofu_key("vm", IP, connection(server_key()))

    assert key_file.read_text() == previous + "\n"
    assert sorted(path.name for path in key_file.parent.iterdir()) == [key_file.name]
    assert [e["event"] for e in logs] == ["vm_host_key_save_failed"]
