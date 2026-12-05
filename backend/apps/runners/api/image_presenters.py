"""Map image instances, captured images, definitions and builds to REST schemas."""

from __future__ import annotations

from dataclasses import asdict

from apps.runners.domain.guest_os import distro_guest_os, image_minimums
from apps.runners.enums import RunnerStatus
from apps.runners.schemas.images import (
    CapturedImageOut,
    ImageBuildJobListOut,
    ImageBuildJobOut,
    ImageDefinitionBuildSummaryOut,
    ImageDefinitionOut,
    ImageInstanceOut,
    ImageMinimumsOut,
)
from apps.runners.services.image_definitions import ImageDefinitionService
from apps.runners.services.image_versions import (
    CapturedImageView,
    ImageVersionService,
    VersionExtra,
)
from common.guest_os import normalize_guest_os


def minimums_out(
    guest_os: str | None, min_disk_size_gb: int | None = None
) -> ImageMinimumsOut:
    """Smallest workspace resources of a guest OS, raised to an image's disk."""
    return ImageMinimumsOut(**asdict(image_minimums(guest_os, min_disk_size_gb)))


def _version_guest_facts(version) -> dict:
    """Guest OS and resource floor of one image version (or none: Linux)."""
    guest_os = normalize_guest_os(getattr(version, "guest_os", None))
    return {
        "guest_os": guest_os,
        "minimums": minimums_out(guest_os, getattr(version, "min_disk_size_gb", None)),
    }


def image_instance_to_out(
    image, extras: VersionExtra | None = None
) -> ImageInstanceOut:
    """Map an ImageInstance to ImageInstanceOut.

    Runner and runtime come from the image itself. ``origin_workspace``
    is provenance only and may be unset after the source is deleted.
    ``extras`` carries version facts (latest, retention, usage) computed
    per line by :class:`ImageVersionService`.
    """
    if extras is None:
        extras = ImageVersionService().version_extras([image])[image.id]
    runner_build = getattr(image, "build_job", None)
    image_runner = getattr(image, "runner", None)
    source_runner_id = getattr(image_runner, "id", None)
    source_runner_online = False
    if image_runner is not None:
        source_runner_online = image_runner.status == RunnerStatus.ONLINE
    source_definition_name = None
    is_deactivated = False
    if runner_build is not None:
        source_runner_id = getattr(runner_build, "runner_id", source_runner_id)
        runner = getattr(runner_build, "runner", None)
        if runner is not None:
            source_runner_id = runner.id
            source_runner_online = runner.status == RunnerStatus.ONLINE
        image_definition = getattr(runner_build, "image_definition", None)
        if image_definition is not None:
            source_definition_name = image_definition.name
        is_deactivated = getattr(runner_build, "status", "") == "deactivated"
    if getattr(image, "status", "") == "retired":
        is_deactivated = True

    return ImageInstanceOut(
        id=image.id,
        revision_id=image.revision_id,
        generation=image.generation,
        is_current=bool(
            runner_build and runner_build.current_generation_id == image.id
        ),
        source_workspace_id=image.origin_workspace_id,
        runner_ref=image.runner_ref,
        name=image.name,
        size_bytes=image.size_bytes,
        status=image.status,
        kind=(
            "built"
            if getattr(image, "origin_type", "") == "definition_build"
            else "captured"
        ),
        build_job_id=image.build_job_id,
        source_definition_name=source_definition_name,
        source_runner_id=source_runner_id,
        is_deactivated=is_deactivated,
        source_runner_online=source_runner_online,
        delete_requested_at=getattr(image, "delete_requested_at", None),
        delete_confirmed_at=getattr(image, "delete_confirmed_at", None),
        delete_last_error=getattr(image, "delete_last_error", "") or "",
        created_at=image.created_at,
        created_by_id=image.created_by_id,
        captured_image_id=extras["captured_image_id"],
        version=extras["version"],
        message=extras["message"],
        is_latest=extras["is_latest"],
        retention=extras["retention"],
        workspace_count=extras["workspace_count"],
        **_version_guest_facts(image),
    )


def image_instances_to_out(images) -> list[ImageInstanceOut]:
    """Map many versions, computing version facts once per line."""
    images = list(images)
    extras = ImageVersionService().version_extras(images)
    return [image_instance_to_out(a, extras[a.id]) for a in images]


def captured_image_to_out(view: CapturedImageView) -> CapturedImageOut:
    """Map an ImageVersionService captured-image view."""
    line = view["line"]
    latest = view["latest"]
    return CapturedImageOut(
        id=line.id,
        name=line.name,
        status=line.status,
        runner_id=line.runner_id,
        runner_online=line.runner.status == RunnerStatus.ONLINE,
        created_by_id=line.created_by_id,
        created_at=line.created_at,
        latest_id=latest.id if latest else None,
        latest_version=latest.generation if latest else None,
        total_size_bytes=view["total_size_bytes"],
        workspace_count=view["workspace_count"],
        # New workspaces start from the latest version.
        **_version_guest_facts(latest),
        versions=[
            image_instance_to_out(v, view["extras"][v.id]) for v in view["versions"]
        ],
    )


def image_definition_to_out(defn) -> ImageDefinitionOut:
    """Map an image definition with its runner build summary."""
    summary = ImageDefinitionService.build_summary(defn)
    guest_os = distro_guest_os(defn.base_distro)
    return ImageDefinitionOut(
        id=defn.id,
        organization_id=defn.organization_id,
        created_by_id=defn.created_by_id,
        name=defn.name,
        description=defn.description,
        is_standard=defn.organization_id is None,
        base_distro=defn.base_distro,
        guest_os=guest_os,
        minimums=minimums_out(guest_os),
        packages=list(defn.packages or []),
        env_vars=dict(defn.env_vars or {}),
        custom_init_script=defn.custom_init_script or "",
        is_active=defn.is_active,
        status=getattr(defn, "status", "active"),
        runner_build_summary=ImageDefinitionBuildSummaryOut(**summary),
        delete_requested_at=getattr(defn, "delete_requested_at", None),
        delete_started_at=getattr(defn, "delete_started_at", None),
        delete_confirmed_at=getattr(defn, "delete_confirmed_at", None),
        delete_last_error=getattr(defn, "delete_last_error", "") or "",
        delete_attempt_count=getattr(defn, "delete_attempt_count", 0) or 0,
        created_at=defn.created_at,
        updated_at=defn.updated_at,
    )


def build_job_to_out(build) -> ImageBuildJobOut:
    """Map one runner build including its log."""
    return ImageBuildJobOut(
        id=build.id,
        image_definition_id=build.image_definition_id,
        runner_id=build.runner_id,
        image_instance_id=build.current_generation_id,
        current_generation_id=build.current_generation_id,
        pending_generation_id=build.pending_generation_id,
        status=build.status,
        build_log=getattr(build, "build_log", "") or "",
        build_task_id=build.build_task_id,
        built_at=build.built_at,
        deactivated_at=build.deactivated_at,
        delete_requested_at=getattr(build, "delete_requested_at", None),
        delete_confirmed_at=getattr(build, "delete_confirmed_at", None),
        delete_last_error=getattr(build, "delete_last_error", "") or "",
        created_at=build.created_at,
        updated_at=build.updated_at,
    )


def build_job_to_list_out(build) -> ImageBuildJobListOut:
    """Convert a (build_log-deferred) build row to the polling-safe schema."""
    return ImageBuildJobListOut(
        id=build.id,
        image_definition_id=build.image_definition_id,
        runner_id=build.runner_id,
        image_instance_id=build.current_generation_id,
        current_generation_id=build.current_generation_id,
        pending_generation_id=build.pending_generation_id,
        status=build.status,
        build_log_size=int(getattr(build, "build_log_size", 0) or 0),
        build_task_id=build.build_task_id,
        built_at=build.built_at,
        deactivated_at=build.deactivated_at,
        delete_requested_at=getattr(build, "delete_requested_at", None),
        delete_confirmed_at=getattr(build, "delete_confirmed_at", None),
        delete_last_error=getattr(build, "delete_last_error", "") or "",
        created_at=build.created_at,
        updated_at=build.updated_at,
        versions=image_instances_to_out(
            ImageVersionService().definition_versions(build)
        ),
    )
