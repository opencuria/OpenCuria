"""Provisioning commands: disk floors and the secret-free runner payload."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

from apps.runners.domain.provisioning import (
    ProvisioningRequest,
    clones_image_instance,
    disk_size_for,
    provisioning_command,
)
from apps.runners.enums import TaskType
from common.generated import realtime_runner as runner_events


def _image(**fields: object) -> SimpleNamespace:
    defaults: dict[str, object] = {
        "id": uuid.uuid4(),
        "runner_ref": "images/base.qcow2",
        "origin_type": "definition_build",
        "guest_os": "linux",
        "min_disk_size_gb": None,
    }
    return SimpleNamespace(**{**defaults, **fields})


def test_only_published_captures_are_cloned_by_reference():
    assert clones_image_instance(_image(origin_type="workspace_capture"))
    assert not clones_image_instance(_image())
    assert not clones_image_instance(object())


def test_disk_sizes_hold_the_image_and_its_guest_os_floor():
    assert disk_size_for(None, _image(min_disk_size_gb=30)) == 30
    assert disk_size_for(None, _image()) is None
    assert disk_size_for(10, _image(min_disk_size_gb=30)) == 30
    assert disk_size_for(40, _image(min_disk_size_gb=30)) == 40
    assert disk_size_for(20, _image(guest_os="windows")) == 64
    assert disk_size_for(80, _image(guest_os="windows", min_disk_size_gb=100)) == 100


def _request(image: SimpleNamespace) -> ProvisioningRequest:
    return ProvisioningRequest(
        workspace_id=uuid.UUID(int=7),
        workspace_name="api",
        image=image,
        qemu_vcpus=2,
        qemu_memory_mb=4096,
        qemu_disk_size_gb=None,
    )


def test_a_built_version_creates_a_workspace_from_its_image():
    image = _image(guest_os="windows")
    command = provisioning_command(_request(image))
    assert command.task_type == TaskType.CREATE_WORKSPACE
    assert command.event == runner_events.TASK_CREATE_WORKSPACE
    assert command.payload == {
        "workspace_id": str(uuid.UUID(int=7)),
        "workspace_name": "api",
        "qemu_vcpus": 2,
        "qemu_memory_mb": 4096,
        "qemu_disk_size_gb": None,
        "configure_commands": [],
        "image_instance_id": str(image.id),
        "base_image_path": "images/base.qcow2",
        "guest_os": "windows",
    }


def test_a_capture_is_cloned_by_its_runner_reference():
    command = provisioning_command(
        _request(
            _image(
                origin_type="workspace_capture", runner_ref="captures/7", guest_os=""
            )
        )
    )
    assert command.task_type == TaskType.CREATE_WORKSPACE_FROM_IMAGE_INSTANCE
    assert command.event == runner_events.TASK_CREATE_WORKSPACE_FROM_IMAGE_INSTANCE
    assert command.payload == {
        "workspace_id": str(uuid.UUID(int=7)),
        "workspace_name": "api",
        "image_ref": "captures/7",
        "qemu_vcpus": 2,
        "qemu_memory_mb": 4096,
        "qemu_disk_size_gb": None,
        "guest_os": "linux",
    }
