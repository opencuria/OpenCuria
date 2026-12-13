"""Global image recipes are seeded once and never overwrite staff edits."""

from __future__ import annotations

import pytest
from django.apps import apps
from django.apps.registry import Apps

from apps.runners.models.images import ImageDefinition
from apps.runners.services.catalog import (
    IMAGE_DEFINITIONS,
    UBUNTU_24_04_ID,
    WINDOWS_11_ID,
    seed,
)

pytestmark = pytest.mark.django_db

RUNNERS = apps.get_app_config("runners")


def test_the_catalog_recipes_exist_after_migrate():
    ImageDefinition.objects.filter(id__in=[UBUNTU_24_04_ID, WINDOWS_11_ID]).delete()
    seed(RUNNERS, using="default")
    rows = {row.id: row for row in ImageDefinition.objects.filter(organization=None)}
    assert rows[UBUNTU_24_04_ID].base_distro == "ubuntu:24.04"
    assert rows[WINDOWS_11_ID].packages == ["OpenJS.NodeJS.LTS"]
    assert {seed.name for seed in IMAGE_DEFINITIONS} <= {
        row.name for row in rows.values()
    }


def test_staff_edits_and_renamed_global_recipes_are_kept():
    ImageDefinition.objects.filter(id=UBUNTU_24_04_ID).update(packages=["git"])
    ImageDefinition.objects.filter(id=WINDOWS_11_ID).delete()
    ImageDefinition.objects.create(
        organization=None, name="Windows 11", base_distro="windows:11"
    )
    seed(RUNNERS, using="default")
    assert ImageDefinition.objects.get(id=UBUNTU_24_04_ID).packages == ["git"]
    assert not ImageDefinition.objects.filter(id=WINDOWS_11_ID).exists()
    assert (
        ImageDefinition.objects.filter(name="Windows 11", organization=None).count()
        == 1
    )


def test_nothing_is_seeded_once_migrated_back_to_zero():
    ImageDefinition.objects.filter(id=UBUNTU_24_04_ID).delete()
    seed(RUNNERS, using="default", apps=Apps(installed_apps=()))
    assert not ImageDefinition.objects.filter(id=UBUNTU_24_04_ID).exists()
