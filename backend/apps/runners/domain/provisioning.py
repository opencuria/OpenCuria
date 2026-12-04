"""Runner provisioning command for a workspace on one concrete image version.

Shared by workspace creation, captured-image clones and recreate so every
path provisions an image version identically. Payloads never contain secrets;
credentials are resolved at delivery time.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, TypeAlias, overload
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
    payload: dict[str, Any]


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
        parts.port  # noqa: B018 -- validates the port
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


def clones_image_instance(image) -> bool:
    """Published QEMU captures are cloned by runner reference, not by image path."""
    return image.origin_type == "workspace_capture"


@overload
def disk_size_for(requested_gb: int, image: object) -> int: ...


@overload
def disk_size_for(requested_gb: int | None, image: object) -> int | None: ...


def disk_size_for(requested_gb: int | None, image: object) -> int | None:
    """A workspace disk must hold its image's virtual disk and fit its guest OS.

    Without a request the image's virtual disk size (if known) is returned and
    resource resolution applies the guest OS minimum to the runner default.
    """
    minimum = getattr(image, "min_disk_size_gb", None)
    if requested_gb is None:
        return minimum
    floor = image_minimums(getattr(image, "guest_os", None), minimum)
    return max(requested_gb, floor.disk_size_gb)


def provisioning_command(
    *,
    workspace_id,
    workspace_name: str,
    image,
    repos: list[str],
    qemu_vcpus: int | None,
    qemu_memory_mb: int | None,
    qemu_disk_size_gb: int | None,
) -> ProvisioningCommand:
    """Build the provisioning command for ``image``."""
    qemu = {
        "qemu_vcpus": qemu_vcpus,
        "qemu_memory_mb": qemu_memory_mb,
        "qemu_disk_size_gb": qemu_disk_size_gb,
    }
    guest_os = normalize_guest_os(getattr(image, "guest_os", None))
    if clones_image_instance(image):
        return ProvisioningCommand(
            TaskType.CREATE_WORKSPACE_FROM_IMAGE_INSTANCE,
            runner_events.TASK_CREATE_WORKSPACE_FROM_IMAGE_INSTANCE,
            {
                "workspace_id": str(workspace_id),
                "workspace_name": workspace_name,
                "image_ref": image.runner_ref,
                **qemu,
                "guest_os": guest_os,
            },
        )
    return ProvisioningCommand(
        TaskType.CREATE_WORKSPACE,
        runner_events.TASK_CREATE_WORKSPACE,
        {
            "workspace_id": str(workspace_id),
            "repos": list(repos),
            "workspace_name": workspace_name,
            **qemu,
            "configure_commands": [],
            "image_instance_id": str(image.id),
            "base_image_path": image.runner_ref,
            "guest_os": guest_os,
        },
    )
