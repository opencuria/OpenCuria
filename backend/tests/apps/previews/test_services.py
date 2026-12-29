"""Opening previews for whoever may open them and logging browsers into them."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

import pytest
from asgiref.sync import async_to_sync

from apps.accounts.services.sessions import LoginSessionService
from apps.harness.browser.local_login_files import LookupShell
from apps.harness.browser.local_logins import TestLogin, TestLoginFile
from apps.previews.services import PreviewService
from apps.runners.domain.previews import PreviewRef
from apps.runners.models.workspaces import WorkspaceProcess
from common.exceptions import ConflictError, NotFoundError
from common.tickets import PREVIEW_TICKETS, EntryGrant
from common.workspace_sharing import WorkspaceSharing
from tests.apps.accounts.factories import login_grant
from tests.apps.harness.support.fakes import FakeAccessor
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
    grant = login_grant(preview_world.owner)
    entry = PreviewService().entry(
        preview_world.key,
        "//evil.example/x",
        grant=grant,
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
    assert PreviewService.redeem(target, query["ticket"][0]) == grant
    assert PreviewService.redeem(target, query["ticket"][0]) is None


def test_tickets_and_cookies_end_with_their_login_session(preview_world):
    service = PreviewService()
    target = service.find(PreviewRef(key=preview_world.key))
    assert target is not None
    grant = login_grant(preview_world.owner)
    other_device = login_grant(preview_world.owner)
    entry = service.entry(
        preview_world.key, "/", grant=grant, organization_id=preview_world.org.id
    )
    ticket = parse_qs(urlsplit(entry.url).query)["ticket"][0]
    name, value = service.login_cookie(target, grant).split(";")[0].split("=", 1)
    cookie = [(b"cookie", f"{name}={value}".encode())]
    other = service.login_cookie(target, other_device).split(";")[0].split("=", 1)
    other_cookie = [(b"cookie", f"{other[0]}={other[1]}".encode())]
    assert service.cookie_grant(target, cookie) == grant

    LoginSessionService().end(preview_world.owner, _session_id(grant))

    assert service.cookie_grant(target, cookie) is None
    assert PreviewService.redeem(target, ticket) is None
    # The user's other devices stay logged in.
    assert service.cookie_grant(target, other_cookie) == other_device


def _session_id(grant: EntryGrant) -> uuid.UUID:
    return uuid.UUID(grant.session.removeprefix("s:"))


def test_entry_urls_are_only_for_the_owner_in_their_organization(preview_world):
    service = PreviewService()
    for user, org_id in (
        (preview_world.stranger, preview_world.org.id),
        (preview_world.owner, uuid.uuid4()),
    ):
        with pytest.raises(NotFoundError):
            service.entry(
                preview_world.key, "/", grant=login_grant(user), organization_id=org_id
            )
    with pytest.raises(NotFoundError):
        service.entry(
            "unknownkey234567",
            "/",
            grant=login_grant(preview_world.owner),
            organization_id=preview_world.org.id,
        )


def test_cookies_log_in_the_owner_only(preview_world):
    service = PreviewService()
    target = service.find(PreviewRef(key=preview_world.key))
    assert target is not None
    grant = login_grant(preview_world.owner)
    header = service.login_cookie(target, grant)
    name, value = header.split(";", 1)[0].split("=", 1)
    assert name == "__Host-opencuria_preview"
    assert service.cookie_grant(target, [(b"cookie", f"{name}={value}".encode())]) == (
        grant
    )
    assert service.cookie_grant(target, []) is None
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
    grant = login_grant(member)
    entry = service.entry(
        preview_world.key, "/", grant=grant, organization_id=preview_world.org.id
    )
    ticket = parse_qs(urlsplit(entry.url).query)["ticket"][0]
    assert PreviewService.redeem(target, ticket) == grant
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
            grant=login_grant(member),
            organization_id=preview_world.org.id,
        )

    share(preview_world, WorkspaceSharing.PREVIEWS)
    type(member).objects.filter(id=member.id).update(is_active=False)
    assert not service.may_open(target, member.id, None)


def test_port_views_have_entry_urls_and_logins_of_their_own(preview_world):
    service = PreviewService()
    grant = login_grant(preview_world.owner)
    entry = service.entry(
        f"{preview_world.key}-8000",
        "/admin/",
        grant=grant,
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
    assert PreviewService.redeem(view, ticket) == grant
    name, value = service.login_cookie(view, grant).split(";")[0].split("=", 1)
    cookie = [(b"cookie", f"{name}={value}".encode())]
    assert service.cookie_grant(view, cookie) == grant
    assert service.cookie_grant(pages, cookie) is None
    with pytest.raises(NotFoundError):
        service.entry(
            "not a label",
            "/",
            grant=grant,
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


@dataclass
class OriginFinder:
    """The test-login files of a local origin; records each lookup."""

    error: Exception | None = None
    lookups: list[tuple[uuid.UUID, str]] = field(
        default_factory=list[tuple[uuid.UUID, str]]
    )

    async def for_origin(
        self, shell: LookupShell, workspace_id: uuid.UUID, origin: str
    ) -> list[TestLoginFile]:
        self.lookups.append((workspace_id, origin))
        if self.error is not None:
            raise self.error
        login = TestLogin("Admin", origin, "admin@example.com", "admin")
        return [
            TestLoginFile("/workspace/app", (login,), (), True),
            TestLoginFile("/workspace/other"),
        ]


def preview_service(finder: OriginFinder) -> PreviewService:
    async def accessor(_runners: object, workspace_id: str) -> FakeAccessor:
        return FakeAccessor(workspace_id)

    return PreviewService(finder=finder, accessor=accessor)


def test_lists_the_test_logins_of_the_port_a_preview_page_shows(preview_world):
    finder = OriginFinder()
    service = preview_service(finder)

    found = async_to_sync(service.test_logins)(
        f"{preview_world.key}-8000",
        8000,
        user_id=preview_world.owner.id,
        organization_id=preview_world.org.id,
    )

    assert found.origin == "http://localhost:8000"
    assert [file.root for file in found.files] == ["/workspace/app"]
    assert finder.lookups == [(preview_world.workspace.id, "http://localhost:8000")]


def test_members_a_workspace_is_shared_with_for_previews_see_its_test_logins(
    preview_world,
):
    finder = OriginFinder()
    service = preview_service(finder)

    def ask(label: str = ""):
        return async_to_sync(service.test_logins)(
            label or preview_world.key,
            5173,
            user_id=preview_world.stranger.id,
            organization_id=preview_world.org.id,
        )

    with pytest.raises(NotFoundError):
        ask()
    with pytest.raises(NotFoundError):
        ask("not a label")
    assert finder.lookups == []
    share(preview_world, WorkspaceSharing.PREVIEWS)
    assert ask().origin == "http://localhost:5173"
