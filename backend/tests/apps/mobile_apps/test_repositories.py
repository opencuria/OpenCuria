"""Tests for apps, versions, version files and their content-addressed blobs."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import replace
from typing import Any

import pytest

from apps.mobile_apps.models import App, AppBlob, AppFile, AppVersion
from apps.mobile_apps.repositories import AppRepository, NewVersion
from tests.apps.mobile_apps.conftest import AppWorld

pytestmark = pytest.mark.django_db


def _blob(content: bytes) -> AppBlob:
    return AppRepository.ensure_blob(
        hashlib.sha256(content).hexdigest(),
        hashlib.md5(content, usedforsecurity=False).hexdigest(),
        content,
    )


def _new(world: AppWorld, **changes: object) -> NewVersion:
    bundle = _blob(b"bundle")
    new = NewVersion(
        organization_id=world.org.id,
        owner_id=world.owner.id,
        workspace_id=world.workspace.id,
        slug="todo",
        name="Todo",
        project_path="/workspace/todo",
        version_name="1.0.0",
        sdk_version="57.0.0",
        notes="",
        expo_config={"name": "Todo"},
        icon=None,
        files=[("android", "bundle", "", "js", bundle)],
    )
    return replace(new, **changes)


def test_blobs_are_stored_once_by_content(app_world: AppWorld) -> None:
    """The same content returns the same row; the file is fanned out by hash."""
    first = _blob(b"same content")
    again = _blob(b"same content")

    assert again.sha256 == first.sha256
    assert AppBlob.objects.count() == 1
    assert first.file.name == f"apps/blobs/{first.sha256[:2]}/{first.sha256}"
    with first.file.open("rb") as handle:
        assert handle.read() == b"same content"
    assert str(first) == first.sha256


def test_a_blob_whose_file_vanished_is_stored_again(app_world: AppWorld) -> None:
    """A row without its file gets the content back."""
    blob = _blob(b"restored")
    blob.file.storage.delete(blob.file.name)

    restored = _blob(b"restored")

    assert restored.file.storage.exists(restored.file.name)


def test_versions_are_numbered_per_app_and_update_the_app(app_world: AppWorld) -> None:
    """Publishing again appends the next number and renames the app."""
    first = AppRepository.create_version(_new(app_world))
    second = AppRepository.create_version(
        _new(app_world, name="Todo 2", version_name="1.1.0")
    )

    assert (first.number, second.number) == (1, 2)
    assert first.app_id == second.app_id
    app = App.objects.get(id=first.app_id)
    assert app.name == "Todo 2"
    assert str(app) == "todo"
    assert str(second) == "1.1.0 (#2)"
    assert [str(f) for f in AppFile.objects.filter(version=second)] == [
        "android bundle"
    ]


def test_apps_are_scoped_to_their_owner(app_world: AppWorld) -> None:
    """Another user's app with the same slug is a different app."""
    mine = AppRepository.create_version(_new(app_world))
    theirs = AppRepository.create_version(
        _new(app_world, owner_id=app_world.stranger.id)
    )

    assert mine.app_id != theirs.app_id
    assert [
        app.id for app in AppRepository.list_owned(app_world.org.id, app_world.owner.id)
    ] == [mine.app_id]
    assert (
        AppRepository.get_owned(theirs.app_id, app_world.org.id, app_world.owner.id)
        is None
    )


def test_version_blobs_are_served_only_for_their_version(app_world: AppWorld) -> None:
    """Files and icons of a version; nothing of another version."""
    icon = _blob(b"icon")
    first = AppRepository.create_version(_new(app_world, icon=icon))
    later = _blob(b"bundle-2")
    second = AppRepository.create_version(
        _new(app_world, files=[("ios", "bundle", "", "js", later)])
    )

    assert AppRepository.blob_in_version(first.id, icon.sha256) == icon
    assert AppRepository.blob_in_version(second.id, later.sha256) == later
    assert AppRepository.blob_in_version(first.id, later.sha256) is None
    assert AppRepository.blob_in_version(second.id, icon.sha256) is None
    assert AppRepository.version_platforms([first.id, second.id]) == {
        first.id: {"android": len(b"bundle")},
        second.id: {"ios": len(b"bundle-2")},
    }


def test_old_versions_and_unreferenced_blobs_are_removed(
    app_world: AppWorld, django_capture_on_commit_callbacks: Any
) -> None:
    """Retention keeps the newest versions; orphaned blobs lose row and file."""
    old = _blob(b"old-bundle")
    AppRepository.create_version(
        _new(app_world, files=[("android", "bundle", "", "js", old)])
    )
    AppRepository.create_version(_new(app_world))
    newest = AppRepository.create_version(_new(app_world))

    assert AppRepository.delete_versions_beyond(newest.app_id, 2) > 0
    assert AppRepository.delete_versions_beyond(newest.app_id, 2) == 0
    assert list(
        AppVersion.objects.filter(app_id=newest.app_id)
        .order_by("number")
        .values_list("number", flat=True)
    ) == [2, 3]
    with django_capture_on_commit_callbacks(execute=True):
        assert AppRepository.delete_unreferenced_blobs() == 1
    assert not AppBlob.objects.filter(sha256=old.sha256).exists()
    assert not old.file.storage.exists(old.file.name)
    assert AppBlob.objects.filter(sha256=_blob(b"bundle").sha256).exists()


def test_deleting_an_app_removes_its_versions(app_world: AppWorld) -> None:
    """Versions and their files go with the app."""
    version = AppRepository.create_version(_new(app_world))
    app = App.objects.get(id=version.app_id)

    AppRepository.delete_app(app)

    assert not AppVersion.objects.exists()
    assert not AppFile.objects.exists()
    assert AppRepository.get_version(version.app_id, version.id) is None
    assert AppRepository.get_version(uuid.uuid4(), uuid.uuid4()) is None
