"""The desktop viewer's login menu: what fits the active tab, and filling it."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from unittest.mock import Mock

import pytest
from asgiref.sync import sync_to_async

from apps.accounts.models import User
from apps.credentials.domain import WebsiteLoginInput
from apps.credentials.models import Credential, CredentialService, CredentialUsage
from apps.credentials.services.catalog import WEBSITE_LOGIN_SERVICE_ID
from apps.credentials.services.credentials import CredentialSvc
from apps.credentials.services.service_definitions import (
    OrgCredentialServiceActivationSvc,
)
from apps.harness.browser.local_login_files import LookupShell
from apps.harness.browser.local_logins import TestLogin, TestLoginFile
from apps.harness.browser.login_menu import DesktopFill, LoginMenuService
from apps.organizations.models import Organization
from apps.runners.exceptions import WorkspaceNotFoundError
from apps.runners.models.workspaces import Workspace
from common.exceptions import ConflictError
from tests.apps.harness.browser.devtools_fixtures import FakeDevTools, LoginTab
from tests.apps.runners.factories import (
    create_member,
    create_org,
    create_runner,
    create_user,
    create_workspace,
)
from tests.apps.runners.services.domains.desktop_fixtures import input_service

pytestmark = pytest.mark.django_db(transaction=True)
VIEWER = uuid.UUID("00000000-0000-4000-8000-000000000002")
LOCAL = "http://localhost:5173"
APP = TestLoginFile(
    "/workspace/app",
    (TestLogin("Admin", LOCAL, "admin@example.com", "admin", "Role admin"),),
    ("Login 2: name is missing",),
    True,
)


@dataclass
class Finder:
    """The app's test-login files; records which lookups ran."""

    files: list[TestLoginFile] = field(default_factory=lambda: [APP])
    calls: list[str] = field(default_factory=list[str])

    async def for_origin(
        self, shell: LookupShell, workspace_id: uuid.UUID, origin: str
    ) -> list[TestLoginFile]:
        self.calls.append(origin)
        return [
            TestLoginFile(file.root, file.matching(origin), file.errors, file.present)
            for file in self.files
        ]

    async def everywhere(
        self, shell: LookupShell, workspace_id: uuid.UUID
    ) -> list[TestLoginFile]:
        self.calls.append("everywhere")
        return [*self.files, TestLoginFile("/workspace/other")]


@dataclass
class World:
    """A workspace with a GitHub website login, its owner and the fakes."""

    organization: Organization
    workspace: Workspace
    owner: User
    github: Credential
    menu: LoginMenuService
    finder: Finder
    gateway: Mock
    tab: LoginTab
    devtools: FakeDevTools


@pytest.fixture
def world(db, monkeypatch) -> World:
    organization = create_org()
    OrgCredentialServiceActivationSvc().activate_global_services(organization.id)
    owner = create_member(organization, create_user("owner"))
    workspace = create_workspace(
        runner=create_runner(organization), created_by=owner, name="dev"
    )
    github = CredentialSvc().create_personal_credential(
        service_id=CredentialService.objects.get(id=WEBSITE_LOGIN_SERVICE_ID).id,
        name="GitHub",
        value=WebsiteLoginInput(
            username="octo",
            password="gh-secret",
            allowed_origins=("https://github.com",),
        ),
        user=owner,
        org_id=organization.id,
    )
    workspace.credentials.set([github])
    service, gateway = input_service(workspace.id, monkeypatch)
    tab = LoginTab(origin=LOCAL)
    devtools = FakeDevTools(tab.answer)
    finder = Finder()

    async def accessor(_service: object, workspace_id: str):
        assert workspace_id == str(workspace.id)
        return devtools.accessor()

    menu = LoginMenuService(runners=lambda: service, finder=finder, accessor=accessor)
    return World(
        organization, workspace, owner, github, menu, finder, gateway, tab, devtools
    )


def _org(world: World) -> uuid.UUID:
    return world.organization.id


async def _offer(world: World, user=None):
    return await world.menu.desktop_logins(
        world.workspace.id, user=user or world.owner, organization_id=_org(world)
    )


async def _fill(
    world: World,
    *,
    origin: str,
    test_login: str = "",
    credential_id: uuid.UUID | None = None,
):
    return await world.menu.fill(
        world.workspace.id,
        DesktopFill(VIEWER, origin, test_login, credential_id),
        user=world.owner,
        organization_id=_org(world),
    )


def _fills(devtools: FakeDevTools) -> list[tuple[str, str]]:
    return [
        (c.params["arguments"][0]["value"], c.params["arguments"][1]["value"])
        for c in devtools.commands
        if c.method == "Runtime.callFunctionOn" and "arguments" in c.params
    ]


async def test_offers_the_apps_test_logins_on_a_local_tab(world: World) -> None:
    offer = await _offer(world)

    assert offer.origin == LOCAL
    assert [f.root for f in offer.test_files] == ["/workspace/app"]
    assert [login.name for login in offer.test_files[0].logins] == ["Admin"]
    assert offer.test_files[0].errors == ("Login 2: name is missing",)
    assert offer.website_logins == []
    assert world.finder.calls == [LOCAL]


async def test_offers_website_logins_by_name_and_user_name_only(world: World) -> None:
    world.tab.origin = "https://github.com"

    offer = await _offer(world)

    assert offer.origin == "https://github.com"
    assert [(o.name, o.username) for o in offer.website_logins] == [("GitHub", "octo")]
    assert offer.test_files == []
    # Test logins are never looked up for other sites.
    assert world.finder.calls == []


async def test_offers_nothing_without_a_browser_or_tab(world: World) -> None:
    world.devtools.down = True

    offer = await _offer(world)

    assert (offer.origin, offer.test_files, offer.website_logins) == (None, [], [])


async def test_lists_every_existing_test_login_file_of_the_workspace(
    world: World,
) -> None:
    files = await world.menu.workspace_test_logins(
        world.workspace.id, user=world.owner, organization_id=_org(world)
    )

    assert [f.root for f in files] == ["/workspace/app"]


async def test_members_who_may_not_use_the_workspace_see_nothing(world: World) -> None:
    stranger = await sync_to_async(create_member)(
        world.organization, create_user("stranger")
    )

    with pytest.raises(WorkspaceNotFoundError):
        await _offer(world, stranger)
    with pytest.raises(WorkspaceNotFoundError):
        await world.menu.workspace_test_logins(
            world.workspace.id, user=stranger, organization_id=_org(world)
        )
    assert world.devtools.commands == []


async def test_fills_a_test_login_while_the_user_holds_the_input(world: World) -> None:
    result = await _fill(world, origin=LOCAL, test_login="admin")

    assert (result.status, result.origin, result.filled) == (
        "filled",
        LOCAL,
        ("username", "password"),
    )
    assert _fills(world.devtools) == [
        ("username", "admin@example.com"),
        ("password", "admin"),
    ]
    ledger = world.gateway.ledger
    assert ledger.calls[-2:] == ["input_acquire", "input_release"]
    assert ledger.owner is None
    # Never submitted: the user signs in.
    assert "Input.dispatchKeyEvent" not in world.devtools.methods()
    assert await sync_to_async(CredentialUsage.objects.count)() == 0


async def test_fills_a_website_login_and_logs_the_use(world: World) -> None:
    world.tab.origin = "https://github.com"

    result = await _fill(
        world, origin="https://github.com", credential_id=world.github.id
    )

    assert result.status == "filled"
    assert ("password", "gh-secret") in _fills(world.devtools)
    use = await sync_to_async(CredentialUsage.objects.get)()
    assert (use.result, use.user_id, use.chat_id, use.workspace_name) == (
        "filled",
        world.owner.id,
        None,
        "dev",
    )


#: A website login by name: the workspace's GitHub login or an unknown one.
GITHUB, UNKNOWN = "github", "unknown"


@pytest.mark.parametrize(
    ("tab", "origin", "test_login", "website", "status"),
    [
        # The tab changed since the menu showed it.
        (
            LoginTab(origin="http://localhost:3000"),
            LOCAL,
            "Admin",
            "",
            "origin_changed",
        ),
        # A test login never goes to another site.
        (
            LoginTab(origin="https://github.com"),
            "https://github.com",
            "Admin",
            "",
            "origin_not_allowed",
        ),
        (LoginTab(origin=LOCAL), LOCAL, "Root", "", "login_not_found"),
        (
            LoginTab(origin=LOCAL, action="https://evil.test"),
            LOCAL,
            "Admin",
            "",
            "origin_not_allowed",
        ),
        # A website login fills only its allowed origins.
        (LoginTab(origin=LOCAL), LOCAL, "", GITHUB, "origin_not_allowed"),
        (LoginTab(origin=LOCAL), LOCAL, "", UNKNOWN, "login_not_found"),
        (LoginTab(origin=LOCAL, fields=[]), LOCAL, "Admin", "", "no_login_form"),
    ],
)
async def test_fills_nothing_where_the_login_does_not_belong(
    world: World,
    tab: LoginTab,
    origin: str,
    test_login: str,
    website: str,
    status: str,
) -> None:
    world.devtools.handler = tab.answer
    credential = {GITHUB: world.github.id, UNKNOWN: uuid.uuid4()}.get(website)

    result = await _fill(
        world, origin=origin, test_login=test_login, credential_id=credential
    )

    assert result.status == status
    assert _fills(world.devtools) == []
    assert world.gateway.ledger.owner is None

    assert result.status == status
    assert _fills(world.devtools) == []
    assert world.gateway.ledger.owner is None


async def test_reports_a_rejected_fill_without_values(world: World) -> None:
    world.devtools.handler = LoginTab(origin=LOCAL, reject_fill=True).answer

    result = await _fill(world, origin=LOCAL, test_login="Admin")

    assert (result.status, result.origin, result.filled) == ("failed", LOCAL, ())
    assert world.gateway.ledger.owner is None


async def test_reports_a_closed_browser_or_one_without_a_tab(world: World) -> None:
    world.devtools.down = True
    assert (await _fill(world, origin=LOCAL, test_login="Admin")).status == (
        "browser_unavailable"
    )

    world.devtools.down = False
    world.devtools.handler = lambda method, params, session: (
        {"targetInfos": []} if method == "Target.getTargets" else {}
    )
    assert (await _fill(world, origin=LOCAL, test_login="Admin")).status == (
        "no_login_form"
    )


async def test_another_users_control_refuses_the_fill(world: World) -> None:
    world.gateway.ledger.busy = True

    with pytest.raises(ConflictError, match="Another user controls the desktop"):
        await _fill(world, origin=LOCAL, test_login="Admin")
    assert world.devtools.commands == []
