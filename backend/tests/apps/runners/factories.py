"""Builders for runner rows that satisfy the production invariants."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from django.db.models import Max
from django.test import Client
from django.utils import timezone

from apps.accounts.models import APIKey, APIKeyPermission, User
from apps.credentials.models import (
    Credential,
    CredentialService,
    OrgCredentialServiceActivation,
)
from apps.credentials.services.credentials import CredentialSvc
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.runners.domain.runner_presence import RESUMING_CAPABILITIES
from apps.runners.enums import RunnerStatus
from apps.runners.models.images import (
    CapturedImage,
    ImageBuildJob,
    ImageDefinition,
    ImageInstance,
    ImageRevision,
)
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from common.guest_os import LINUX
from common.utils import generate_api_token, hash_token
from common.workspace_lifecycle import WorkspaceStatus


def unique(prefix: str) -> str:
    """``prefix`` with a short random suffix."""
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def create_user(prefix: str = "user", **fields: object) -> User:
    """A user with a unique email."""
    email = f"{unique(prefix)}@example.com"
    return User.objects.create_user(email, email, "secret", **fields)


def create_org(prefix: str = "org") -> Organization:
    """An organization with a unique slug."""
    slug = unique(prefix)
    return Organization.objects.create(name=slug, slug=slug)


def create_member(
    organization: Organization,
    user: Any = None,
    *,
    role: str = MembershipRole.MEMBER,
) -> Any:
    """``user`` (or a new user) with an active membership in ``organization``."""
    user = user or create_user(str(role))
    Membership.objects.create(user=user, organization=organization, role=role)
    return user


def create_runner(
    organization: Organization | None = None,
    *,
    status: str = RunnerStatus.ONLINE,
    instance: bool = False,
    **fields: Any,
) -> Runner:
    """A runner; online runners get a connected session id.

    Without ``organization`` it belongs to a new one, with ``instance`` to the
    instance (it serves every organization).
    """
    name = fields.pop("name", unique("runner"))
    fields.setdefault(
        "sid", f"sid-{name}" if status == RunnerStatus.ONLINE.value else ""
    )
    return Runner.objects.create(
        name=name,
        api_token_hash=hash_token(unique("token")),
        status=status,
        organization=None if instance else organization or create_org(),
        **fields,
    )


def take_away(runner: Runner, *, seconds: float = 1) -> None:
    """Lose the connection of a runner, *seconds* ago, as its restart does.

    Its work outlives that for ``RUNNER_RECONNECT_GRACE_SECONDS``.
    """
    runner.capabilities = sorted(RESUMING_CAPABILITIES)
    runner.status, runner.sid = RunnerStatus.OFFLINE, ""
    runner.disconnected_at = timezone.now() - timedelta(seconds=seconds)
    runner.save()


def api_headers(
    user: Any,
    organization: Organization,
    permissions: Iterable[APIKeyPermission | str] | None = None,
) -> dict[str, str]:
    """REST headers of a new API key of ``user`` (every permission by default)."""
    token = generate_api_token()
    APIKey.objects.create(
        user=user,
        name=unique("key"),
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=[
            getattr(permission, "value", permission)
            for permission in (APIKeyPermission if permissions is None else permissions)
        ],
    )
    return {"X-API-Key": token, "X-Organization-Id": str(organization.id)}


def api_client(
    user: Any,
    organization: Organization,
    permissions: Iterable[APIKeyPermission | str] | None = None,
) -> Client:
    """A Django test client authenticated by a new API key of ``user``."""
    return Client(headers=api_headers(user, organization, permissions))


def owner_of(runner: Runner, organization: Organization | None = None) -> Any:
    """The organization owning rows on ``runner``: its own unless given.

    Rows an organization owns on an instance runner name it explicitly.
    """
    owner = organization or runner.organization
    if owner is None:
        raise ValueError("Rows on an instance runner need an organization")
    return owner


def capture_version_fields(
    runner: Runner,
    user: Any,
    name: str = "capture",
    *,
    organization: Organization | None = None,
) -> dict[str, object]:
    """Fields that attach a new captured version (v1) to a fresh image line."""
    line = CapturedImage.objects.create(
        organization=owner_of(runner, organization),
        runner=runner,
        created_by=user,
        name=name,
    )
    return {"captured_image": line, "generation": 1}


def build_version_fields(
    runner: Runner,
    *,
    definition: ImageDefinition | None = None,
    build_job: ImageBuildJob | None = None,
) -> dict[str, object]:
    """Fields of the next built version of a recipe's build line on ``runner``."""
    if build_job is None:
        definition = definition or ImageDefinition.objects.create(
            name=unique("Recipe"), organization=runner.organization
        )
        build_job = ImageBuildJob.objects.create(
            runner=runner, image_definition=definition
        )
    definition = build_job.image_definition
    latest = ImageInstance.objects.filter(build_job=build_job).aggregate(
        latest=Max("generation")
    )["latest"]
    return {
        "origin_type": ImageInstance.OriginType.DEFINITION_BUILD,
        "origin_definition": definition,
        "build_job": build_job,
        "revision": ImageRevision.objects.create(
            definition=definition,
            digest=uuid.uuid4().hex,
            recipe={},
            rendered_input={},
        ),
        "generation": (latest or 0) + 1,
    }


def create_image(
    runner: Runner,
    owner: Any = None,
    *,
    guest_os: str = LINUX,
    organization: Organization | None = None,
    **fields: Any,
) -> ImageInstance:
    """A ready captured image (v1 of a new line) on ``runner``.

    The line belongs to ``organization``, by default the runner's.
    """
    name = fields.pop("name", f"{guest_os} image")
    return ImageInstance.objects.create(
        **{
            "runner": runner,
            "origin_type": ImageInstance.OriginType.WORKSPACE_CAPTURE,
            **capture_version_fields(runner, owner, name, organization=organization),
            "name": name,
            "created_by": owner,
            "status": ImageInstance.Status.READY,
            "runner_ref": f"/images/{uuid.uuid4()}.qcow2",
            "guest_os": guest_os,
            **fields,
        }
    )


def create_built_image(
    runner: Runner,
    owner: Any = None,
    *,
    definition: ImageDefinition | None = None,
    build_status: str = ImageBuildJob.Status.ACTIVE,
    **fields: Any,
) -> ImageInstance:
    """A ready image that is the current generation of a recipe build."""
    definition = definition or ImageDefinition.objects.create(
        organization=runner.organization,
        created_by=owner,
        name=unique("Recipe"),
        base_distro=fields.pop("base_distro", "ubuntu:24.04"),
    )
    build = ImageBuildJob.objects.create(
        image_definition=definition, runner=runner, status=build_status
    )
    image = ImageInstance.objects.create(
        **{
            **build_version_fields(runner, build_job=build),
            "runner": runner,
            "created_by": owner,
            "name": definition.name,
            "runner_ref": f"opencuria/custom/{uuid.uuid4().hex[:8]}:1",
            "status": ImageInstance.Status.READY,
            **fields,
        }
    )
    build.current_generation = image
    build.save(update_fields=["current_generation"])
    return image


def make_line(
    runner: Runner,
    user: Any,
    versions: Iterable[str] = ("ready",),
    name: str = "Image",
    *,
    organization: Organization | None = None,
) -> tuple[CapturedImage, list[ImageInstance]]:
    """A captured image with one version per status (v1, v2, ...)."""
    line = CapturedImage.objects.create(
        organization=owner_of(runner, organization),
        runner=runner,
        created_by=user,
        name=name,
    )
    images = [
        ImageInstance.objects.create(
            runner=runner,
            origin_type="workspace_capture",
            captured_image=line,
            generation=number,
            name=name,
            created_by=user,
            status=status,
            runner_ref=f"{uuid.uuid4()}" if status != "failed" else "",
            size_bytes=100 * number,
        )
        for number, status in enumerate(versions, start=1)
    ]
    return line, images


def create_workspace(**fields: Any) -> Workspace:
    """Create a workspace row with the runner's default sizes.

    It belongs to the runner's organization unless one is given (required on
    an instance runner) and gets a fresh base image unless one is given.
    """
    runner = fields.get("runner") or Runner.objects.get(pk=fields["runner_id"])
    for name in ("vcpus", "memory_mb", "disk_size_gb"):
        fields.setdefault(f"qemu_{name}", getattr(runner, f"qemu_default_{name}"))
    fields.setdefault("name", "Workspace")
    if not fields.get("organization_id"):
        fields["organization"] = owner_of(runner, fields.get("organization"))
    if fields.get("base_image_instance") is None and not fields.get(
        "base_image_instance_id"
    ):
        fields["base_image_instance"] = create_image(
            runner,
            fields.get("created_by"),
            organization=fields.get("organization"),
        )
    return Workspace.objects.create(**fields)


def qemu_workspace(
    runner: Runner,
    user: Any,
    base: ImageInstance,
    status: str = WorkspaceStatus.RUNNING,
) -> Workspace:
    """A 20 GB workspace on ``base``."""
    return create_workspace(
        runner=runner,
        created_by=user,
        name="Versioned",
        status=status,
        qemu_disk_size_gb=20,
        base_image_instance=base,
    )


def create_env_credential(
    organization: Organization,
    user: Any,
    *,
    env_var: str = "TOKEN",
    value: str = "secret",
    name: str | None = None,
) -> Credential:
    """An organization env credential of a new, activated credential service."""
    service = CredentialService.objects.create(
        name=name or env_var,
        slug=unique(env_var.lower()),
        credential_type="env",
        env_var_name=env_var,
        label=name or env_var,
    )
    OrgCredentialServiceActivation.objects.create(
        organization=organization, credential_service=service
    )
    return CredentialSvc().create_org_credential(
        organization_id=organization.id,
        service_id=service.id,
        name=name or env_var,
        value=value,
        user=user,
    )
