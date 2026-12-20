"""REST API of the web previews."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from django.test import Client

from apps.accounts.models import APIKeyPermission
from apps.harness.browser.local_logins import TestLogin, TestLoginFile
from apps.previews import api as previews_api
from apps.previews.services import PreviewTestLogins
from common.exceptions import ConflictError, NotFoundError
from tests.apps.previews.conftest import PREVIEW_DOMAIN

pytestmark = pytest.mark.django_db

READ = APIKeyPermission.WORKSPACES_PROCESSES_READ.value


def test_owner_opens_a_preview_and_gets_an_entry_url(preview_world):
    client = preview_world.client()
    opened = client.post(
        "/api/v1/previews/",
        {"workspace_id": str(preview_world.workspace.id), "process": "web"},
        content_type="application/json",
    )
    assert opened.status_code == 200
    body = opened.json()
    assert body["url"] == f"https://{preview_world.key}.{PREVIEW_DOMAIN}/"
    assert body["process_name"] == "web"

    entry = client.post(
        f"/api/v1/previews/{body['key']}/entry/",
        {"path": "/todos"},
        content_type="application/json",
    )
    assert entry.status_code == 200
    assert entry.json()["url"].startswith(
        f"https://{preview_world.host}/__opencuria/auth?ticket="
    )
    assert entry.json()["url"].endswith("&path=%2Ftodos")


def test_previews_need_permission_and_ownership(preview_world):
    payload = {"workspace_id": str(preview_world.workspace.id), "process": "web"}
    denied = preview_world.client(permissions=[READ]).post(
        "/api/v1/previews/", payload, content_type="application/json"
    )
    assert denied.status_code == 403
    denied_entry = preview_world.client(permissions=[READ]).post(
        f"/api/v1/previews/{preview_world.key}/entry/",
        {},
        content_type="application/json",
    )
    assert denied_entry.status_code == 403
    stranger = preview_world.client(preview_world.stranger)
    assert (
        stranger.post(
            "/api/v1/previews/", payload, content_type="application/json"
        ).status_code
        == 404
    )
    assert (
        stranger.post(
            f"/api/v1/previews/{preview_world.key}/entry/",
            {},
            content_type="application/json",
        ).status_code
        == 404
    )


def test_previews_need_the_process_run_permission():
    """Opening a preview can start its process and resume the workspace."""
    assert previews_api._PERMISSION is APIKeyPermission.WORKSPACES_PROCESSES_RUN


def test_the_proxy_gets_certificates_only_for_existing_preview_hosts(
    preview_world, settings
):
    """Caddy's on-demand TLS ``ask``: no login, a 204 only for real previews."""
    client = Client()

    def ask(domain: str) -> int:
        return client.get("/api/v1/previews/tls/", {"domain": domain}).status_code

    assert ask(preview_world.host) == 204
    assert ask(preview_world.host.upper() + ".") == 204
    for name in (
        f"aaaaaaaaaaaaaaaa.{PREVIEW_DOMAIN}",
        "not-a-key.preview.oc.test",
        PREVIEW_DOMAIN,
        "oc.test",
        f"{preview_world.key}.evil.test",
        "",
    ):
        assert ask(name) == 404, name
    settings.PREVIEW_DOMAIN = ""
    settings.PREVIEW_PORTS = "8100-8199"
    assert ask(preview_world.host) == 404


def test_previews_off_is_a_conflict(preview_world, settings):
    settings.PREVIEW_DOMAIN = ""
    response = preview_world.client().post(
        "/api/v1/previews/",
        {"workspace_id": str(preview_world.workspace.id), "process": "web"},
        content_type="application/json",
    )
    assert response.status_code == 409


def test_process_listings_name_preview_urls(preview_world):
    response = preview_world.client().get(
        f"/api/v1/workspaces/{preview_world.workspace.id}/processes/"
    )
    assert response.status_code == 200
    (web,) = response.json()
    assert web["preview_url"] == f"https://{preview_world.key}.{PREVIEW_DOMAIN}/"


@pytest.fixture
def test_logins(monkeypatch):
    """The preview service's test-login lookup, answered without a workspace."""
    found = PreviewTestLogins(
        origin="http://localhost:5173",
        files=[
            TestLoginFile(
                "/workspace/app",
                (TestLogin("Admin", "http://localhost:5173", "admin@x.test", "pw"),),
                ("Login 2: name is missing",),
                True,
            )
        ],
    )
    answer = AsyncMock(return_value=found)
    monkeypatch.setattr(previews_api.PreviewService, "test_logins", answer)
    return answer


def test_lists_the_test_logins_of_a_preview_page(preview_world, test_logins):
    response = preview_world.client(permissions=[READ]).get(
        f"/api/v1/previews/{preview_world.key}/test-logins/?port=5173"
    )

    assert response.status_code == 200
    assert response.json() == {
        "origin": "http://localhost:5173",
        "files": [
            {
                "path": "/workspace/app/.opencuria/test-logins.json",
                "logins": [
                    {
                        "name": "Admin",
                        "origin": "http://localhost:5173",
                        "username": "admin@x.test",
                        "password": "pw",
                        "note": "",
                    }
                ],
                "errors": ["Login 2: name is missing"],
            }
        ],
    }
    assert test_logins.await_args.args == (preview_world.key, 5173)
    assert test_logins.await_args.kwargs == {
        "user_id": preview_world.owner.id,
        "organization_id": preview_world.org.id,
    }


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (NotFoundError("Preview", "k"), 404, "not_found"),
        (ConflictError("Runner offline"), 409, "conflict"),
        (RuntimeError("sh: /workspace/app: denied"), 409, "workspace_unreachable"),
    ],
)
def test_preview_test_logins_answer_failures_plainly(
    preview_world, test_logins, error, status, code
):
    test_logins.side_effect = error

    response = preview_world.client().get(
        f"/api/v1/previews/{preview_world.key}/test-logins/?port=5173"
    )

    assert response.status_code == status
    assert response.json()["code"] == code
    assert "/workspace/app" not in response.content.decode()


@pytest.mark.parametrize("query", ["", "?port=0", "?port=70000", "?port=web"])
def test_preview_test_logins_need_a_port_and_the_read_scope(
    preview_world, test_logins, query
):
    invalid = preview_world.client().get(
        f"/api/v1/previews/{preview_world.key}/test-logins/{query}"
    )
    denied = preview_world.client(
        permissions=[APIKeyPermission.WORKSPACES_READ.value]
    ).get(f"/api/v1/previews/{preview_world.key}/test-logins/?port=5173")

    assert invalid.status_code == 422
    assert denied.status_code == 403
    test_logins.assert_not_awaited()
