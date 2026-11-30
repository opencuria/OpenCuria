"""Builders for runner rows that satisfy the production invariants."""

from __future__ import annotations

import uuid
from typing import Any

from django.db.models import Max

from apps.runners.guest_os import LINUX
from apps.runners.models.images import (
    CapturedImage,
    ImageBuildJob,
    ImageDefinition,
    ImageInstance,
    ImageRevision,
)
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace


def capture_version_fields(runner: Runner, user: Any, name: str = "capture") -> dict:
    """Fields that attach a new captured version (v1) to a fresh image line."""
    line = CapturedImage.objects.create(
        organization=runner.organization, runner=runner, created_by=user, name=name
    )
    return {"captured_image": line, "generation": 1}


def build_version_fields(
    runner: Runner,
    *,
    definition: ImageDefinition | None = None,
    build_job: ImageBuildJob | None = None,
) -> dict:
    """Fields of the next built version of a recipe's build line on ``runner``."""
    if build_job is None:
        definition = definition or ImageDefinition.objects.create(
            name=f"Recipe {uuid.uuid4().hex[:8]}", organization=runner.organization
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
    runner: Runner, owner: Any = None, *, guest_os: str = LINUX, **fields: Any
) -> ImageInstance:
    """A ready captured image (v1 of a new line) on ``runner``."""
    name = fields.pop("name", f"{guest_os} image")
    return ImageInstance.objects.create(
        **{
            "runner": runner,
            "origin_type": ImageInstance.OriginType.WORKSPACE_CAPTURE,
            **capture_version_fields(runner, owner, name),
            "name": name,
            "created_by": owner,
            "status": ImageInstance.Status.READY,
            "runner_ref": f"/images/{uuid.uuid4()}.qcow2",
            "guest_os": guest_os,
            **fields,
        }
    )


def create_workspace(**fields: Any) -> Workspace:
    """Create a workspace row with the runner's default sizes.

    It gets a fresh base image unless one is given.
    """
    runner = fields.get("runner") or Runner.objects.get(pk=fields["runner_id"])
    for name in ("vcpus", "memory_mb", "disk_size_gb"):
        fields.setdefault(f"qemu_{name}", getattr(runner, f"qemu_default_{name}"))
    if fields.get("base_image_instance") is None and not fields.get(
        "base_image_instance_id"
    ):
        fields["base_image_instance"] = create_image(runner, fields.get("created_by"))
    return Workspace.objects.create(**fields)
