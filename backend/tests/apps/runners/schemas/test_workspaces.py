"""Workspace REST inputs: clone URLs, desktop geometry and desktop request options."""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError

from apps.runners.domain.desktop import DEFAULT_DESKTOP_HEIGHT, DEFAULT_DESKTOP_WIDTH
from apps.runners.schemas.workspaces import (
    DesktopClipboardReadIn,
    DesktopViewerIntentIn,
    WorkspaceCreateIn,
    WorkspaceUpdateIn,
)

IMAGE = uuid.uuid4()


def test_a_new_workspace_gets_the_default_desktop_and_checked_repositories():
    created = WorkspaceCreateIn(
        name="api", image_instance_id=IMAGE, repos=[" git@github.com:acme/api.git "]
    )
    assert created.repos == ["git@github.com:acme/api.git"]
    assert (created.desktop_width, created.desktop_height) == (
        DEFAULT_DESKTOP_WIDTH,
        DEFAULT_DESKTOP_HEIGHT,
    )
    with pytest.raises(ValidationError, match="embedded credentials"):
        WorkspaceCreateIn(
            name="api",
            image_instance_id=IMAGE,
            repos=["https://user:token@github.com/acme/api.git"],
        )


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"desktop_width": 1921}, "Width must be an even number"),
        ({"desktop_height": 400}, "Height must be between 600 and 2160"),
    ],
)
def test_desktop_sizes_are_checked_on_create_and_update(fields, message):
    with pytest.raises(ValidationError, match=message):
        WorkspaceCreateIn(name="api", image_instance_id=IMAGE, **fields)
    with pytest.raises(ValidationError, match=message):
        WorkspaceUpdateIn(**fields)


def test_an_update_leaves_unset_sizes_alone():
    update = WorkspaceUpdateIn(name="renamed")
    assert (update.desktop_width, update.desktop_height) == (None, None)
    assert WorkspaceUpdateIn(desktop_width=1280).desktop_width == 1280


def test_selection_copies_may_add_shift_but_shift_alone_is_refused():
    assert DesktopClipboardReadIn().model_dump() == {
        "copy_selection": False,
        "shift": False,
    }
    assert DesktopClipboardReadIn(copy_selection=True, shift=True).shift
    with pytest.raises(ValidationError, match="shift requires copy_selection"):
        DesktopClipboardReadIn(shift=True)
    for invalid in ({"copy_selection": "true"}, {"paste": True}):
        with pytest.raises(ValidationError):
            DesktopClipboardReadIn.model_validate(invalid)


def test_viewer_intents_need_a_positive_integer_revision():
    client = uuid.uuid4()
    assert DesktopViewerIntentIn(viewer_client_id=client, intent_revision=1)
    for revision in (0, -1, "2", 1.0):
        with pytest.raises(ValidationError, match="intent_revision"):
            DesktopViewerIntentIn.model_validate(
                {"viewer_client_id": str(client), "intent_revision": revision}
            )
