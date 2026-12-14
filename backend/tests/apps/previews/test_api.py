"""REST API of the web previews."""

from __future__ import annotations

import pytest
from django.test import Client

from apps.accounts.models import APIKeyPermission
from apps.previews import api as previews_api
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
