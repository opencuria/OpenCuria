"""The hint at a newer release over REST, with a real server in GitHub's place."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from django.test import Client
from pytest_django import Settings

from apps.accounts.models import APIKeyPermission, User
from apps.instance import api as instance_api
from apps.instance.repositories import UpdateCheckRepository
from apps.organizations.models import MembershipRole
from tests.apps.instance.release_server_fixtures import pointer
from tests.apps.runners.factories import api_client, create_member, create_org
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(instance_api)
URL = "/api/v1/instance/update/"


@pytest.fixture
def github(settings: Settings) -> Iterator[None]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = pointer("1.44")
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_request(self, code: object = "-", size: object = "-") -> None:
            """Keep the test output clean."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    settings.OPENCURIA_VERSION = "1.43"
    settings.OPENCURIA_RELEASE_POINTERS = f"http://127.0.0.1:{server.server_port}"
    yield
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.fixture
def admin() -> User:
    return User.objects.create_superuser("root@example.com", "root@example.com", "x")


@pytest.fixture
def client(admin: User) -> Client:
    return api_client(admin, create_org())


def test_an_instance_admin_sees_the_newer_release(client: Client, github: None) -> None:
    response = client.get(URL)

    assert response.status_code == 200
    answer = response.json()
    assert answer.pop("checked_at") is not None
    assert answer == {
        "version": "1.43",
        "available": "1.44",
        "changes_url": "https://github.com/opencuria/OpenCuria/releases/tag/v1.44",
        "command": "sudo opencuria update",
        "check_enabled": True,
        "finishing_runs": 0,
    }


def test_the_check_is_switched_off_and_on(client: Client, github: None) -> None:
    def switch(enabled: object) -> Any:
        return client.patch(
            URL, {"check_enabled": enabled}, content_type="application/json"
        )

    off = switch(False)
    assert (off.status_code, off.json()["check_enabled"]) == (200, False)
    assert (off.json()["available"], off.json()["checked_at"]) == (None, None)
    assert client.get(URL).json() == off.json()

    assert switch(True).json()["available"] == "1.44"
    assert switch(None).status_code == 422


def test_organization_admins_and_members_are_refused(github: None) -> None:
    organization = create_org()
    admin = create_member(organization, role=MembershipRole.ADMIN)

    answers = [
        api_client(admin, organization).get(URL),
        api_client(admin, organization).patch(
            URL, {"check_enabled": False}, content_type="application/json"
        ),
    ]

    assert [answer.status_code for answer in answers] == [403, 403]
    assert Client().get(URL).status_code == 401
    assert UpdateCheckRepository.get().checked_at is None
    assert UpdateCheckRepository.get().is_enabled


def test_an_api_key_needs_the_scope(admin: User, github: None) -> None:
    reader = api_client(admin, create_org(), [APIKeyPermission.ORGANIZATIONS_READ])
    other = api_client(admin, create_org(), [APIKeyPermission.RUNNERS_WRITE])

    assert reader.get(URL).status_code == 200
    assert other.get(URL).status_code == 403
    change = reader.patch(
        URL, {"check_enabled": False}, content_type="application/json"
    )
    assert (change.status_code, change.json()["code"]) == (403, "permission_denied")
    assert UpdateCheckRepository.get().is_enabled
