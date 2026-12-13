"""Runner provisioning command for a workspace on one concrete image version.

Shared by workspace creation, captured-image clones and recreate so every
path provisions an image version identically. Payloads never contain secrets;
credentials are resolved at delivery time.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import TypeAlias, overload
from urllib.parse import urlsplit

from apps.runners.domain.guest_os import image_minimums
from apps.runners.enums import TaskType
from common.generated import realtime_runner as runner_events
from common.guest_os import normalize_guest_os

#: A durable lifecycle command of the runner protocol.
LifecycleEvent: TypeAlias = runner_events.BackendToRunnerCall[
    runner_events.LifecycleCommand, runner_events.CommandAck
]


@dataclass(frozen=True)
class ProvisioningCommand:
    """Task type, Socket.IO event and secret-free payload for one provisioning."""

    task_type: TaskType
    event: LifecycleEvent
    payload: dict[str, object]


#: scp-like SSH clone address, e.g. ``git@github.com:acme/api.git``.
_SCP_LIKE_URL = re.compile(r"(?:[A-Za-z0-9._-]+@)?[A-Za-z0-9.-]+:[^\\:@][^:@]*")
_REPOSITORY_URL_ERROR = (
    "Repository URLs must be https:// or SSH addresses without embedded "
    "credentials; attach a credential for private repositories"
)


def validate_repository_url(url: str) -> str:
    """Return a clone URL that is https:// or SSH and carries no secret.

    Private repositories authenticate through workspace credentials (tokens,
    SSH keys), so an https URL has no userinfo and an SSH URL at most a user
    name. Raises ``ValueError`` otherwise.
    """
    url = url.strip()
    if (
        not url
        or url.startswith("-")
        or len(url) > 2048
        or any(c.isspace() or ord(c) < 32 for c in url)
    ):
        raise ValueError(_REPOSITORY_URL_ERROR)
    if "://" not in url:
        if _SCP_LIKE_URL.fullmatch(url) is None:
            raise ValueError(_REPOSITORY_URL_ERROR)
        return url
    try:
        parts = urlsplit(url)
        _ = parts.port  # raises ValueError for an invalid port
    except ValueError as exc:
        raise ValueError(_REPOSITORY_URL_ERROR) from exc
    allowed_user = parts.scheme == "ssh" and parts.password is None
    if (
        parts.scheme not in {"https", "ssh"}
        or not parts.hostname
        or ("@" in parts.netloc and not allowed_user)
    ):
        raise ValueError(_REPOSITORY_URL_ERROR)
    return url


def validate_repository_urls(urls: list[str]) -> list[str]:
    """Validate every clone URL of a workspace (see ``validate_repository_url``)."""
    return [validate_repository_url(url) for url in urls]


def clones_image_instance(image: object) -> bool:
    """Whether a version is a published QEMU capture, cloned by runner reference."""
    return getattr(image, "origin_type", None) == "workspace_capture"


@overload
def disk_size_for(requested_gb: int, image: object) -> int: ...


@overload
def disk_size_for(requested_gb: int | None, image: object) -> int | None: ...


def disk_size_for(requested_gb: int | None, image: object) -> int | None:
    """Return a disk size that holds the image's virtual disk and fits its guest OS.

    Without a request the image's virtual disk size (if known) is returned and
    resource resolution applies the guest OS minimum to the runner default.
    """
    minimum = getattr(image, "min_disk_size_gb", None)
    if requested_gb is None:
        return minimum
    floor = image_minimums(getattr(image, "guest_os", None), minimum)
    return max(requested_gb, floor.disk_size_gb)


@dataclass(frozen=True)
class ProvisioningRequest:
    """A workspace to provision: identity, image version, repos and size.

    ``image`` is an image version row; the domain layer cannot name the
    model, so its ``id``, ``runner_ref``, ``origin_type`` and ``guest_os``
    are read by name.
    """

    workspace_id: uuid.UUID
    workspace_name: str
    image: object
    repos: list[str]
    qemu_vcpus: int | None
    qemu_memory_mb: int | None
    qemu_disk_size_gb: int | None


def provisioning_command(request: ProvisioningRequest) -> ProvisioningCommand:
    """Build the provisioning command for the request's image version."""
    image = request.image
    qemu = {
        "qemu_vcpus": request.qemu_vcpus,
        "qemu_memory_mb": request.qemu_memory_mb,
        "qemu_disk_size_gb": request.qemu_disk_size_gb,
    }
    guest_os = normalize_guest_os(getattr(image, "guest_os", None))
    runner_ref = str(getattr(image, "runner_ref", ""))
    if clones_image_instance(image):
        return ProvisioningCommand(
            TaskType.CREATE_WORKSPACE_FROM_IMAGE_INSTANCE,
            runner_events.TASK_CREATE_WORKSPACE_FROM_IMAGE_INSTANCE,
            {
                "workspace_id": str(request.workspace_id),
                "workspace_name": request.workspace_name,
                "image_ref": runner_ref,
                **qemu,
                "guest_os": guest_os,
            },
        )
    return ProvisioningCommand(
        TaskType.CREATE_WORKSPACE,
        runner_events.TASK_CREATE_WORKSPACE,
        {
            "workspace_id": str(request.workspace_id),
            "repos": list(request.repos),
            "workspace_name": request.workspace_name,
            **qemu,
            "configure_commands": [],
            "image_instance_id": str(getattr(image, "id", "")),
            "base_image_path": runner_ref,
            "guest_os": guest_os,
        },
    )
