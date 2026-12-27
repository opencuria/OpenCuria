"""Image recipe REST endpoints: org-admin management, runner builds and tenancy."""

from __future__ import annotations

import json
from collections.abc import Mapping
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from apps.accounts.models import APIKeyPermission
from apps.runners.api import image_definitions as image_definitions_api
from apps.runners.api import images as images_api
from apps.runners.models.images import (
    ImageBuildJob,
    ImageDefinition,
    ImageDeletionRequest,
    ImageInstance,
)
from apps.runners.services.catalog import WINDOWS_11_ID
from tests.apps.runners.factories import (
    api_client,
    build_version_fields,
    create_built_image,
    create_member,
    create_org,
    create_runner,
)
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(image_definitions_api, images_api)
PERMISSIONS = [
    APIKeyPermission.IMAGE_DEFINITIONS_READ,
    APIKeyPermission.IMAGE_DEFINITIONS_WRITE,
    APIKeyPermission.IMAGE_DEFINITIONS_MANAGE_RUNNERS,
    APIKeyPermission.IMAGES_DELETE,
]
RECIPES = "/api/v1/image-definitions/"


@pytest.fixture
def recipe(organization, admin) -> ImageDefinition:
    return ImageDefinition.objects.create(
        organization=organization,
        created_by=admin,
        name="Recipe",
        base_distro="ubuntu:24.04",
    )


@pytest.fixture
def as_admin(admin, organization):
    return api_client(admin, organization, PERMISSIONS)


@pytest.fixture
def as_member(colleague, organization):
    return api_client(colleague, organization, PERMISSIONS)


def _post(client, url: str, body: Mapping[str, object] | None = None):
    return client.post(url, json.dumps(body or {}), content_type="application/json")


def _patch(client, url: str, body: Mapping[str, object]):
    return client.patch(url, json.dumps(body), content_type="application/json")


def _build(definition, runner, status=ImageBuildJob.Status.ACTIVE, **fields):
    return ImageBuildJob.objects.create(
        image_definition=definition, runner=runner, status=status, **fields
    )


def _builds_url(definition, runner=None) -> str:
    url = f"{RECIPES}{definition.id}/runner-builds/"
    return f"{url}{runner.id}/" if runner else url


def _fake_lifecycle(monkeypatch, build) -> SimpleNamespace:
    lifecycle = SimpleNamespace(
        trigger_build_job=AsyncMock(return_value=build),
        activate_build_job=AsyncMock(return_value=build),
    )
    monkeypatch.setattr(
        "apps.runners.services.composition._root.service",
        SimpleNamespace(image_lifecycle=lifecycle),
    )
    return lifecycle


# -- Recipes -------------------------------------------------------------------


def test_list_shows_global_and_own_recipes_with_build_summaries(
    as_member, recipe, runner, organization
):
    ImageDefinition.objects.create(name="Global Base", organization=None)
    ImageDefinition.objects.create(
        organization=organization, name="Gone", status=ImageDefinition.Status.DELETED
    )
    _build(recipe, runner)
    _build(recipe, create_runner(organization), ImageBuildJob.Status.FAILED)

    response = as_member.get(RECIPES)

    assert response.status_code == 200
    by_name = {item["name"]: item for item in response.json()}
    assert "Gone" not in by_name
    assert by_name["Global Base"]["is_standard"] is True
    assert by_name["Global Base"]["organization_id"] is None
    assert by_name["Recipe"]["is_standard"] is False
    assert by_name["Recipe"]["organization_id"] == str(organization.id)
    assert by_name["Recipe"]["runner_build_summary"] == {
        "active": 1,
        "building": 0,
        "failed": 1,
        "inactive": 0,
        "removing": 0,
    }


def test_create_recipe_persists_fields(as_admin, organization):
    response = _post(
        as_admin,
        RECIPES,
        {"name": "Python", "packages": ["python3"], "env_vars": {"A": "1"}},
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["organization_id"] == str(organization.id)
    assert payload["base_distro"] == "ubuntu:22.04"
    created = ImageDefinition.objects.get(id=payload["id"])
    assert (created.packages, created.env_vars) == (["python3"], {"A": "1"})


def test_a_taken_name_is_a_conflict(as_admin, organization, recipe):
    other = ImageDefinition.objects.create(name="Other", organization=organization)

    created = _post(as_admin, RECIPES, {"name": recipe.name})
    renamed = _patch(as_admin, f"{RECIPES}{other.id}/", {"name": recipe.name})

    for answer in (created, renamed):
        assert answer.status_code == 409, answer.content
        body = answer.json()
        assert body["code"] == "image_name_taken"
        assert body["detail"] == f"An image named '{recipe.name}' already exists"
    other.refresh_from_db()
    assert other.name == "Other"


def test_the_name_of_a_deleted_image_is_free_again(as_admin, organization, recipe):
    ImageDefinition.objects.filter(id=recipe.id).update(
        status=ImageDefinition.Status.DELETED
    )

    created = _post(as_admin, RECIPES, {"name": recipe.name})
    ImageDefinition.objects.filter(id=created.json()["id"]).update(
        status=ImageDefinition.Status.DELETED
    )
    other = ImageDefinition.objects.create(name="Other", organization=organization)
    copied = _post(as_admin, f"{RECIPES}{other.id}/duplicate/", {"name": recipe.name})

    assert (created.status_code, copied.status_code) == (201, 201), copied.content
    assert created.json()["name"] == copied.json()["name"] == recipe.name
    recipe.refresh_from_db()
    assert recipe.name.startswith(f"{created.json()['name']} (deleted ")


def test_recipe_mutations_require_org_admin(as_member, recipe, runner):
    count = ImageDefinition.objects.count()
    responses = [
        _post(as_member, RECIPES, {"name": "x"}),
        _post(as_member, RECIPES, {"name": "Win", "base_distro": "windows:11"}),
        _post(as_member, f"{RECIPES}{recipe.id}/duplicate/"),
        _patch(as_member, f"{RECIPES}{recipe.id}/", {"name": "y"}),
        as_member.post(f"{RECIPES}{recipe.id}/activate/"),
        _post(as_member, _builds_url(recipe), {"runner_id": str(runner.id)}),
    ]

    for response in responses:
        assert response.status_code == 403
        assert response.json() == {
            "detail": "Admin role required",
            "code": "forbidden",
            "gaps": None,
        }
    recipe.refresh_from_db()
    assert (recipe.name, recipe.status) == ("Recipe", ImageDefinition.Status.ACTIVE)
    assert ImageDefinition.objects.count() == count


def test_duplicate_copies_visible_recipes_under_unique_names(
    as_admin, recipe, organization
):
    source = ImageDefinition.objects.create(
        name="Global Python", organization=None, packages=["python3"]
    )
    url = f"{RECIPES}{recipe.id}/duplicate/"

    copied = _post(as_admin, f"{RECIPES}{source.id}/duplicate/")
    names = [_post(as_admin, url).json()["name"] for _ in range(2)]
    renamed = _post(as_admin, url, {"name": "  Fresh  "})
    blank = _post(as_admin, url, {"name": "   "})
    foreign = ImageDefinition.objects.create(organization=create_org(), name="Far")
    unknown = _post(as_admin, f"{RECIPES}{foreign.id}/duplicate/")

    assert copied.status_code == 201
    assert copied.json()["organization_id"] == str(organization.id)
    assert copied.json()["is_standard"] is False
    assert ImageDefinition.objects.get(id=copied.json()["id"]).packages == ["python3"]
    assert names == ["Recipe (Copy)", "Recipe (Copy 2)"]
    assert renamed.json()["name"] == "Fresh"
    assert blank.status_code == 400
    assert blank.json()["code"] == "validation_error"
    assert unknown.status_code == 404
    assert unknown.json()["detail"] == "Image definition not found"


def test_update_and_activate_own_recipes_only(as_admin, recipe):
    updated = _patch(
        as_admin,
        f"{RECIPES}{recipe.id}/",
        {"description": "Updated", "packages": ["git"]},
    )
    ImageDefinition.objects.filter(pk=recipe.id).update(status="deactivated")
    activated = as_admin.post(f"{RECIPES}{recipe.id}/activate/")
    global_recipe = ImageDefinition.objects.create(
        name="Global", organization=None, status="deactivated"
    )
    hijacked = _patch(as_admin, f"{RECIPES}{global_recipe.id}/", {"name": "Hijacked"})
    reactivated = as_admin.post(f"{RECIPES}{global_recipe.id}/activate/")

    assert updated.status_code == 200
    recipe.refresh_from_db()
    assert (recipe.name, recipe.description, recipe.packages) == (
        "Recipe",
        "Updated",
        ["git"],
    )
    assert activated.json()["status"] == "active"
    assert hijacked.status_code == reactivated.status_code == 404
    global_recipe.refresh_from_db()
    assert (global_recipe.name, global_recipe.status) == ("Global", "deactivated")


def test_activating_a_recipe_deleted_meanwhile_answers_not_found(
    as_admin, recipe, monkeypatch
):
    """The recipe vanished between activation and the re-read: 404, not 500."""
    from asgiref.sync import sync_to_async

    from apps.runners.services.composition import get_runner_service

    async def delete_instead(definition_id: object) -> None:
        await sync_to_async(ImageDefinition.objects.filter(pk=definition_id).delete)()

    ImageDefinition.objects.filter(pk=recipe.id).update(status="deactivated")
    monkeypatch.setattr(
        get_runner_service().image_lifecycle,
        "activate_image_definition",
        delete_instead,
    )
    response = as_admin.post(f"{RECIPES}{recipe.id}/activate/")
    assert response.status_code == 404
    assert response.json()["detail"] == "Image definition not found"


@pytest.mark.parametrize("target_type", ["definition", "assignment"])
def test_recipe_deletion_uses_the_shared_deletion_api(
    as_admin, as_member, recipe, runner, target_type
):
    build = _build(recipe, runner, ImageBuildJob.Status.FAILED)
    target = recipe if target_type == "definition" else build
    payload = {"target_type": target_type, "target_id": str(target.id)}
    url = "/api/v1/image-instances/deletions/"

    assert _post(as_member, url, payload).status_code == 403
    assert not ImageDeletionRequest.objects.exists()
    response = _post(as_admin, url, payload)

    assert response.status_code == 200
    assert response.json()["phase"] == "waiting_inventory"
    target.refresh_from_db()
    assert target.status == "pending_deletion"


# -- Runner builds -------------------------------------------------------------


def test_runner_builds_are_hidden_from_other_organizations(recipe, runner):
    _build(recipe, runner, build_log="secret log\n")
    outsider_org = create_org()
    outsider = create_member(outsider_org, role="admin")
    client = api_client(outsider, outsider_org, PERMISSIONS)
    own = ImageDefinition.objects.create(organization=outsider_org, name="Own")

    listed = client.get(_builds_url(recipe))
    patched = _patch(client, _builds_url(recipe, runner), {"action": "deactivate"})
    log = client.get(f"{_builds_url(recipe, runner)}log/")
    assigned = _post(client, _builds_url(own), {"runner_id": str(runner.id)})

    assert listed.status_code == log.status_code == 404
    assert listed.json()["detail"] == "Image definition not found"
    assert patched.status_code == 404
    assert patched.json()["detail"] == "Runner image build not found"
    assert assigned.status_code == 404
    assert assigned.json()["detail"] == "Runner not found"
    assert ImageBuildJob.objects.get().status == ImageBuildJob.Status.ACTIVE


def test_runner_build_list_reports_image_instances_and_log_size_only(
    as_member, recipe, runner, organization, admin
):
    built = _build(recipe, runner)
    instance = ImageInstance.objects.create(
        **build_version_fields(runner, build_job=built),
        runner=runner,
        created_by=admin,
        runner_ref="/images/built.qcow2",
        name="Built",
        status=ImageInstance.Status.READY,
    )
    built.current_generation = instance
    built.save(update_fields=["current_generation"])
    log = "x" * 5000 + "\n"
    building = _build(
        recipe,
        create_runner(organization),
        ImageBuildJob.Status.BUILDING,
        build_log=log,
    )
    _build(recipe, create_runner(organization), ImageBuildJob.Status.DELETED)

    response = as_member.get(_builds_url(recipe))

    assert response.status_code == 200
    by_id = {item["id"]: item for item in response.json()}
    assert set(by_id) == {str(built.id), str(building.id)}
    assert by_id[str(built.id)]["image_instance_id"] == str(instance.id)
    assert by_id[str(building.id)]["image_instance_id"] is None
    assert "build_log" not in by_id[str(building.id)]
    assert by_id[str(building.id)]["build_log_size"] == len(log)
    assert not ImageInstance.objects.filter(build_job=building).exists()
    full = as_member.get(f"{_builds_url(recipe, building.runner)}log/")
    assert full.json() == {"build_log": log}
    other = ImageDefinition.objects.create(organization=organization, name="B")
    missing = as_member.get(f"{_builds_url(other, runner)}log/")
    assert missing.json()["detail"] == "Runner image build not found"


def test_global_recipes_are_built_on_own_runners(as_admin, runner, monkeypatch):
    definition = ImageDefinition.objects.create(name="Global QEMU", organization=None)
    build = _build(definition, runner, ImageBuildJob.Status.FAILED)
    lifecycle = _fake_lifecycle(monkeypatch, build)

    listed = as_admin.get(_builds_url(definition))
    rebuilt = _patch(as_admin, _builds_url(definition, runner), {"action": "rebuild"})

    assert [item["id"] for item in listed.json()] == [str(build.id)]
    assert rebuilt.status_code == 200
    lifecycle.trigger_build_job.assert_awaited_once()


def test_assigning_a_runner_starts_a_pending_build(
    as_admin, recipe, runner, monkeypatch
):
    build = _build(recipe, runner, ImageBuildJob.Status.PENDING)
    _fake_lifecycle(monkeypatch, build)

    response = _post(
        as_admin, _builds_url(recipe), {"runner_id": str(runner.id), "activate": True}
    )

    assert response.status_code == 202
    payload = response.json()
    assert (payload["id"], payload["status"]) == (str(build.id), "pending")
    assert payload["image_instance_id"] is None


@pytest.mark.parametrize(
    ("action", "called"),
    [("activate", "activate_build_job"), ("rebuild", "trigger_build_job")],
)
def test_build_actions_activate_or_rebuild(
    as_admin, recipe, runner, monkeypatch, action, called
):
    build = _build(recipe, runner, ImageBuildJob.Status.DEACTIVATED)
    lifecycle = _fake_lifecycle(monkeypatch, build)

    response = _patch(as_admin, _builds_url(recipe, runner), {"action": action})

    assert response.status_code == 200
    assert [
        name
        for name in ("activate_build_job", "trigger_build_job")
        if getattr(lifecycle, name).await_count
    ] == [called]


def test_deactivation_is_normalized_and_unknown_actions_conflict(
    as_admin, recipe, runner
):
    build = _build(recipe, runner)
    url = _builds_url(recipe, runner)

    unknown = _patch(as_admin, url, {"action": "explode"})
    deactivated = _patch(as_admin, url, {"action": " Deactivate "})

    assert unknown.status_code == 409
    assert unknown.json()["detail"] == (
        "action must be one of: deactivate, activate, rebuild"
    )
    assert deactivated.json()["status"] == ImageBuildJob.Status.DEACTIVATED
    build.refresh_from_db()
    assert build.status == ImageBuildJob.Status.DEACTIVATED
    ImageDefinition.objects.filter(pk=recipe.id).update(
        status=ImageDefinition.Status.DELETING
    )
    deleting = _patch(as_admin, url, {"action": "activate"})
    assert deleting.status_code == 409
    assert "deleting" in deleting.json()["detail"]


# -- Guest OS ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        (
            {"base_distro": "windows:11", "packages": ["git && x"]},
            400,
            "invalid_package_id",
        ),
        (
            {"base_distro": "windows:11", "env_vars": {"A B": "1"}},
            400,
            "invalid_env_var_name",
        ),
        ({"base_distro": "windows:10"}, 409, "unsupported_base_distro"),
    ],
)
def test_invalid_recipes_are_rejected_with_a_code(as_admin, body, status, code):
    response = _post(as_admin, RECIPES, {"name": "Invalid", **body})

    assert response.status_code == status, response.content
    assert response.json()["code"] == code
    assert not ImageDefinition.objects.filter(name="Invalid").exists()


def test_recipe_update_validates_against_the_effective_os(as_admin, recipe):
    recipe.packages = ["build-essential", "libc6:amd64"]
    recipe.save()
    url = f"{RECIPES}{recipe.id}/"

    # Unbuilt recipes may switch OS, but the kept packages must fit winget.
    switched = _patch(as_admin, url, {"base_distro": "windows:11"})
    assert switched.json()["code"] == "invalid_package_id"
    switched = _patch(
        as_admin, url, {"base_distro": "windows:11", "packages": ["Git.Git"]}
    )
    assert switched.status_code == 200, switched.content
    assert switched.json()["guest_os"] == "windows"


def test_built_recipe_cannot_change_its_os(as_admin, runner, admin):
    image = create_built_image(runner, admin, base_distro="ubuntu:24.04")
    url = f"{RECIPES}{image.origin_definition_id}/"

    windows = _patch(as_admin, url, {"base_distro": "windows:11", "packages": []})
    ubuntu = _patch(as_admin, url, {"base_distro": "ubuntu:22.04"})

    assert windows.status_code == 409, windows.content
    assert windows.json()["code"] == "image_os_immutable"
    assert ubuntu.status_code == 200


def test_recipes_report_guest_os_and_minimums(as_admin, as_member, recipe):
    response = _post(
        as_admin,
        RECIPES,
        {"name": "Win", "base_distro": "windows:11", "packages": ["Git.Git"]},
    )

    assert response.status_code == 201, response.content
    assert response.json()["guest_os"] == "windows"
    assert response.json()["minimums"] == {
        "vcpus": 2,
        "memory_mb": 4096,
        "disk_size_gb": 64,
    }
    by_id = {entry["id"]: entry for entry in as_member.get(RECIPES).json()}
    assert by_id[str(recipe.id)]["guest_os"] == "linux"
    assert by_id[str(recipe.id)]["minimums"] == {
        "vcpus": 1,
        "memory_mb": 1,
        "disk_size_gb": 1,
    }
    seeded = by_id[str(WINDOWS_11_ID)]
    assert (seeded["name"], seeded["is_standard"], seeded["guest_os"]) == (
        "Windows 11",
        True,
        "windows",
    )
    windows = ImageDefinition.objects.get(id=WINDOWS_11_ID)
    assert windows.packages == ["OpenJS.NodeJS.LTS"]
    assert not ImageBuildJob.objects.filter(image_definition=windows).exists()
