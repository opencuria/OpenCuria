"""Guest OS strategies: Linux keeps its definitions, Windows adds firmware/devices."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import libvirt
import pytest
from defusedxml.ElementTree import fromstring as parse_xml

from src.runtime.diagnostics import (
    GENERALIZE_FAILED,
    IMAGE_INVALID,
    OperationError,
    OperationRejectedError,
)
from src.runtime.guest_paths import guest_temp_path
from src.runtime.qemu.guest_os import (
    LINUX,
    METADATA_NS,
    WINDOWS,
    GuestBootstrapError,
    SeedSpec,
    guest_for,
    guest_for_distro,
    validate_guest_os,
)
from src.runtime.qemu.host import (
    DomainSpec,
    build_domain_xml,
    start_with_fresh_nvram,
)
from src.runtime.qemu.lifecycle import GuestLaunch
from src.runtime.qemu.network_filter import GuestNetwork
from src.runtime.qemu.runtime import QemuRuntime
from src.runtime.qemu.windows_install import serial_lines
from tests.support.qemu import bare_runtime, host_tools, xml_attr, xml_node

_NS = f"{{{METADATA_NS}}}"


NET0 = GuestNetwork(name="net0", gateway="10.0.0.1", address="10.0.0.2")


def _xml(
    guest=None,
    network: GuestNetwork | None = NET0,
    vcpus: int = 4,
    vdagent: bool = True,
) -> ET.Element:
    return parse_xml(
        build_domain_xml(
            DomainSpec(
                name="opencuria-workspace-ws",
                vcpus=vcpus,
                memory_mb=4096,
                disk_path="/disks/ws.qcow2",
                cloud_init_iso="/disks/ws-cloud-init.iso",
                network=network,
                guest=guest,
                serial_log="/disks/ws-serial.log",
                vdagent=vdagent,
            )
        )
    )


def test_linux_definition_is_unchanged_by_the_strategy() -> None:
    plain = build_domain_xml(
        DomainSpec(
            name="opencuria-workspace-ws",
            vcpus=2,
            memory_mb=2048,
            disk_path="/d.qcow2",
            cloud_init_iso="/s.iso",
            network=NET0,
        )
    )
    assert plain == build_domain_xml(
        DomainSpec(
            name="opencuria-workspace-ws",
            vcpus=2,
            memory_mb=2048,
            disk_path="/d.qcow2",
            cloud_init_iso="/s.iso",
            network=NET0,
            guest=guest_for(LINUX),
            serial_log="/ignored.log",
        )
    )
    root = parse_xml(plain)
    assert root.find("./os/firmware") is None
    assert root.find(f"./metadata/{_NS}workspace/{_NS}guest-os") is None
    assert root.find("./devices/graphics") is None


def test_windows_definition_meets_windows_11_requirements() -> None:
    root = _xml(guest_for(WINDOWS), vcpus=6)

    os_node = xml_node(root, "./os")
    assert os_node.get("firmware") == "efi"
    features = {
        f.get("name"): f.get("enabled") for f in os_node.findall("./firmware/feature")
    }
    assert features == {"secure-boot": "yes", "enrolled-keys": "yes"}
    assert xml_attr(root, "./features/smm", "state") == "on"
    assert xml_attr(root, "./features/hyperv/synic", "state") == "on"
    topology = xml_node(root, "./cpu/topology")
    assert topology.attrib == {
        "sockets": "1",
        "dies": "1",
        "cores": "6",
        "threads": "1",
    }
    assert xml_node(root, "./devices/tpm/backend").attrib == {
        "type": "emulator",
        "version": "2.0",
    }
    graphics = xml_node(root, "./devices/graphics")
    assert graphics.get("type") == "vnc"
    # No TCP listener: the runner reaches the display through libvirt only.
    assert xml_attr(graphics, "./listen", "type") == "none"
    assert xml_node(root, "./devices/input").attrib == {"type": "tablet", "bus": "usb"}
    assert (
        xml_attr(root, "./devices/channel[@type='qemu-vdagent']/target", "name")
        == "com.redhat.spice.0"
    )
    assert xml_attr(root, "./devices/serial/log", "file") == "/disks/ws-serial.log"
    # Memory usage comes from the balloon service, not the QEMU process size.
    assert xml_attr(root, "./devices/memballoon/stats", "period") == "10"
    assert xml_attr(root, "./devices/memballoon", "freePageReporting") == "on"
    assert root.findtext(f"./metadata/{_NS}workspace/{_NS}guest-os") == WINDOWS
    assert root.findtext(f"./metadata/{_NS}workspace/{_NS}workspace-id") == "ws"


def test_windows_definition_omits_vdagent_where_libvirt_lacks_it() -> None:
    with_agent = _xml(guest_for(WINDOWS))
    root = _xml(guest_for(WINDOWS), vdagent=False)

    assert root.find("./devices/channel[@type='qemu-vdagent']") is None
    # Everything else stays: pointer, display, TPM and Secure Boot.
    xml_node(with_agent, "./devices").remove(
        xml_node(with_agent, "./devices/channel[@type='qemu-vdagent']")
    )
    assert ET.tostring(root) == ET.tostring(with_agent)


@pytest.mark.parametrize(
    ("version", "resets"), [(8_000_000, False), (8_001_000, True), (10_000_000, True)]
)
def test_new_domains_reset_nvram_where_libvirt_supports_it(
    monkeypatch: pytest.MonkeyPatch, version: int, resets: bool
) -> None:
    monkeypatch.setattr(libvirt, "VIR_DOMAIN_START_RESET_NVRAM", 16, raising=False)
    conn, domain = MagicMock(), MagicMock()
    conn.getLibVersion.return_value = version

    start_with_fresh_nvram(conn, domain)

    if resets:
        domain.createWithFlags.assert_called_once_with(16)
        domain.create.assert_not_called()
    else:
        domain.create.assert_called_once_with()
        domain.createWithFlags.assert_not_called()


def test_bindings_without_the_reset_flag_start_domains_plainly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(libvirt, "VIR_DOMAIN_START_RESET_NVRAM", raising=False)
    conn, domain = MagicMock(), MagicMock()
    conn.getLibVersion.return_value = 10_000_000

    start_with_fresh_nvram(conn, domain)

    domain.create.assert_called_once_with()
    domain.createWithFlags.assert_not_called()


@pytest.mark.parametrize(
    ("version", "vdagent", "resets"),
    [(8_000_000, False, False), (8_001_000, False, True), (8_004_000, True, True)],
)
async def test_windows_guests_follow_the_host_libvirt(
    tmp_path, monkeypatch: pytest.MonkeyPatch, version: int, vdagent: bool, resets: bool
) -> None:
    monkeypatch.setattr(libvirt, "VIR_DOMAIN_START_RESET_NVRAM", 16, raising=False)
    runtime = bare_runtime(tmp_path)
    conn = MagicMock()
    conn.getLibVersion.return_value = version
    runtime._libvirt_conn = MagicMock(return_value=conn)
    runtime._create_workspace_network = AsyncMock(return_value=NET0)
    runtime._create_cloud_init_iso = AsyncMock(return_value=tmp_path / "seed.iso")

    await runtime._define_and_start_guest(
        "ws",
        GuestLaunch(guest_for(WINDOWS), tmp_path / "ws.qcow2", vcpus=2, memory_mb=4096),
    )

    root = parse_xml(conn.defineXML.call_args.args[0])
    channel = root.find("./devices/channel[@type='qemu-vdagent']")
    assert (channel is not None) is vdagent
    assert xml_attr(root, "./devices/tpm/backend", "type") == "emulator"
    domain = conn.defineXML.return_value
    assert domain.createWithFlags.called is resets
    assert domain.create.called is not resets


def test_guests_without_network_have_no_interface() -> None:
    assert _xml(guest_for(WINDOWS), network=None).find("./devices/interface") is None
    source = xml_node(_xml(network=NET0), "./devices/interface/source")
    assert source.get("network") == "net0"


def test_seed_files_follow_the_guest() -> None:
    spec = SeedSpec(
        bootstrap_id="id-1",
        public_key="ssh-ed25519 KEY",
        vm_ip="10.0.0.2",
        gateway="10.0.0.1",
    )
    linux = guest_for(LINUX).seed_files(spec)
    assert set(linux) == {"user-data", "meta-data", "network-config"}
    assert "instance-id: id-1" in linux["meta-data"]
    assert "ssh-ed25519 KEY" in linux["user-data"]

    windows = guest_for(WINDOWS).seed_files(
        SeedSpec(bootstrap_id="id-2", public_key="ssh-ed25519 KEY", action="generalize")
    )
    assert set(windows) == {"meta-data", "opencuria.json"}
    assert "instance-id: id-2" in windows["meta-data"]
    assert json.loads(windows["opencuria.json"]) == {
        "ssh_authorized_keys": ["ssh-ed25519 KEY"],
        "action": "generalize",
    }


def test_windows_first_boot_state() -> None:
    windows = guest_for(WINDOWS)
    assert windows.first_boot_state(0, "") == "pending"
    assert windows.first_boot_state(None, "") == "pending"
    assert windows.first_boot_state(0, '{"status": "starting"}') == "pending"
    assert windows.first_boot_state(0, '{"status": "ready"}') == "done"
    with pytest.raises(GuestBootstrapError):
        windows.first_boot_state(0, '{"status": "failed", "detail": "x"}')
    with pytest.raises(ValueError, match="Expected bootstrap status object"):
        windows.first_boot_state(0, "[]")


def test_linux_first_boot_state_keeps_cloud_init_semantics() -> None:
    linux = guest_for(LINUX)
    assert linux.first_boot_state(0, '{"status": "done"}') == "done"
    assert linux.first_boot_state(2, '{"status": "done"}') == "degraded"
    assert linux.first_boot_state(0, '{"status": "running"}') == "pending"
    with pytest.raises(GuestBootstrapError):
        linux.first_boot_state(None, '{"status": "done"}')


def test_guest_selection() -> None:
    assert guest_for(None).name == LINUX
    assert guest_for("unknown").name == LINUX
    assert guest_for_distro("ubuntu:24.04").name == LINUX
    assert guest_for_distro(" Windows:11-Enterprise ").name == WINDOWS
    assert validate_guest_os(None) == LINUX
    with pytest.raises(ValueError, match="Unknown guest OS"):
        validate_guest_os("macos")
    windows = guest_for(WINDOWS)
    assert windows.dhcp
    assert windows.compress_publication
    assert windows.generalize_on_publish
    assert "powershell.exe" in windows.build_script().command
    assert guest_for(LINUX).build_script().command == (
        "sudo -E bash /tmp/opencuria-image-build.sh"
    )


def _manifest(image: Path, **fields) -> None:
    image.write_bytes(b"qcow2")
    image.with_suffix(".manifest.json").write_text(json.dumps(fields))


def test_image_guest_comes_from_the_manifest(tmp_path) -> None:
    runtime = bare_runtime(tmp_path)
    linux, windows, broken = (tmp_path / f"{n}.qcow2" for n in ("l", "w", "b"))
    _manifest(linux)
    _manifest(windows, guest_os="windows")
    _manifest(broken, guest_os="macos")

    assert runtime._image_guest(linux).name == LINUX
    assert runtime._image_guest(tmp_path / "unpublished.qcow2").name == LINUX
    assert runtime._image_guest(windows, "windows").name == WINDOWS
    with pytest.raises(OperationRejectedError) as mismatch:
        runtime._image_guest(windows, "linux")
    assert mismatch.value.code == IMAGE_INVALID
    with pytest.raises(OperationRejectedError):
        runtime._image_guest(broken)


async def test_guest_is_read_from_domain_metadata_and_cached(tmp_path) -> None:
    runtime = bare_runtime(tmp_path)
    domain = MagicMock()
    domain.XMLDesc.return_value = ET.tostring(
        _xml(guest_for(WINDOWS)), encoding="unicode"
    )
    runtime._get_domain = MagicMock(return_value=domain)

    assert (await runtime._resolve_guest("ws")).name == WINDOWS
    assert (await runtime._resolve_guest("ws")).name == WINDOWS
    runtime._get_domain.assert_called_once_with("ws")


async def test_unreadable_domains_are_linux_but_not_cached(tmp_path) -> None:
    runtime = bare_runtime(tmp_path)
    runtime._get_domain = MagicMock(side_effect=RuntimeError("libvirt down"))
    assert (await runtime._resolve_guest("ws")).name == LINUX
    assert "ws" not in runtime._guest_cache
    plain = MagicMock()
    plain.XMLDesc.return_value = ET.tostring(_xml(), encoding="unicode")
    runtime._get_domain = MagicMock(return_value=plain)
    assert (await runtime._resolve_guest("ws")).name == LINUX
    assert runtime._guest_cache["ws"] == LINUX


def _shutoff_domain() -> MagicMock:
    domain = MagicMock()
    domain.state.return_value = (libvirt.VIR_DOMAIN_SHUTOFF, 0)
    return domain


async def test_generalize_result_comes_from_the_serial_log(tmp_path) -> None:
    runtime = bare_runtime(tmp_path)
    runtime._get_domain = MagicMock(return_value=_shutoff_domain())
    log = runtime._serial_log_path("copy")

    log.write_text(
        "boot noise\r\nopencuria-bootstrap: generalizing\r\nOPENCURIA_GENERALIZE_OK\r\n"
    )
    await runtime._await_generalized("copy")

    log.write_text("OPENCURIA_GENERALIZE_FAILED sysprep failed (0x8007): appx\r\n")
    with pytest.raises(OperationError) as failed:
        await runtime._await_generalized("copy")
    assert failed.value.code == GENERALIZE_FAILED
    assert "appx" in str(failed.value)

    log.write_text("")
    with pytest.raises(OperationError, match="no result reported"):
        await runtime._await_generalized("copy")


async def test_generalize_wait_is_bounded(tmp_path) -> None:
    runtime = bare_runtime(tmp_path)
    runtime._settings.qemu_generalize_timeout = 0.01
    domain = MagicMock()
    domain.state.return_value = (libvirt.VIR_DOMAIN_RUNNING, 0)
    runtime._get_domain = MagicMock(return_value=domain)
    with pytest.raises(OperationError) as timeout:
        await runtime._await_generalized("copy")
    assert timeout.value.code == GENERALIZE_FAILED
    domain.destroy.assert_called_once()


def test_serial_lines_strip_control_characters(tmp_path) -> None:
    log = tmp_path / "serial.log"
    log.write_bytes(
        b"\x1b[2Jopencuria-setup: installing MSYS2\r\n"
        b"noise\r\nopencuria-setup: done\r\n"
    )
    assert serial_lines(log, "opencuria-setup: ") == [
        "installing MSYS2",
        "done",
    ]
    assert serial_lines(tmp_path / "missing.log", "") == []


async def test_reconfigure_keeps_the_cpu_topology_in_sync(
    tmp_path, monkeypatch
) -> None:
    from src.runtime.qemu import lifecycle

    runtime = object.__new__(QemuRuntime)
    runtime._libvirt_conn = MagicMock()
    domain = runtime._libvirt_conn.return_value.lookupByName.return_value
    domain.state.return_value = (libvirt.VIR_DOMAIN_SHUTOFF, 0)
    domain.XMLDesc.return_value = ET.tostring(
        _xml(guest_for(WINDOWS), vcpus=2), encoding="unicode"
    )
    process = SimpleNamespace(
        returncode=0,
        communicate=AsyncMock(return_value=(b'{"virtual-size": 68719476736}', b"")),
    )
    monkeypatch.setenv("PATH", host_tools(tmp_path, "qemu-img"))
    monkeypatch.setattr(
        lifecycle.asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )

    await runtime._reconfigure_workspace(
        "ws", qemu_vcpus=6, qemu_memory_mb=8192, qemu_disk_size_gb=64
    )

    root = parse_xml(runtime._libvirt_conn.return_value.defineXML.call_args.args[0])
    assert xml_node(root, "./vcpu").text == "6"
    assert xml_node(root, "./cpu/topology").attrib == {
        "sockets": "1",
        "dies": "1",
        "cores": "6",
        "threads": "1",
    }
    # Firmware, TPM and the display survive a resource change.
    assert xml_attr(root, "./os", "firmware") == "efi"
    assert root.find("./devices/tpm") is not None
    assert xml_attr(root, "./devices/graphics/listen", "type") == "none"


def _upload_ssh():
    """An SSH connection whose processes record their command and stdin."""
    calls = []

    def create_process(command, **kwargs):
        process = MagicMock()
        process.exit_status = 0
        process.wait_closed = AsyncMock()
        written = bytearray()
        process.stdin.write.side_effect = written.extend
        calls.append((command, written))
        return process

    ssh = MagicMock()
    ssh.create_process = AsyncMock(side_effect=create_process)
    return ssh, calls


def _decoded(wrapped: str) -> str:
    import base64

    prefix, rest = wrapped.split("printf %s ", 1)
    assert prefix == "/bin/bash <("
    assert rest.endswith("|base64 -d)")
    return base64.b64decode(rest[: -len("|base64 -d)")]).decode()


async def test_windows_commands_travel_as_base64_with_gnu_tools_first(tmp_path) -> None:
    runtime = bare_runtime(tmp_path)
    runtime._guest_cache["ws"] = WINDOWS
    wrapped = await runtime._guest_command("ws", "find /workspace -name '*.py' \"x\"")
    assert set(wrapped) <= set("/bin/bash <(printf%s|64-d)") | set(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/="
    )
    assert _decoded(wrapped) == (
        'export PATH="/usr/local/bin:/usr/bin:/bin:$PATH"\n'
        "find /workspace -name '*.py' \"x\"\n"
    )
    runtime._guest_cache["linux-ws"] = LINUX
    assert await runtime._guest_command("linux-ws", "find /x") == "find /x"


async def test_oversized_windows_commands_are_uploaded_first(tmp_path) -> None:
    runtime = bare_runtime(tmp_path)
    runtime._guest_cache["ws"] = WINDOWS
    ssh, calls = _upload_ssh()
    runtime._get_ssh = AsyncMock(return_value=ssh)
    command = "python3 -c '" + "x" * 9000 + "'"

    path = await runtime._guest_command("ws", command)

    assert path.startswith(guest_temp_path("opencuria-cmd-"))
    assert " " not in path
    ((upload, stdin),) = calls
    assert path in _decoded(upload)
    script = bytes(stdin).decode()
    assert script.startswith('#!/bin/bash\nrm -f "$0"\n')
    assert command in script


async def test_clipboard_text_travels_on_stdin_to_the_session_task(tmp_path) -> None:
    import base64 as b64

    runtime = bare_runtime(tmp_path)
    runtime._guest_cache["ws"] = WINDOWS
    answer = json.dumps(
        {"ok": True, "text": b64.b64encode("zurück\r\nok".encode()).decode()}
    )
    exec_with_input = AsyncMock(return_value=(0, answer + "\n", ""))
    runtime.exec_with_input = exec_with_input

    text = await runtime.guest_clipboard("ws", "write", "private 🧪")

    command, stdin = exec_with_input.call_args.args[1:]
    assert "private" not in command[-1]
    assert "OpenCuria Clipboard" in command[-1]
    request = json.loads(stdin)
    assert request["action"] == "write"
    assert b64.b64decode(request["text"]).decode() == "private 🧪"
    assert text == "zurück\nok"

    runtime.exec_with_input = AsyncMock(
        return_value=(0, '{"ok": false, "error": "x"}', "")
    )
    with pytest.raises(RuntimeError):
        await runtime.guest_clipboard("ws", "read")
    with pytest.raises(ValueError, match="Unknown clipboard action"):
        await runtime.guest_clipboard("ws", "paste")
