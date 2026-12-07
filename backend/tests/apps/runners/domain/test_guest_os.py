"""Guest OS: facts for clients, one OS per image line and Windows resource floors."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest
from asgiref.sync import sync_to_async

from apps.accounts.models import APIKeyPermission
from apps.runners.domain.guest_os import (
    GuestMinimums,
    distro_guest_os,
    guest_minimums,
    guest_os_for_distro,
    image_minimums,
    is_supported_base_distro,
)
from apps.runners.models.images import CapturedImage, ImageDefinition, ImageInstance
from apps.runners.models.workspaces import LifecycleCommand, Workspace
from apps.runners.repositories.image_generations import (
    ImageGenerationRepository as Generations,
)
from apps.runners.repositories.lifecycle import OperationRepository
from apps.runners.services.capture import CaptureService
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.workspace_lifecycle import WorkspaceEdit
from apps.runners.services.domains.workspace_provisioning import WorkspaceRequest
from apps.runners.services.recreate import RecreateService
from apps.runners.services.workspace_capacity import WorkspaceCapacityService
from common.exceptions import ConflictError
from common.guest_os import LINUX, WINDOWS
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import (
    api_client,
    create_member,
    create_workspace,
    make_line,
    qemu_workspace,
)
from tests.apps.runners.support.workflows import has_busy_agent


def built_image(runner, user, base_distro: str = "windows:11") -> ImageInstance:
    """A ready, current image version built from a recipe on ``runner``."""
    definition = ImageDefinition.objects.create(
        name=f"Recipe {uuid.uuid4().hex[:6]}",
        organization=runner.organization,
        base_distro=base_distro,
    )
    _job, image, task = Generations.request(
        definition=definition, runner=runner, created_by=user, rendered_input={}
    )
    command = LifecycleCommand.objects.get(task=task)
    data = OperationRepository.envelope(command, command.payload)
    data.update(image_path=image.runner_ref)
    assert RunnerService().apply_operation_result(str(runner.id), "image:built", data)
    image.refresh_from_db()
    return image


@pytest.mark.django_db
def test_captured_versions_and_workspaces_report_their_guest_os(
    runner, user, organization
):
    create_member(organization, user)
    _, (v1, v2) = make_line(runner, user, ("ready", "ready"), name="Win capture")
    for version, min_disk in ((v1, 40), (v2, 80)):
        ImageInstance.objects.filter(pk=version.pk).update(
            guest_os="windows", min_disk_size_gb=min_disk
        )
    make_line(runner, user, name="Linux capture")
    windows = qemu_workspace(runner, user, built_image(runner, user))
    linux = qemu_workspace(runner, user, built_image(runner, user, "ubuntu:24.04"))
    client = api_client(
        user,
        organization,
        [APIKeyPermission.IMAGES_READ, APIKeyPermission.WORKSPACES_READ],
    )

    images = {i["name"]: i for i in client.get("/api/v1/captured-images/").json()}
    workspaces = {w["id"]: w for w in client.get("/api/v1/workspaces/").json()}

    capture = images["Win capture"]
    assert capture["guest_os"] == "windows"
    assert capture["minimums"] == {"vcpus": 2, "memory_mb": 4096, "disk_size_gb": 80}
    versions = {v["version"]: v for v in capture["versions"]}
    assert versions[1]["guest_os"] == "windows"
    assert versions[1]["minimums"]["disk_size_gb"] == 64
    assert versions[2]["minimums"]["disk_size_gb"] == 80
    assert images["Linux capture"]["versions"][0]["guest_os"] == "linux"
    assert workspaces[str(windows.id)]["guest_os"] == "windows"
    assert workspaces[str(linux.id)]["guest_os"] == "linux"


@pytest.fixture
def lifecycle(runner):
    """Runner service with an observed Socket.IO server.

    Resource rules are independent of licensing, so the organization runs
    Windows without a license here.
    """
    from apps.licensing.models import WindowsLicensePolicy

    WindowsLicensePolicy.objects.update_or_create(
        organization_id=runner.organization_id, defaults={"mode": "unlicensed"}
    )
    return RunnerService(sio_server=AsyncMock())


@pytest.mark.django_db(transaction=True)
async def test_create_raises_unset_resources_and_rejects_low_ones(
    lifecycle, runner, user
):
    runner.qemu_default_memory_mb = 2048
    runner.qemu_default_disk_size_gb = 40
    await runner.asave()
    image = await sync_to_async(built_image)(runner, user)

    workspace, task = await lifecycle.workspace_provisioning.create_workspace(
        WorkspaceRequest(image.id, name="Windows"),
        user=user,
        organization_id=runner.organization_id,
    )

    assert (workspace.qemu_vcpus, workspace.qemu_memory_mb) == (2, 4096)
    assert workspace.qemu_disk_size_gb == 64
    command = await LifecycleCommand.objects.aget(task=task)
    assert command.payload["qemu_memory_mb"] == 4096
    assert command.payload["qemu_disk_size_gb"] == 64
    with pytest.raises(ConflictError) as caught:
        await lifecycle.workspace_provisioning.create_workspace(
            WorkspaceRequest(image.id, name="Too small", qemu_memory_mb=2048),
            user=user,
            organization_id=runner.organization_id,
        )
    assert caught.value.code == "resources_below_guest_minimum"
    assert not await Workspace.objects.filter(name="Too small").aexists()


@pytest.mark.django_db(transaction=True)
async def test_create_fails_on_runners_too_small_for_windows(lifecycle, runner, user):
    image = await sync_to_async(built_image)(runner, user)
    runner.qemu_max_disk_size_gb = 60
    runner.qemu_default_disk_size_gb = 50
    await runner.asave()

    with pytest.raises(ConflictError) as caught:
        await lifecycle.workspace_provisioning.create_workspace(
            WorkspaceRequest(image.id, name="No room"),
            user=user,
            organization_id=runner.organization_id,
        )

    assert caught.value.code == "runner_limits_below_guest_minimum"
    assert not await Workspace.objects.filter(name="No room").aexists()


@pytest.mark.django_db(transaction=True)
async def test_clone_raises_the_source_resources_to_the_guest_minimum(
    lifecycle, runner, user
):
    source = await sync_to_async(create_workspace)(
        runner=runner,
        name="Old windows",
        created_by=user,
        qemu_vcpus=1,
        qemu_memory_mb=2048,
        qemu_disk_size_gb=40,
    )
    _, (image,) = await sync_to_async(make_line)(runner, user, name="Win line")
    await ImageInstance.objects.filter(pk=image.pk).aupdate(
        guest_os="windows", origin_workspace=source, min_disk_size_gb=70
    )

    (
        clone,
        _,
    ) = await lifecycle.workspace_provisioning.create_workspace_from_image_instance(
        image.id,
        name="Clone",
        user=user,
        organization_id=runner.organization_id,
    )

    assert (clone.qemu_vcpus, clone.qemu_memory_mb, clone.qemu_disk_size_gb) == (
        2,
        4096,
        70,
    )


@pytest.mark.django_db(transaction=True)
async def test_update_rejects_explicit_resources_below_the_guest_minimum(
    lifecycle, runner, user
):
    image = await sync_to_async(built_image)(runner, user)
    workspace = await sync_to_async(qemu_workspace)(
        runner, user, image, status="stopped"
    )
    await Workspace.objects.filter(pk=workspace.pk).aupdate(
        qemu_vcpus=2, qemu_memory_mb=4096, qemu_disk_size_gb=64
    )

    with pytest.raises(ConflictError) as caught:
        await lifecycle.workspace_lifecycle.update_workspace(
            workspace.id, WorkspaceEdit(resources=(None, 3072, None)), user=user
        )
    assert caught.value.code == "resources_below_guest_minimum"
    update = await lifecycle.workspace_lifecycle.update_workspace(
        workspace.id, WorkspaceEdit(resources=(None, 8192, None)), user=user
    )
    assert update.workspace.qemu_memory_mb == 8192


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operation", ["resume", "recreate"])
async def test_stored_resources_are_raised_to_the_guest_minimum(
    lifecycle, runner, user, operation
):
    image = await sync_to_async(built_image)(runner, user)
    workspace = await sync_to_async(qemu_workspace)(
        runner, user, image, status="stopped"
    )
    await Workspace.objects.filter(pk=workspace.pk).aupdate(
        qemu_vcpus=1, qemu_memory_mb=2048, qemu_disk_size_gb=40
    )

    if operation == "resume":
        _, task = await sync_to_async(WorkspaceCapacityService.resume)(
            workspace.id, uuid.uuid4()
        )
        payload = (await LifecycleCommand.objects.aget(task=task)).payload
        assert (payload["qemu_vcpus"], payload["qemu_memory_mb"]) == (2, 4096)
    else:
        await lifecycle.workspace_lifecycle.recreate_workspace(
            workspace.id, image.id, user=user
        )

    await workspace.arefresh_from_db()
    assert (workspace.qemu_vcpus, workspace.qemu_memory_mb) == (2, 4096)
    assert workspace.qemu_disk_size_gb == 64


# -- One guest OS per image line ----------------------------------------------


def _line(runner, user, *guest_oses: str) -> list[ImageInstance]:
    line = CapturedImage.objects.create(
        organization=runner.organization, runner=runner, created_by=user, name="Line"
    )
    return [
        ImageInstance.objects.create(
            runner=runner,
            origin_type="workspace_capture",
            captured_image=line,
            generation=number,
            name="Line",
            created_by=user,
            status="ready",
            runner_ref=str(uuid.uuid4()),
            guest_os=guest_os,
        )
        for number, guest_os in enumerate(guest_oses, start=1)
    ]


def _stopped(runner, user, image: ImageInstance) -> Workspace:
    return create_workspace(
        runner=runner,
        created_by=user,
        name="Workspace",
        status=WorkspaceStatus.STOPPED,
        qemu_disk_size_gb=64,
        base_image_instance=image,
    )


@pytest.mark.django_db
def test_update_to_a_version_of_another_os_is_refused(runner, user):
    linux, windows = _line(runner, user, LINUX, WINDOWS)
    workspace = _stopped(runner, user, linux)

    with pytest.raises(ConflictError) as error:
        RecreateService.allocate(
            workspace.id, windows.id, has_busy_agent=has_busy_agent
        )

    assert error.value.code == "image_os_mismatch"
    workspace.refresh_from_db()
    assert workspace.pending_base_image_instance_id is None


@pytest.mark.django_db
def test_capture_into_a_line_of_another_os_is_refused(runner, user):
    (linux,) = _line(runner, user, LINUX)
    (windows,) = _line(runner, user, WINDOWS)
    workspace = _stopped(runner, user, windows)

    with pytest.raises(ConflictError) as error:
        CaptureService.allocate(
            workspace.id,
            captured_image_id=linux.captured_image_id,
            has_busy_agent=has_busy_agent,
        )

    assert error.value.code == "image_os_mismatch"
    assert not ImageInstance.objects.filter(origin_workspace=workspace).exists()


@pytest.mark.django_db
def test_capture_into_a_line_of_the_same_os_is_allowed(runner, user):
    (first,) = _line(runner, user, WINDOWS)
    workspace = _stopped(runner, user, first)

    CaptureService.allocate(
        workspace.id,
        captured_image_id=first.captured_image_id,
        has_busy_agent=has_busy_agent,
    )

    version = ImageInstance.objects.get(origin_workspace=workspace)
    assert (version.generation, version.guest_os) == (2, WINDOWS)


@pytest.mark.parametrize(
    ("distro", "guest_os"),
    [
        ("ubuntu:24.04", LINUX),
        (" Ubuntu:22.04 ", LINUX),
        ("windows:11", WINDOWS),
        ("WINDOWS:11-Enterprise", WINDOWS),
        ("windows:11-pro-workstations", WINDOWS),
    ],
)
def test_recipes_build_the_guest_os_of_their_base_distro(distro, guest_os):
    assert guest_os_for_distro(distro) == guest_os
    assert distro_guest_os(distro) == guest_os
    assert is_supported_base_distro(distro)


@pytest.mark.parametrize(
    "distro", [None, "", "ubuntu:24", "ubuntu:24.04.1", "debian:12", "windows:10"]
)
def test_unsupported_distros_are_refused_but_stored_ones_count_as_linux(distro):
    with pytest.raises(ValueError, match="Unsupported base distro"):
        guest_os_for_distro(distro)
    assert not is_supported_base_distro(distro)
    assert distro_guest_os(distro) == LINUX


def test_windows_needs_its_system_requirements_and_unknown_means_linux():
    assert guest_minimums(WINDOWS) == GuestMinimums(
        vcpus=2, memory_mb=4096, disk_size_gb=64
    )
    assert guest_minimums(None) == guest_minimums(LINUX)
    assert guest_minimums(LINUX).disk_size_gb == 1


@pytest.mark.parametrize(
    ("guest_os", "disk", "floor"),
    [
        (WINDOWS, None, 64),
        (WINDOWS, 40, 64),
        (WINDOWS, 80, 80),
        (LINUX, 20, 20),
        (LINUX, 0, 1),
    ],
)
def test_an_image_floor_raises_only_the_disk_to_its_virtual_size(guest_os, disk, floor):
    minimums = image_minimums(guest_os, disk)

    assert minimums.disk_size_gb == floor
    assert minimums.vcpus == guest_minimums(guest_os).vcpus
    assert minimums.memory_mb == guest_minimums(guest_os).memory_mb
