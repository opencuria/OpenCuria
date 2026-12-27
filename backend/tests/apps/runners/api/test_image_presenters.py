"""Image REST answers: version kinds, sources, deactivation and guest resource floors."""

from __future__ import annotations

import pytest
from django.db.models.functions import Length

from apps.runners.api.image_presenters import (
    build_job_to_list_out,
    build_job_to_out,
    captured_image_to_out,
    image_definition_to_out,
    image_instance_to_out,
    image_instances_to_out,
    minimums_out,
)
from apps.runners.enums import RunnerStatus
from apps.runners.models.images import ImageBuildJob, ImageDefinition
from apps.runners.services.image_versions import ImageVersionService
from common.guest_os import WINDOWS
from tests.apps.runners.factories import (
    create_built_image,
    create_image,
    make_line,
    take_away,
)

pytestmark = pytest.mark.django_db


def test_resource_floors_follow_the_guest_os_and_the_image_disk():
    assert minimums_out(None).model_dump() == {
        "vcpus": 1,
        "memory_mb": 1,
        "disk_size_gb": 1,
    }
    assert minimums_out(WINDOWS).model_dump() == {
        "vcpus": 2,
        "memory_mb": 4096,
        "disk_size_gb": 64,
    }
    assert minimums_out(WINDOWS, 100).disk_size_gb == 100
    assert minimums_out(WINDOWS, 10).disk_size_gb == 64


def test_a_captured_version_comes_from_its_own_runner(runner, user):
    image = create_image(runner, user, guest_os=WINDOWS, min_disk_size_gb=80)
    out = image_instance_to_out(image)
    assert (out.kind, out.source_runner_id, out.source_runner_online) == (
        "captured",
        runner.id,
        True,
    )
    assert (out.is_current, out.is_deactivated, out.source_definition_name) == (
        False,
        False,
        None,
    )
    assert (out.guest_os, out.minimums.disk_size_gb) == (WINDOWS, 80)
    assert (out.version, out.is_latest) == (1, True)
    assert out.captured_image_id == image.captured_image_id


def test_a_built_version_names_its_recipe_and_build_runner(runner, user):
    image = create_built_image(runner, user)
    job = image.build_job
    assert job is not None
    runner.status = RunnerStatus.OFFLINE
    runner.save(update_fields=["status"])
    out = image_instance_to_out(image)
    assert (out.kind, out.is_current, out.build_job_id) == ("built", True, job.id)
    assert out.source_definition_name == job.image_definition.name
    assert out.source_runner_online is False
    assert out.guest_os == "linux"


def test_images_of_a_runner_that_is_away_for_a_moment_stay_usable(runner, user):
    image = create_image(runner, user)
    take_away(runner)
    assert image_instance_to_out(image).source_runner_online is True


def test_retired_versions_and_deactivated_builds_are_deactivated(runner, user):
    image = create_built_image(runner, user)
    job = image.build_job
    assert job is not None
    job.status = "deactivated"
    job.save(update_fields=["status"])
    assert image_instance_to_out(image).is_deactivated
    retired = create_image(runner, user, status="retired")
    assert image_instance_to_out(retired).is_deactivated


def test_many_versions_share_one_fact_computation(runner, user):
    _, versions = make_line(runner, user, ("ready", "ready"))
    outs = image_instances_to_out(versions)
    assert [(out.version, out.is_latest) for out in outs] == [(1, False), (2, True)]


def test_a_captured_line_starts_new_workspaces_from_its_latest_version(runner, user):
    line, versions = make_line(runner, user, ("ready", "ready"))
    out = captured_image_to_out(ImageVersionService().captured_image(line))
    assert (out.latest_id, out.latest_version, out.guest_os) == (
        versions[1].id,
        2,
        "linux",
    )
    assert {version.id for version in out.versions} == {v.id for v in versions}
    assert out.runner_online is True
    windows = create_image(runner, user, guest_os=WINDOWS)
    assert windows.captured_image is not None
    windows_out = captured_image_to_out(
        ImageVersionService().captured_image(windows.captured_image)
    )
    assert (windows_out.guest_os, windows_out.minimums.vcpus) == (WINDOWS, 2)


def test_a_line_without_usable_versions_reads_as_linux(runner, user):
    line, _ = make_line(runner, user, ("failed",))
    out = captured_image_to_out(ImageVersionService().captured_image(line))
    assert (out.latest_id, out.latest_version, out.guest_os) == (None, None, "linux")


def test_recipes_tell_standard_from_organization_ones(runner):
    standard = ImageDefinition.objects.create(name="Win", base_distro="windows:11")
    own = ImageDefinition.objects.create(
        name="Mine", base_distro="ubuntu:24.04", organization=runner.organization
    )
    standard_out = image_definition_to_out(standard)
    assert (standard_out.is_standard, standard_out.guest_os) == (True, WINDOWS)
    assert standard_out.minimums.memory_mb == 4096
    own_out = image_definition_to_out(own)
    assert (own_out.is_standard, own_out.guest_os) == (False, "linux")
    assert own_out.runner_build_summary.model_dump() == dict.fromkeys(
        own_out.runner_build_summary.model_dump(), 0
    )


def test_build_answers_carry_the_log_or_only_its_size(runner, user):
    image = create_built_image(runner, user)
    job = ImageBuildJob.objects.get(id=image.build_job_id)
    job.build_log = "step 1\nstep 2\n"
    job.save(update_fields=["build_log"])
    full = build_job_to_out(job)
    assert full.build_log == "step 1\nstep 2\n"
    assert full.image_instance_id == full.current_generation_id == image.id
    listed = build_job_to_list_out(job)
    assert listed.build_log_size == 0
    assert [version.id for version in listed.versions] == [image.id]
    polled = (
        ImageBuildJob.objects.defer("build_log")
        .annotate(build_log_size=Length("build_log"))
        .get(id=job.id)
    )
    assert build_job_to_list_out(polled).build_log_size == 14
