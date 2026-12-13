"""Publishing apps: versions, file dedupe, slugs and retention."""

from __future__ import annotations

from apps.mobile_apps.models import App, AppBlob
from apps.mobile_apps.services.published_apps import (
    VERSION_RETENTION,
)
from tests.apps.mobile_apps.publish_fixtures import publish, sha


def test_publishing_twice_adds_a_version_and_dedupes_files(app_world):
    first = publish(app_world, notes="First build")
    second = publish(app_world, version="1.1.0", bundle=b"bundle-android-2")

    assert first.version.app_id == second.version.app_id
    assert (first.version.number, second.version.number) == (1, 2)
    app = App.objects.get(id=first.version.app_id)
    assert (app.name, app.slug, app.project_path) == ("Todo", "todo", "/workspace/todo")
    assert app.workspace_id == app_world.workspace.id
    # bundle-android, bundle-ios, logo, icon + the second android bundle.
    assert AppBlob.objects.count() == 5
    assert second.warnings == ()


def test_slugs_are_scoped_per_owner(app_world):
    mine = publish(app_world)
    theirs = publish(app_world, owner=app_world.stranger)
    assert mine.version.app_id != theirs.version.app_id
    assert theirs.version.number == 1


def test_old_versions_and_their_files_are_pruned(app_world):
    for index in range(VERSION_RETENTION + 2):
        publish(app_world, bundle=f"android-{index}".encode())
    app = App.objects.get()
    numbers = list(app.versions.values_list("number", flat=True))
    assert numbers == list(range(VERSION_RETENTION + 2, 2, -1))
    assert not AppBlob.objects.filter(sha256=sha(b"android-0")).exists()
    assert AppBlob.objects.filter(sha256=sha(b"android-6")).exists()
