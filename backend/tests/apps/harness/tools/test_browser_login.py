"""``browser_login``: the backend picks and fills a login; the model sees statuses."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import pytest

from apps.credentials.domain import WebsiteLoginInput
from apps.credentials.models import CredentialService, CredentialUsage
from apps.credentials.services.catalog import WEBSITE_LOGIN_SERVICE_ID
from apps.credentials.services.credentials import CredentialSvc
from apps.credentials.services.service_definitions import (
    OrgCredentialServiceActivationSvc,
)
from apps.harness.browser.local_login_files import LookupShell
from apps.harness.browser.local_logins import TestLogin, TestLoginFile
from apps.harness.tools.base import ToolContext, ToolError, ToolRegistry
from apps.harness.tools.browser_login import BrowserLoginTool, LoginRun
from tests.apps.harness.browser.devtools_fixtures import (
    FakeDevTools,
    LoginTab,
)
from tests.apps.harness.computer_use.lease_fixtures import DesktopWorld
from tests.apps.runners.factories import (
    create_member,
    create_org,
    create_runner,
    create_user,
    create_workspace,
)

pytestmark = pytest.mark.django_db(transaction=True)
SEED = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"


@pytest.fixture
async def desktop_world() -> AsyncIterator[DesktopWorld]:
    world = DesktopWorld.create()
    yield world
    await world.aclose()


@pytest.fixture
def logins(db):
    """A workspace with two GitHub logins and one GitLab login attached."""
    organization = create_org()
    OrgCredentialServiceActivationSvc().activate_global_services(organization.id)
    owner = create_member(organization, create_user("owner"))
    workspace = create_workspace(
        runner=create_runner(organization), created_by=owner, name="dev"
    )
    service = CredentialService.objects.get(id=WEBSITE_LOGIN_SERVICE_ID)

    def login(name: str, origin: str, **values: str):
        return CredentialSvc().create_personal_credential(
            service_id=service.id,
            name=name,
            value=WebsiteLoginInput(
                username=values.get("username", f"{name}@example.com"),
                password=values.get("password", f"{name}-password"),
                totp_seed=values.get("totp_seed"),
                allowed_origins=(origin,),
            ),
            user=owner,
            org_id=organization.id,
        )

    gitlab = login("gitlab", "https://gitlab.com", totp_seed=SEED)
    workspace.credentials.set([gitlab])
    return owner, workspace, login


@dataclass
class FakeFinder:
    """The app's test-login files for a local origin, or a failing lookup."""

    files: list[TestLoginFile] = field(default_factory=list[TestLoginFile])
    fail: bool = False
    origins: list[str] = field(default_factory=list[str])

    async def for_origin(
        self, shell: LookupShell, workspace_id: uuid.UUID, origin: str
    ) -> list[TestLoginFile]:
        self.origins.append(origin)
        if self.fail:
            raise RuntimeError("The test-login lookup failed in the workspace")
        return [
            TestLoginFile(file.root, file.matching(origin), file.errors, True)
            for file in self.files
        ]


def _app(*names: str) -> FakeFinder:
    logins = tuple(
        TestLogin(name, LOCAL, f"{name.lower()}@example.com", f"{name}-pw")
        for name in names
    )
    return FakeFinder([TestLoginFile("/workspace/app", logins, (), True)])


LOCAL = "http://localhost:5173"


async def _run(
    world: DesktopWorld,
    page: LoginTab,
    workspace,
    owner,
    *,
    finder: FakeFinder | None = None,
    **args: object,
) -> tuple[dict[str, Any], FakeDevTools]:
    devtools = FakeDevTools(page.answer)
    tool = BrowserLoginTool(
        await world.agent(),
        LoginRun(chat_id="", user_id=str(owner.id)),
        finder or FakeFinder(),
    )
    registry = ToolRegistry()
    registry.register(tool)
    result = await registry.execute(
        "browser_login",
        args,
        ToolContext(
            session_id="s1",
            workspace_id=str(workspace.id),
            accessor=devtools.accessor(),
        ),
    )
    return json.loads(result.output), devtools


def _fills(devtools: FakeDevTools) -> list[tuple[str, str]]:
    return [
        (
            command.params["arguments"][0]["value"],
            command.params["arguments"][1]["value"],
        )
        for command in devtools.commands
        if command.method == "Runtime.callFunctionOn" and "arguments" in command.params
    ]


async def test_fills_the_login_of_the_active_tabs_origin_and_submits(
    desktop_world, logins
) -> None:
    owner, workspace, login = logins
    github = await sync(login)("github", "https://github.com")
    await sync(workspace.credentials.add)(github)

    answer, devtools = await _run(desktop_world, LoginTab(), workspace, owner)

    assert answer == {
        "status": "submitted",
        "origin": "https://github.com",
        "credential": "github",
        "filled": ["username", "password"],
    }
    assert "github-password" not in json.dumps(answer)
    assert _fills(devtools) == [
        ("username", "github@example.com"),
        ("password", "github-password"),
    ]
    # The active (visible) tab was used, never the background one.
    sessions = {
        c.session_id for c in devtools.commands if c.method == "Page.getFrameTree"
    }
    assert sessions == {"s-active"}
    use = await sync(CredentialUsage.objects.get)()
    assert (use.result, use.origin, use.workspace_name, use.user_id) == (
        "submitted",
        "https://github.com",
        "dev",
        owner.id,
    )
    assert desktop_world.runner.input_owner is None
    assert len(desktop_world.runner.actions("input_acquire")) == 1


async def test_fills_the_totp_code_and_can_leave_submitting_to_the_agent(
    desktop_world, logins
) -> None:
    owner, workspace, _login = logins
    page = LoginTab(origin="https://gitlab.com", fields=["totp"], action=None)

    answer, devtools = await _run(desktop_world, page, workspace, owner, submit=False)

    assert answer["status"] == "filled"
    [(kind, code)] = _fills(devtools)
    assert kind == "totp"
    assert code.isdigit()
    assert len(code) == 6
    assert "Input.dispatchKeyEvent" not in devtools.methods()


async def test_a_closing_tab_never_stalls_the_login(desktop_world, logins) -> None:
    owner, workspace, _login = logins
    page = LoginTab(origin="https://gitlab.com", closing_background=True)

    answer, _devtools = await _run(desktop_world, page, workspace, owner)

    assert answer["status"] == "submitted"


async def test_presses_enter_when_the_form_cannot_submit_itself(
    desktop_world, logins
) -> None:
    owner, workspace, _login = logins
    page = LoginTab(origin="https://gitlab.com", fields=["password"], submit="enter")

    answer, devtools = await _run(desktop_world, page, workspace, owner)

    assert answer["status"] == "submitted"
    keys = [
        c.params["type"] for c in devtools.commands if c.method.startswith("Input.")
    ]
    assert keys == ["keyDown", "char", "keyUp"]


@pytest.mark.parametrize(
    ("page", "status", "origin"),
    [
        (LoginTab(origin="http://gitlab.com"), "no_credential", "http://gitlab.com"),
        (LoginTab(origin="https://evil.test"), "no_credential", "https://evil.test"),
        (
            LoginTab(origin="https://gitlab.com", action="https://evil.test"),
            "origin_not_allowed",
            "https://evil.test",
        ),
        (
            LoginTab(
                origin="https://gitlab.com", fields=[], frames=["https://evil.test"]
            ),
            "origin_not_allowed",
            "https://gitlab.com",
        ),
        (
            LoginTab(origin="https://gitlab.com", fields=[]),
            "no_login_form",
            "https://gitlab.com",
        ),
    ],
)
async def test_nothing_is_filled_outside_the_allowed_origins(
    desktop_world, logins, page: LoginTab, status: str, origin: str
) -> None:
    owner, workspace, _login = logins

    answer, devtools = await _run(desktop_world, page, workspace, owner)

    assert answer["status"] == status
    assert answer["origin"] == origin
    assert _fills(devtools) == []


async def test_a_named_login_is_never_filled_on_another_origin(
    desktop_world, logins
) -> None:
    owner, workspace, _login = logins
    page = LoginTab(origin="https://github.com")

    answer, devtools = await _run(
        desktop_world, page, workspace, owner, credential="GITLAB"
    )

    assert answer == {"status": "origin_not_allowed", "origin": "https://github.com"}
    assert _fills(devtools) == []
    use = await sync(CredentialUsage.objects.get)()
    assert use.result == "origin_not_allowed"


async def test_several_matching_logins_are_offered_by_name_only(
    desktop_world, logins
) -> None:
    owner, workspace, login = logins
    for name in ("work", "personal"):
        await sync(workspace.credentials.add)(
            await sync(login)(name, "https://gitlab.com")
        )
    page = LoginTab(origin="https://gitlab.com")

    answer, devtools = await _run(desktop_world, page, workspace, owner)

    assert answer["status"] == "choose_credential"
    assert sorted(answer["credentials"]) == ["gitlab", "personal", "work"]
    assert _fills(devtools) == []
    answer, devtools = await _run(
        desktop_world, page, workspace, owner, credential="work"
    )
    assert answer["credential"] == "work"
    assert ("password", "work-password") in _fills(devtools)


async def test_unknown_names_and_logins_not_enabled_here_are_never_used(
    desktop_world, logins
) -> None:
    owner, workspace, login = logins
    await sync(login)("github", "https://github.com")  # Not attached.

    answer, _devtools = await _run(
        desktop_world, LoginTab(), workspace, owner, credential="github"
    )

    assert answer["status"] == "credential_not_found"
    assert answer["credentials"] == ["gitlab"]
    assert await sync(CredentialUsage.objects.count)() == 0


async def test_a_closed_browser_or_a_rejected_fill_is_reported_without_values(
    desktop_world, logins
) -> None:
    owner, workspace, _login = logins
    devtools = FakeDevTools(LoginTab().answer, down=True)
    tool = BrowserLoginTool(await desktop_world.agent(), LoginRun("", ""))
    context = ToolContext("s1", str(workspace.id), devtools.accessor())
    closed = await tool.execute({}, context)
    assert json.loads(closed.output)["status"] == "browser_unavailable"

    page = LoginTab(origin="https://gitlab.com", reject_fill=True)
    answer, _devtools = await _run(desktop_world, page, workspace, owner)
    assert answer == {
        "status": "failed",
        "message": "The browser rejected the username field",
    }


async def test_waits_out_and_reports_a_user_who_keeps_control(
    desktop_world, logins, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.harness.computer_use import desktop as desktop_module

    owner, workspace, _login = logins
    monkeypatch.setattr(desktop_module, "USER_CONTROL_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(desktop_module, "_USER_CONTROL_POLL_SECONDS", 0.01)
    viewer = {
        "lease_id": "viewer",
        "owner_id": "7",
        "kind": "viewer",
        "epoch": "epoch",
        "revision": 1,
    }
    await desktop_world.accessor.desktop_action("hold", viewer)
    await desktop_world.accessor.desktop_action("input_acquire", viewer)

    with pytest.raises(ToolError, match="The user has control of the desktop"):
        await _run(desktop_world, LoginTab(), workspace, owner)
    assert await sync(CredentialUsage.objects.count)() == 0


async def test_fills_the_apps_test_login_on_its_local_origin(
    desktop_world, logins
) -> None:
    owner, workspace, _login = logins
    finder = _app("Admin")

    answer, devtools = await _run(
        desktop_world, LoginTab(origin=LOCAL), workspace, owner, finder=finder
    )

    assert answer == {
        "status": "submitted",
        "origin": LOCAL,
        "credential": "Admin",
        "filled": ["username", "password"],
    }
    assert _fills(devtools) == [
        ("username", "admin@example.com"),
        ("password", "Admin-pw"),
    ]
    assert finder.origins == [LOCAL]
    # Test logins are test data: no usage log.
    assert await sync(CredentialUsage.objects.count)() == 0


async def test_several_test_logins_are_offered_by_name(desktop_world, logins) -> None:
    owner, workspace, _login = logins
    finder = _app("Admin", "Viewer")
    page = LoginTab(origin="http://127.0.0.1:5173")

    answer, devtools = await _run(desktop_world, page, workspace, owner, finder=finder)
    assert answer["status"] == "choose_credential"
    assert answer["credentials"] == ["Admin", "Viewer"]
    assert _fills(devtools) == []

    answer, devtools = await _run(
        desktop_world, page, workspace, owner, finder=finder, credential="viewer"
    )
    assert answer["credential"] == "Viewer"
    assert ("password", "Viewer-pw") in _fills(devtools)

    answer, _devtools = await _run(
        desktop_world, page, workspace, owner, finder=finder, credential="Root"
    )
    assert answer["status"] == "credential_not_found"
    assert answer["credentials"] == ["gitlab", "Admin", "Viewer"]


@pytest.mark.parametrize(
    ("finder", "page", "status"),
    [
        (FakeFinder(), LoginTab(origin=LOCAL), "no_credential"),
        (FakeFinder(fail=True), LoginTab(origin=LOCAL), "no_credential"),
        (_app("Admin"), LoginTab(origin="http://localhost:3000"), "no_credential"),
        (
            _app("Admin"),
            LoginTab(origin=LOCAL, action="https://evil.test"),
            "origin_not_allowed",
        ),
    ],
)
async def test_test_logins_fill_only_their_local_origin(
    desktop_world, logins, finder: FakeFinder, page: LoginTab, status: str
) -> None:
    owner, workspace, _login = logins

    answer, devtools = await _run(desktop_world, page, workspace, owner, finder=finder)

    assert answer["status"] == status
    assert _fills(devtools) == []
    if status == "no_credential":
        assert ".opencuria/test-logins.json" in answer["message"]


async def test_test_logins_are_never_looked_up_for_other_sites(
    desktop_world, logins
) -> None:
    owner, workspace, _login = logins
    finder = _app("Admin")

    answer, _devtools = await _run(
        desktop_world,
        LoginTab(origin="https://gitlab.com"),
        workspace,
        owner,
        finder=finder,
    )

    assert answer["credential"] == "gitlab"
    assert finder.origins == []


def sync(function):
    """Run an ORM call from these async tests."""
    from asgiref.sync import sync_to_async

    return sync_to_async(function)
