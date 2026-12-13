"""Free page reporting keeps guest RAM available without retaining host pages."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import libvirt
import pytest
from defusedxml.ElementTree import fromstring as parse_xml

from src.runtime.qemu import lifecycle
from src.runtime.qemu.host import DomainSpec, build_domain_xml
from src.runtime.qemu.network_filter import GuestNetwork
from src.runtime.qemu.runtime import QemuRuntime
from tests.support.qemu import host_tools, xml_attr, xml_node

_WORKSPACE_ID = "memory-reclaim-test"
_DOMAIN_XML = """\
<domain type='kvm'>
  <name>opencuria-workspace-memory-reclaim-test</name>
  <uuid>00000000-0000-4000-8000-000000000001</uuid>
  <memory unit='KiB'>4194304</memory>
  <currentMemory unit='KiB'>4194304</currentMemory>
  <vcpu placement='static'>2</vcpu>
  <metadata>
    <workspace xmlns='https://opencuria.dev/libvirt'>preserve-me</workspace>
  </metadata>
  <devices>
    <disk type='file' device='disk'>
      <source file='/tmp/memory-reclaim-test.qcow2'/>
      <target dev='vda' bus='virtio'/>
    </disk>
    <memballoon model='virtio' autodeflate='on' freePageReporting='on'>
      <stats period='10'/>
      <address type='pci' domain='0x0000' bus='0x07' slot='0x00' function='0x0'/>
    </memballoon>
  </devices>
</domain>
"""


@pytest.fixture
def runtime() -> tuple[QemuRuntime, MagicMock]:
    """Use real lifecycle methods without a running hypervisor or SSH server."""
    runtime = object.__new__(QemuRuntime)
    runtime._ssh_states = {}
    runtime._invalidate_ssh = AsyncMock()
    runtime._wait_for_ssh = AsyncMock()
    runtime._libvirt_conn = MagicMock()
    runtime._host_input_guard = MagicMock()
    domain = runtime._libvirt_conn.return_value.lookupByName.return_value
    domain.state.return_value = (libvirt.VIR_DOMAIN_SHUTOFF, 0)
    domain.XMLDesc.return_value = _DOMAIN_XML
    return runtime, domain


def test_new_domains_report_free_pages_without_reducing_guest_memory() -> None:
    root = parse_xml(
        build_domain_xml(
            DomainSpec(
                name="opencuria-workspace-new",
                vcpus=4,
                memory_mb=8192,
                disk_path="/srv/disks/new.qcow2",
                cloud_init_iso="/srv/disks/new.iso",
                network=GuestNetwork("workspace-new", "10.100.0.1", "10.100.0.2"),
            )
        )
    )

    assert xml_node(root, "./devices/memballoon").attrib == {
        "model": "virtio",
        "freePageReporting": "on",
    }
    assert xml_node(root, "./memory").text == str(8192 * 1024)
    current = root.find("./currentMemory")
    assert current is None or current.text == str(8192 * 1024)


async def test_start_boots_a_stopped_domain_without_redefining_it(runtime) -> None:
    instance, domain = runtime

    await instance.start_workspace(_WORKSPACE_ID)

    domain.create.assert_called_once_with()
    instance._libvirt_conn.return_value.defineXML.assert_not_called()
    instance._wait_for_ssh.assert_awaited_once_with(_WORKSPACE_ID)


async def test_start_of_running_domain_leaves_the_guest_undisturbed(runtime) -> None:
    instance, domain = runtime
    domain.state.return_value = (libvirt.VIR_DOMAIN_RUNNING, 0)

    await instance.start_workspace(_WORKSPACE_ID)

    domain.XMLDesc.assert_not_called()
    instance._libvirt_conn.return_value.defineXML.assert_not_called()
    domain.create.assert_not_called()
    domain.destroy.assert_not_called()
    instance._invalidate_ssh.assert_not_awaited()


@pytest.mark.parametrize("restart", [False, True])
async def test_reconfigure_preserves_reporting_while_applying_resources(
    runtime, tmp_path, monkeypatch: pytest.MonkeyPatch, restart: bool
) -> None:
    instance, domain = runtime
    process = SimpleNamespace(
        returncode=0,
        communicate=AsyncMock(return_value=(b'{"virtual-size": 10737418240}', b"")),
    )
    monkeypatch.setenv("PATH", host_tools(tmp_path, "qemu-img"))
    monkeypatch.setattr(
        lifecycle.asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )

    await instance.reconfigure_workspace(
        _WORKSPACE_ID,
        qemu_vcpus=4,
        qemu_memory_mb=8192,
        qemu_disk_size_gb=10,
        restart=restart,
    )

    definition = instance._libvirt_conn.return_value.defineXML.call_args.args[0]
    root = parse_xml(definition)
    assert xml_node(root, "./vcpu").text == "4"
    assert xml_node(root, "./memory").text == str(8192 * 1024)
    assert xml_node(root, "./currentMemory").text == str(8192 * 1024)
    balloon = xml_node(root, "./devices/memballoon")
    assert balloon.get("freePageReporting") == "on"
    assert balloon.get("autodeflate") == "on"
    assert xml_attr(balloon, "./address", "bus") == "0x07"
    assert domain.create.call_count == int(restart)
    domain.setMemory.assert_not_called()
    domain.setMemoryFlags.assert_not_called()
