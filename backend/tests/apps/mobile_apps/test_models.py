"""Tests for the published app models: identities and uniqueness."""

from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from apps.mobile_apps.models import App, AppBlob, AppFile, AppVersion, blob_upload_to
from tests.apps.mobile_apps.conftest import AppWorld

pytestmark = pytest.mark.django_db


def _app(world: AppWorld, owner_id: int) -> App:
    return App.objects.create(
        organization=world.org, owner_id=owner_id, slug="todo", name="Todo"
    )


def test_blobs_are_stored_under_two_hex_characters_of_their_hash() -> None:
    """256 directories keep any one of them small."""
    blob = AppBlob(sha256="ab" + "0" * 62)

    assert blob_upload_to(blob, "ignored.js") == f"apps/blobs/ab/{blob.sha256}"


def test_a_slug_is_unique_per_owner_and_organization(app_world: AppWorld) -> None:
    """Another owner may use the same slug."""
    _app(app_world, app_world.owner.id)
    _app(app_world, app_world.stranger.id)

    with pytest.raises(IntegrityError), transaction.atomic():
        _app(app_world, app_world.owner.id)


def test_versions_and_their_files_are_unique(app_world: AppWorld) -> None:
    """One number per app; one file per version, platform, kind and key."""
    app = _app(app_world, app_world.owner.id)
    version = AppVersion.objects.create(
        app=app, number=1, version_name="1.0.0", sdk_version="57.0.0"
    )
    blob = AppBlob.objects.create(sha256="c" * 64, md5="d" * 32, size=3)
    AppFile.objects.create(
        version=version, platform="ios", kind="asset", key="k", blob=blob
    )

    with pytest.raises(IntegrityError), transaction.atomic():
        AppVersion.objects.create(
            app=app, number=1, version_name="1.0.1", sdk_version="57.0.0"
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        AppFile.objects.create(
            version=version, platform="ios", kind="asset", key="k", blob=blob
        )
    file_row = AppFile.objects.get()
    assert str(file_row) == "ios asset k"
