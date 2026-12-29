"""Image rows: write-once versions and revisions, recipe status and identities."""

from __future__ import annotations

import uuid

import pytest
from django.db import IntegrityError, transaction

from apps.runners.models.images import (
    ImageBuildJob,
    ImageDefinition,
    ImageDeletionRequest,
    ImageInstance,
    ImageRevision,
)
from common.exceptions import ConflictError
from tests.apps.runners.factories import (
    create_built_image,
    create_image,
    create_org,
    create_runner,
    make_line,
)

pytestmark = pytest.mark.django_db


def test_recipe_activity_is_its_status_and_removal_freezes_it(organization):
    recipe = ImageDefinition.objects.create(name="R", organization=organization)
    assert recipe.is_active
    recipe.is_active = False
    assert recipe.status == ImageDefinition.Status.DEACTIVATED
    recipe.is_active = True
    assert recipe.status == ImageDefinition.Status.ACTIVE
    recipe.status = ImageDefinition.Status.DELETING
    assert not recipe.is_active
    with pytest.raises(ConflictError, match="being removed"):
        recipe.is_active = True


def test_recipe_labels_and_names_per_scope(organization):
    standard = ImageDefinition.objects.create(name="Ubuntu")
    own = ImageDefinition.objects.create(name="Ubuntu", organization=organization)
    assert str(standard) == "ImageDefinition(Ubuntu)"
    assert str(own) == f"ImageDefinition(Ubuntu, org={organization.id})"
    with transaction.atomic(), pytest.raises(IntegrityError):
        ImageDefinition.objects.create(name="Ubuntu", organization=organization)


def test_a_revision_is_the_exact_build_input_and_never_changes(organization):
    recipe = ImageDefinition.objects.create(name="R", organization=organization)
    revision = ImageRevision.objects.create(
        definition=recipe, digest="a" * 64, recipe={"packages": ["git"]}
    )
    assert str(revision) == f"ImageRevision({recipe.id}, digest={'a' * 12})"
    revision.recipe = {"packages": []}
    with pytest.raises(ValueError, match="revisions are immutable"):
        revision.save()
    with transaction.atomic(), pytest.raises(IntegrityError):
        ImageRevision.objects.create(definition=recipe, digest="a" * 64, recipe={})


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("generation", 7, "identity is immutable"),
        ("guest_os", "windows", "identity is immutable"),
        ("process_definitions", [{"name": "x"}], "process definitions"),
        ("runner_ref", "/elsewhere.qcow2", "target is immutable"),
    ],
)
def test_version_identity_is_write_once(runner, user, field, value, message):
    image = create_image(runner, user)
    setattr(image, field, value)
    with pytest.raises(ValueError, match=message):
        image.save()


def test_versions_keep_lifecycle_fields_writable(runner, user):
    image = create_image(runner, user, runner_ref="")
    image.status = ImageInstance.Status.RETIRED
    image.runner_ref = "/images/first.qcow2"  # set once while building
    image.size_bytes = 10
    image.save()
    image.refresh_from_db()
    assert (image.status, image.runner_ref, image.size_bytes) == (
        "retired",
        "/images/first.qcow2",
        10,
    )
    assert str(image) == (
        f"ImageInstance({image.name}, origin_type=workspace_capture, status=retired)"
    )


def test_version_numbers_are_unique_per_line_and_sizes_non_negative(runner, user):
    line, (first,) = make_line(runner, user)
    with transaction.atomic(), pytest.raises(IntegrityError):
        ImageInstance.objects.create(
            runner=runner,
            origin_type="workspace_capture",
            captured_image=line,
            generation=first.generation,
            name="dup",
        )
    with transaction.atomic(), pytest.raises(IntegrityError):
        ImageInstance.objects.filter(id=first.id).update(size_bytes=-1)


def test_a_built_version_needs_its_recipe_build_and_revision(runner, user):
    built = create_built_image(runner, user)
    with transaction.atomic(), pytest.raises(IntegrityError):
        ImageInstance.objects.filter(id=built.id).update(revision=None)
    with transaction.atomic(), pytest.raises(IntegrityError):
        ImageInstance.objects.filter(id=built.id).update(
            captured_image_id=None, origin_type="workspace_capture"
        )


def test_one_build_per_recipe_and_runner(runner, organization):
    recipe = ImageDefinition.objects.create(name="R", organization=organization)
    job = ImageBuildJob.objects.create(image_definition=recipe, runner=runner)
    assert str(job) == (
        f"ImageBuildJob(definition={recipe.id}, runner={runner.id}, status={job.status})"
    )
    with transaction.atomic(), pytest.raises(IntegrityError):
        ImageBuildJob.objects.create(image_definition=recipe, runner=runner)


def test_only_one_live_deletion_per_target(organization, user):
    target = uuid.uuid4()
    first = ImageDeletionRequest.objects.create(
        organization=organization,
        requested_by=user,
        target_type="image",
        target_id=target,
    )
    assert str(first) == f"ImageDeletionRequest(image:{target}, {first.phase})"
    with transaction.atomic(), pytest.raises(IntegrityError):
        ImageDeletionRequest.objects.create(
            organization=organization,
            requested_by=user,
            target_type="image",
            target_id=target,
        )
    ImageDeletionRequest.objects.filter(id=first.id).update(phase="completed")
    ImageDeletionRequest.objects.create(
        organization=organization,
        requested_by=user,
        target_type="image",
        target_id=target,
    )


def test_only_one_live_deletion_per_instance_target(user):
    """The instance's requests have no organization yet stay unique per target."""
    target = uuid.uuid4()
    ImageDeletionRequest.objects.create(
        organization=None, requested_by=user, target_type="image", target_id=target
    )
    with transaction.atomic(), pytest.raises(IntegrityError):
        ImageDeletionRequest.objects.create(
            organization=None, requested_by=user, target_type="image", target_id=target
        )


def test_versions_and_builds_belong_to_their_line_owner(runner, organization, user):
    instance_runner = create_runner(instance=True)
    other = create_org()
    recipe = ImageDefinition.objects.create(name="Theirs", organization=other)
    capture = create_image(instance_runner, user, organization=other)
    recipe_build = create_built_image(instance_runner, definition=recipe)
    instance_build = create_built_image(instance_runner)
    org_build = create_built_image(runner)

    assert capture.owner_organization_id == other.id
    assert recipe_build.owner_organization_id == other.id
    assert instance_build.owner_organization_id is None
    assert org_build.owner_organization_id == organization.id
    assert org_build.build_job is not None
    assert org_build.build_job.owner_organization_id == organization.id
    assert instance_build.build_job is not None
    assert instance_build.build_job.owner_organization_id is None
