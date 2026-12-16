"""Retention of the instance's lines: global recipes built on instance runners."""

from __future__ import annotations

import pytest

from apps.runners.models.images import (
    ImageBuildJob,
    ImageDefinition,
    ImageDeletionRequest,
    ImageInstance,
)
from apps.runners.repositories.image_lines import (
    ImageLineRepository,
    RetentionRepository,
)
from apps.runners.services.image_retention import (
    INSTANCE_VERSIONS_TO_KEEP,
    ImageRetentionService,
)
from tests.apps.runners.factories import (
    build_version_fields,
    create_built_image,
    create_org,
    create_runner,
)

pytestmark = pytest.mark.django_db


def _versions(runner, build: ImageBuildJob, count: int) -> list[ImageInstance]:
    """Ready versions v2.. of the build, the newest becoming its current one."""
    versions = [
        ImageInstance.objects.create(
            **build_version_fields(runner, build_job=build),
            runner=runner,
            name=f"v{number}",
            runner_ref=f"opencuria/global:{number}",
            status=ImageInstance.Status.READY,
        )
        for number in range(count)
    ]
    build.current_generation = versions[-1]
    build.save(update_fields=["current_generation"])
    return versions


def test_lines_name_their_owner(runner, organization):
    instance_runner = create_runner(instance=True)
    other = create_org()
    recipe = ImageDefinition.objects.create(name="Theirs", organization=other)
    instance_line = create_built_image(instance_runner).build_job
    recipe_line = create_built_image(instance_runner, definition=recipe).build_job
    org_line = create_built_image(runner).build_job
    assert instance_line is not None
    assert recipe_line is not None
    assert org_line is not None

    owners = {line.id: owner for line, owner in RetentionRepository.lines()}

    assert owners[instance_line.id] is None
    assert owners[recipe_line.id] == other.id
    assert owners[org_line.id] == organization.id
    for job, owner in ((instance_line, None), (org_line, organization.id)):
        assert job.current_generation is not None
        line = ImageLineRepository.line_of(job.current_generation)
        assert RetentionRepository.owner_of(line) == owner


def test_the_instance_keeps_its_default_number_of_versions():
    instance_runner = create_runner(instance=True)
    first = create_built_image(instance_runner)
    build = first.build_job
    assert build is not None
    versions = [
        first,
        *_versions(instance_runner, build, INSTANCE_VERSIONS_TO_KEEP + 1),
    ]

    requested = ImageRetentionService.tick()

    expired = versions[:-INSTANCE_VERSIONS_TO_KEEP]
    assert ImageRetentionService.keep_for(None) == INSTANCE_VERSIONS_TO_KEEP
    assert sorted(requested) == sorted(str(image.id) for image in expired)
    assert set(
        ImageDeletionRequest.objects.values_list("organization_id", flat=True)
    ) == {None}
