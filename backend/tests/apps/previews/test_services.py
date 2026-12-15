"""Opening previews for whoever may open them and logging browsers into them."""

from __future__ import annotations

import uuid
from urllib.parse import parse_qs, urlsplit

import pytest
from asgiref.sync import async_to_sync

from apps.previews.services import PreviewService
from apps.runners.domain.previews import PreviewRef
from apps.runners.models.workspaces import WorkspaceProcess
from common.exceptions import ConflictError, NotFoundError
from common.tickets import PREVIEW_TICKETS
from common.workspace_sharing import WorkspaceSharing
from tests.apps.previews.conftest import PREVIEW_DOMAIN, PreviewWorld, share

pytestmark = pytest.mark.django_db


def open_preview(world: PreviewWorld, process: str, user=None):
    return async_to_sync(PreviewService().open)(
        world.workspace.id,
        process,
        user=user or world.owner,
        organization_id=world.org.id,
    )


def test_owners_open_previews_of_persistent_processes(preview_world):
    api = WorkspaceProcess.objects.create(
        workspace=preview_world.workspace, name="api", command="x", kind="persistent"
    )
    opened = open_preview(preview_world, "api")
    assert opened.url == f"https://{opened.key}.{PREVIEW_DOMAIN}/"
    assert (opened.process_id, opened.process_name) == (api.id, "api")
    assert open_preview(preview_world, "api").key == opened.key


def test_strangers_temps_and_disabled_previews_open_nothing(preview_world, settings):
    with pytest.raises(NotFoundError):
        open_preview(preview_world, "web", user=preview_world.stranger)
    WorkspaceProcess.objects.create(
        workspace=preview_world.workspace,
        name="helper",
        command="x",
        kind="temp",
        session_id=uuid.uuid4(),
    )
    with pytest.raises(NotFoundError):
        open_preview(preview_world, "helper")
    settings.PREVIEW_DOMAIN = ""
    with pytest.raises(ConflictError, match="not set up"):
        open_preview(preview_world, "web")


def test_a_full_port_pool_is_a_conflict(preview_world, settings):
    settings.PREVIEW_DOMAIN = ""
    settings.PREVIEW_PORTS = "8100"
    WorkspaceProcess.objects.create(
        workspace=preview_world.workspace,
        name="busy",
        command="x",
        kind="persistent",
        preview_port=8100,
    )
    with pytest.raises(ConflictError, match="preview port"):
        open_preview(preview_world, "web")


def test_entry_urls_carry_a_single_use_ticket_to_the_preview(preview_world):
    entry = PreviewService().entry(
        preview_world.key,
        "//evil.example/x",
        user_id=preview_world.owner.id,
        organization_id=preview_world.org.id,
    )
    url = urlsplit(entry.url)
    assert (url.scheme, url.netloc, url.path) == (
        "https",
        preview_world.host,
        "/__opencuria/auth",
    )
    query = parse_qs(url.query)
    assert query["path"] == ["/"]
    assert entry.expires_in == PREVIEW_TICKETS.ticket_max_age
    target = PreviewService().find(PreviewRef(key=preview_world.key))
    assert target is not None
    assert PreviewService.redeem(target, query["ticket"][0]) == preview_world.owner.id
    assert PreviewService.redeem(target, query["ticket"][0]) is None


def test_entry_urls_are_only_for_the_owner_in_their_organization(preview_world):
    service = PreviewService()
    for user_id, org_id in (
        (preview_world.stranger.id, preview_world.org.id),
        (preview_world.owner.id, uuid.uuid4()),
    ):
        with pytest.raises(NotFoundError):
            service.entry(
                preview_world.key, "/", user_id=user_id, organization_id=org_id
            )
    with pytest.raises(NotFoundError):
        service.entry(
            "unknownkey234567",
            "/",
            user_id=preview_world.owner.id,
            organization_id=preview_world.org.id,
        )


def test_cookies_log_in_the_owner_only(preview_world):
    service = PreviewService()
    target = service.find(PreviewRef(key=preview_world.key))
    assert target is not None
    header = service.login_cookie(target, preview_world.owner.id)
    name, value = header.split(";", 1)[0].split("=", 1)
    assert name == "__Host-opencuria_preview"
    assert service.cookie_user(target, [(b"cookie", f"{name}={value}".encode())]) == (
        preview_world.owner.id
    )
    assert service.cookie_user(target, []) is None
    assert service.may_open(target, preview_world.owner.id, None)
    assert not service.may_open(target, preview_world.stranger.id, None)


def test_members_open_previews_of_workspaces_shared_with_them(preview_world):
    member = preview_world.stranger
    service = PreviewService()
    target = service.find(PreviewRef(key=preview_world.key))
    assert target is not None
    share(preview_world, WorkspaceSharing.PREVIEWS)

    assert service.may_open(target, member.id, preview_world.org.id)
    assert open_preview(preview_world, "web", user=member).key == preview_world.key
    entry = service.entry(
        preview_world.key, "/", user_id=member.id, organization_id=preview_world.org.id
    )
    ticket = parse_qs(urlsplit(entry.url).query)["ticket"][0]
    assert PreviewService.redeem(target, ticket) == member.id
    # Another organization's id never opens it, shared or not.
    assert not service.may_open(target, member.id, uuid.uuid4())


def test_private_workspaces_and_inactive_members_open_no_shared_previews(
    preview_world,
):
    member = preview_world.stranger
    service = PreviewService()
    target = service.find(PreviewRef(key=preview_world.key))
    assert target is not None
    share(preview_world, WorkspaceSharing.MANAGE)
    assert service.may_open(target, member.id, None)

    share(preview_world, WorkspaceSharing.PRIVATE)
    assert not service.may_open(target, member.id, None)
    with pytest.raises(NotFoundError):
        open_preview(preview_world, "web", user=member)
    with pytest.raises(NotFoundError):
        service.entry(
            preview_world.key,
            "/",
            user_id=member.id,
            organization_id=preview_world.org.id,
        )

    share(preview_world, WorkspaceSharing.PREVIEWS)
    type(member).objects.filter(id=member.id).update(is_active=False)
    assert not service.may_open(target, member.id, None)


def test_port_views_have_entry_urls_and_logins_of_their_own(preview_world):
    service = PreviewService()
    entry = service.entry(
        f"{preview_world.key}-8000",
        "/admin/",
        user_id=preview_world.owner.id,
        organization_id=preview_world.org.id,
    )
    url = urlsplit(entry.url)
    assert url.netloc == f"{preview_world.key}-8000.preview.oc.test"
    view = service.find(PreviewRef(key=preview_world.key, view=8000))
    pages = service.find(PreviewRef(key=preview_world.key))
    assert view is not None
    assert pages is not None
    assert view.label == f"{preview_world.key}-8000"
    assert service.view_of(pages, 8000) == view
    assert service.view_of(view, None) == pages
    ticket = parse_qs(url.query)["ticket"][0]
    # A port view's ticket and cookie never open the preview's pages.
    assert PreviewService.redeem(pages, ticket) is None
    assert PreviewService.redeem(view, ticket) == preview_world.owner.id
    name, value = (
        service.login_cookie(view, preview_world.owner.id).split(";")[0].split("=", 1)
    )
    cookie = [(b"cookie", f"{name}={value}".encode())]
    assert service.cookie_user(view, cookie) == preview_world.owner.id
    assert service.cookie_user(pages, cookie) is None
    with pytest.raises(NotFoundError):
        service.entry(
            "not a label",
            "/",
            user_id=preview_world.owner.id,
            organization_id=preview_world.org.id,
        )


def test_port_mode_has_no_port_views(preview_world, settings):
    settings.PUBLIC_URL = "http://10.0.0.5"
    settings.PREVIEW_DOMAIN = ""
    settings.PREVIEW_PORTS = "8100-8101"
    service = PreviewService()
    assert service.find(PreviewRef(key=preview_world.key, view=8000)) is None
    pages = service.find(PreviewRef(key=preview_world.key))
    assert pages is not None
    assert service.view_of(pages, 8000) is None
