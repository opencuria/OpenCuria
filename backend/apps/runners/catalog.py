"""Global image recipes, seeded after every ``migrate``.

Staff may edit these rows in the Django admin, so a recipe is only created when
neither its id nor its global name exists. Seeding never builds an image; an
admin builds a recipe on a runner.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from django.apps import AppConfig
from django.apps import apps as installed_apps
from django.apps.registry import Apps

from .repositories.images import ImageCatalogRepository


@dataclass(frozen=True)
class ImageDefinitionSeed:
    """One global image recipe of the catalog."""

    id: uuid.UUID
    name: str
    base_distro: str
    packages: list[str] = field(default_factory=list)
    custom_init_script: str = ""


UBUNTU_24_04_ID = uuid.UUID("2025335b-0e41-4baf-89b9-a7281a4fd62f")
WINDOWS_11_ID = uuid.UUID("6a13aa67-7bed-4d24-b258-6c7d525f7f02")

IMAGE_DEFINITIONS = (
    ImageDefinitionSeed(
        id=UBUNTU_24_04_ID,
        name="Ubuntu 24.04",
        base_distro="ubuntu:24.04",
        packages=["python3", "git"],
        custom_init_script=(
            "#!/bin/bash\n"
            "\n"
            'echo "=== Installing Node.js 22.x ==="\n'
            "curl -fsSL https://deb.nodesource.com/setup_22.x | bash -\n"
            "apt-get install -y nodejs"
        ),
    ),
    ImageDefinitionSeed(
        id=WINDOWS_11_ID,
        name="Windows 11",
        base_distro="windows:11",
        packages=["OpenJS.NodeJS.LTS"],
    ),
)


def seed(
    sender: AppConfig, *, using: str, apps: Apps = installed_apps, **kwargs: Any
) -> None:
    """``post_migrate`` receiver; ``flush`` sends no ``apps`` (global registry)."""
    if apps.all_models[sender.label]:  # Empty once migrated back to zero.
        ImageCatalogRepository.create_missing(IMAGE_DEFINITIONS, using=using)
