"""Test-login and desktop login-menu endpoints: scopes, answers, errors."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest
from django.test import Client

from apps.accounts.models import APIKeyPermission
from apps.harness.api import logins as logins_api
from apps.harness.browser.local_logins import TestLogin, TestLoginFile
from apps.harness.browser.login_menu import (
    DesktopFill,
    DesktopLogins,
    FillResult,
    WebsiteLoginOption,
)
from apps.runners.exceptions import RunnerOfflineError, WorkspaceNotFoundError
from common.exceptions import ConflictError
from tests.apps.runners.factories import api_client
from tests.support.routes import served_by

served = served_by(logins_api)
PROCESSES = [APIKeyPermission.WORKSPACES_PROCESSES_READ]
DESKTOP = [APIKeyPermission.TERMINAL_ACCESS]
VIEWER = "00000000-0000-4000-8000-000000000003"
GITHUB = uuid.UUID("00000000-0000-4000-8000-0000000000aa")
APP = TestLoginFile(
    "/workspace/app",
    (TestLogin("Admin", "http://localhost:5173", "admin@example.com", "admin", "n"),),
    ("Login 2: name is missing",),
    True,
)
APP_OUT = {
    "path": "/workspace/app/.opencuria/test-logins.json",
    "logins": [
        {
            "name": "Admin",
            "origin": "http://localhost:5173",
            "username": "admin@example.com",
            "password": "admin",
            "note": "n",
        }
    ],
    "errors": ["Login 2: name is missing"],
}


@dataclass
class FakeMenu:
    """The login menu service: canned answers or an error, and its calls."""

    error: Exception | None = None
    calls: list[tuple[str, dict[str, Any]]] = field(
        default_factory=list[tuple[str, dict[str, Any]]]
    )

    def _answer(self, name: str, value: Any, **call: Any) -> Any:
        self.calls.append((name, call))
        if self.error is not None:
            raise self.error
        return value

    async def workspace_test_logins(self, workspace_id: uuid.UUID, **who: Any):
        return self._answer("workspace", [APP], workspace_id=workspace_id, **who)

    async def desktop_logins(self, workspace_id: uuid.UUID, **who: Any):
        offer = DesktopLogins(
            origin="http://localhost:5173",
            test_files=[APP],
            website_logins=[WebsiteLoginOption(GITHUB, "GitHub", "octo")],
        )
        return self._answer("desktop", offer, workspace_id=workspace_id, **who)

    async def fill(self, workspace_id: uuid.UUID, request: DesktopFill, **who: Any):
        result = FillResult("filled", request.origin, ("username", "password"))
        return self._answer("fill", result, request=request, **who)


@pytest.fixture
def menu(monkeypatch) -> FakeMenu:
    fake = FakeMenu()
    monkeypatch.setattr(logins_api, "LoginMenuService", lambda: fake)
    return fake


def _url(workspace, path: str) -> str:
    return f"/api/v1/workspaces/{workspace.id}/{path}"


def _fill(client: Client, workspace, **body: object):
    return client.post(
        _url(workspace, "desktop/logins/fill/"),
        data=json.dumps(
            {"viewer_client_id": VIEWER, "origin": "http://localhost:5173", **body}
        ),
        content_type="application/json",
    )


def test_lists_the_workspaces_test_logins_with_their_passwords(
    api_setup: dict[str, Any], menu: FakeMenu
) -> None:
    owner, organization, workspace = (
        api_setup["owner"],
        api_setup["org"],
        api_setup["owned"],
    )

    response = api_client(owner, organization, PROCESSES).get(
        _url(workspace, "test-logins/")
    )

    assert response.status_code == 200
    assert response.json() == {"origin": None, "files": [APP_OUT]}
    assert menu.calls == [
        (
            "workspace",
            {
                "workspace_id": workspace.id,
                "user": owner,
                "organization_id": organization.id,
            },
        )
    ]


def test_offers_the_logins_of_the_desktop_browsers_tab(
    api_setup: dict[str, Any], menu: FakeMenu
) -> None:
    client = api_client(api_setup["owner"], api_setup["org"], DESKTOP)

    response = client.get(_url(api_setup["owned"], "desktop/logins/"))

    assert response.status_code == 200
    assert response.json() == {
        "origin": "http://localhost:5173",
        "test_logins": [APP_OUT],
        "website_logins": [{"id": str(GITHUB), "name": "GitHub", "username": "octo"}],
    }


def test_fills_one_login_into_the_active_tab(
    api_setup: dict[str, Any], menu: FakeMenu
) -> None:
    client = api_client(api_setup["owner"], api_setup["org"], DESKTOP)

    response = _fill(client, api_setup["owned"], credential_id=str(GITHUB))

    assert response.status_code == 200
    assert response.json() == {
        "status": "filled",
        "origin": "http://localhost:5173",
        "filled": ["username", "password"],
    }
    request = menu.calls[0][1]["request"]
    assert request == DesktopFill(
        viewer_client_id=uuid.UUID(VIEWER),
        origin="http://localhost:5173",
        credential_id=GITHUB,
    )


@pytest.mark.parametrize(
    "body",
    [{}, {"test_login": "Admin", "credential_id": str(GITHUB)}],
)
def test_a_fill_names_exactly_one_login(
    api_setup: dict[str, Any], menu: FakeMenu, body: dict[str, object]
) -> None:
    client = api_client(api_setup["owner"], api_setup["org"], DESKTOP)

    response = _fill(client, api_setup["owned"], **body)

    assert response.status_code == 400
    assert response.json()["code"] == "validation_error"
    assert menu.calls == []


@pytest.mark.parametrize(
    ("path", "permission"),
    [
        ("test-logins/", "workspaces:processes_read"),
        ("desktop/logins/", "terminal:access"),
        ("desktop/logins/fill/", "terminal:access"),
    ],
)
def test_each_endpoint_needs_its_api_key_scope(
    api_setup: dict[str, Any], menu: FakeMenu, path: str, permission: str
) -> None:
    client = api_client(
        api_setup["owner"], api_setup["org"], [APIKeyPermission.WORKSPACES_READ]
    )
    workspace = api_setup["owned"]

    response = (
        _fill(client, workspace, test_login="Admin")
        if path.endswith("fill/")
        else client.get(_url(workspace, path))
    )

    assert response.status_code == 403
    assert response.json()["detail"] == f"API key lacks permission: {permission}"
    assert menu.calls == []


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (WorkspaceNotFoundError("ws"), 404, "not_found"),
        (RunnerOfflineError("runner-1"), 409, "conflict"),
        (ConflictError("Another user controls the desktop"), 409, "conflict"),
        (RuntimeError("sh: /workspace/secret: denied"), 409, "workspace_unreachable"),
        (TimeoutError(), 409, "workspace_unreachable"),
    ],
)
@pytest.mark.parametrize("path", ["test-logins/", "desktop/logins/", "fill"])
def test_failures_answer_without_workspace_details(
    api_setup: dict[str, Any],
    menu: FakeMenu,
    error: Exception,
    status: int,
    code: str,
    path: str,
) -> None:
    menu.error = error
    scopes = PROCESSES if path == "test-logins/" else DESKTOP
    client = api_client(api_setup["owner"], api_setup["org"], scopes)
    workspace = api_setup["owned"]

    response = (
        _fill(client, workspace, test_login="Admin")
        if path == "fill"
        else client.get(_url(workspace, path))
    )

    assert response.status_code == status
    assert response.json()["code"] == code
    assert "/workspace/secret" not in response.content.decode()
