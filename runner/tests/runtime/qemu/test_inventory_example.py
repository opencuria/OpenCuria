"""The inventory of an overlay workspace matches the recorded contract example.

``contracts/realtime/examples/runner_inventory_overlay_workspace.json`` is the
``runner:inventory`` payload the backend's storage and deletion policy is tested
with. This test sends the real payload (qemu-img creates and inspects the disks;
only libvirt is mocked) and holds it to the example: strings are templates whose
``{placeholder}`` parts bind once per payload, integers are measured values whose
type is fixed, every other value is exact.
"""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

from src.config import RunnerSettings
from src.generated.realtime_runner import RUNNER_INVENTORY
from src.service import WorkspaceService
from tests.support.interface import make_interface
from tests.support.qemu import cloud_init_domain, make_runtime, qcow

EXAMPLE = (
    Path(__file__).resolve().parents[4]
    / "contracts/realtime/examples/runner_inventory_overlay_workspace.json"
)
PLACEHOLDER = re.compile(r"\{([a-z0-9_]+)\}")


class ExampleMatch:
    """Compare a payload with an example, binding placeholders on first use."""

    def __init__(self, bound: dict[str, str]) -> None:
        self.bound = dict(bound)
        self.mismatches: list[str] = []

    def compare(self, expected: object, actual: object, where: str) -> None:
        """Record every difference between *expected* and *actual* below *where*."""
        if isinstance(expected, dict):
            self._compare_objects(expected, actual, where)
        elif isinstance(expected, list):
            self._compare_lists(expected, actual, where)
        elif isinstance(expected, str):
            self._compare_text(expected, actual, where)
        elif isinstance(expected, int) and not isinstance(expected, bool):
            if type(actual) is not int:
                self.mismatches.append(f"{where}: {actual!r} is not an integer")
        elif actual is not expected:
            self.mismatches.append(f"{where}: {actual!r} is not {expected!r}")

    def _compare_objects(
        self, expected: dict[str, object], actual: object, where: str
    ) -> None:
        if not isinstance(actual, dict):
            self.mismatches.append(f"{where}: {actual!r} is not an object")
            return
        if set(actual) != set(expected):
            self.mismatches.append(
                f"{where}: keys {sorted(actual)} are not {sorted(expected)}"
            )
            return
        for key, value in expected.items():
            self.compare(value, actual[key], f"{where}.{key}")

    def _compare_lists(
        self, expected: list[object], actual: object, where: str
    ) -> None:
        if not isinstance(actual, list) or len(actual) != len(expected):
            self.mismatches.append(f"{where}: {actual!r} is not {len(expected)} items")
            return
        for index, (item, value) in enumerate(zip(expected, actual, strict=True)):
            self.compare(item, value, f"{where}[{index}]")

    def _compare_text(self, template: str, actual: object, where: str) -> None:
        if not isinstance(actual, str):
            self.mismatches.append(f"{where}: {actual!r} is not a string")
            return
        pattern = ""
        groups: set[str] = set()
        position = 0
        for found in PLACEHOLDER.finditer(template):
            pattern += re.escape(template[position : found.start()])
            name = found.group(1)
            if name in self.bound:
                pattern += re.escape(self.bound[name])
            elif name in groups:
                pattern += f"(?P={name})"
            else:
                pattern += f"(?P<{name}>.+?)"
                groups.add(name)
            position = found.end()
        match = re.fullmatch(pattern + re.escape(template[position:]), actual)
        if match is None:
            self.mismatches.append(f"{where}: {actual!r} does not match {template!r}")
            return
        self.bound.update(match.groupdict())


async def test_overlay_workspace_inventory_matches_the_contract_example(tmp_path):
    storage = tmp_path / "storage"
    storage.mkdir()
    r = make_runtime(storage)
    workspace_id, image_id, operation_id = (str(uuid.uuid4()) for _ in range(3))
    base = r._snapshot_dir / "published.qcow2"
    source = r._disk_dir / "source.qcow2"
    qcow(source)
    await r._publish_image(
        source, base, {"image_instance_id": image_id, "operation_id": operation_id}
    )
    source.unlink()
    disk = r._disk_path(workspace_id)
    qcow(disk, base)
    cloud_init_domain(r, workspace_id, disk)
    settings = RunnerSettings.model_validate(
        {"state_dir": str(tmp_path / "state"), "inventory_interval": 10**12}
    )
    interface = make_interface(WorkspaceService(r, settings), settings)
    interface._sio.connected = True
    interface._sio.emit = emit = AsyncMock()

    await interface._send_inventory()

    emit.assert_awaited_once()
    assert emit.await_args is not None
    event, payload = emit.await_args.args
    example = json.loads(EXAMPLE.read_text())
    assert event == RUNNER_INVENTORY == example["event"]
    match = ExampleMatch(
        {
            "storage_root": str(storage),
            "workspace_id": workspace_id,
            "image_instance_id": image_id,
            "operation_id": operation_id,
        }
    )
    match.compare(example["payload"], payload, "payload")
    assert not match.mismatches, "\n".join(match.mismatches)
    assert set(match.bound) == set(example["placeholders"])
