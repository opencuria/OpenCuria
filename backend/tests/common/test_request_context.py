"""The organization header answers 400 on every org-scoped REST route."""

from __future__ import annotations

import uuid

import pytest

from apps.organizations.models import MembershipRole
from tests.apps.runners.factories import api_headers, create_member, create_org

pytestmark = pytest.mark.django_db

ORG_ROUTES = [
    "/api/v1/workspaces/",
    "/api/v1/runners/",
    "/api/v1/recent-models/",
    "/api/v1/scheduled-tasks/",
    "/api/v1/workspaces/{workspace_id}/harness/sessions/",
    "/api/v1/workspaces/{workspace_id}/files/content/?path=/workspace/a.txt",
]


@pytest.fixture
def headers() -> dict[str, str]:
    """API key headers of an organization admin."""
    org = create_org()
    return api_headers(create_member(org, role=MembershipRole.ADMIN), org)


@pytest.mark.parametrize("route", ORG_ROUTES)
@pytest.mark.parametrize(
    ("org_header", "detail"),
    [
        (None, "X-Organization-Id header is required"),
        ("not-a-uuid", "Invalid X-Organization-Id header"),
    ],
)
def test_bad_organization_header_is_a_client_error(
    client, headers, route, org_header, detail
):
    del headers["X-Organization-Id"]
    if org_header is not None:
        headers["X-Organization-Id"] = org_header

    response = client.get(route.format(workspace_id=uuid.uuid4()), headers=headers)

    assert response.status_code == 400, response.content
    assert response.json() == {"detail": detail, "code": "invalid_request"}


def test_valid_organization_header_reaches_the_route(client, headers):
    response = client.get("/api/v1/workspaces/", headers=headers)

    assert response.status_code == 200, response.content


def test_unauthenticated_caller_still_gets_401(client):
    response = client.get("/api/v1/workspaces/")

    assert response.status_code == 401
