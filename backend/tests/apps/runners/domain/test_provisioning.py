"""Provisioning commands: secret-free clone URLs, disk floors and the runner payload."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from apps.runners.domain.provisioning import (
    ProvisioningRequest,
    clones_image_instance,
    disk_size_for,
    provisioning_command,
    validate_repository_url,
    validate_repository_urls,
)
from apps.runners.enums import TaskType
from common.generated import realtime_runner as runner_events


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/acme/api.git",
        "https://git.example.com:8443/acme/api",
        "ssh://git@github.com/acme/api.git",
        "ssh://github.com:2222/acme/api.git",
        "git@github.com:acme/api.git",
        "gitlab.example.com:group/project.git",
    ],
)
def test_https_and_ssh_addresses_are_accepted(url):
    assert validate_repository_url(f"  {url} ") == url


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "http://github.com/acme/api.git",
        "file:///srv/repo.git",
        "https://token@github.com/acme/api.git",
        "https://user:secret@github.com/acme/api.git",
        "ssh://git:secret@github.com/acme/api.git",
        "https:///acme/api.git",
        "https://github.com:99999/acme/api.git",
        "-oProxyCommand:payload",
        "--upload-pack=touch /tmp/x",
        "https://github.com/acme/api .git",
        "https://github.com/acme/\x00api.git",
        "git@github.com::acme",
        "git@github.com:@acme",
        "https://github.com/" + "a" * 2048,
    ],
)
def test_other_schemes_embedded_secrets_and_option_lookalikes_are_refused(url):
    with pytest.raises(ValueError, match="attach a credential"):
        validate_repository_url(url)


def test_every_url_of_a_workspace_is_checked():
    assert validate_repository_urls([" git@h:a.git", "https://h/b"]) == [
        "git@h:a.git",
        "https://h/b",
    ]
    with pytest.raises(ValueError, match="https:// or SSH"):
        validate_repository_urls(["https://h/b", "http://h/c"])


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
        repos=["https://h/a.git"],
        qemu_vcpus=2,
        qemu_memory_mb=4096,
        qemu_disk_size_gb=None,
    )


def test_a_built_version_creates_a_workspace_with_its_repositories():
    image = _image(guest_os="windows")
    command = provisioning_command(_request(image))
    assert command.task_type == TaskType.CREATE_WORKSPACE
    assert command.event == runner_events.TASK_CREATE_WORKSPACE
    assert command.payload == {
        "workspace_id": str(uuid.UUID(int=7)),
        "repos": ["https://h/a.git"],
        "workspace_name": "api",
        "qemu_vcpus": 2,
        "qemu_memory_mb": 4096,
        "qemu_disk_size_gb": None,
        "configure_commands": [],
        "image_instance_id": str(image.id),
        "base_image_path": "images/base.qcow2",
        "guest_os": "windows",
    }


def test_a_capture_is_cloned_without_repositories():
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
