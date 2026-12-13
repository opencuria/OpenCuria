"""The organization header, parsed directly and on every org-scoped REST route."""

from __future__ import annotations

import uuid

import pytest
from django.test import RequestFactory

from apps.organizations.models import MembershipRole
from common.exceptions import InvalidRequestError
from common.request_context import get_organization_id
from tests.apps.runners.factories import api_headers, create_member, create_org

ORG_ROUTES = [
    "/api/v1/workspaces/",
    "/api/v1/runners/",
    "/api/v1/recent-models/",
    "/api/v1/scheduled-tasks/",
    "/api/v1/workspaces/{workspace_id}/harness/sessions/",
    "/api/v1/workspaces/{workspace_id}/files/content/?path=/workspace/a.txt",
]


@pytest.mark.parametrize(
    "spelling",
    [
        "{id}",
        "{id_upper}",
        "{{{id}}}",
        "urn:uuid:{id}",
        "{hex}",
    ],
)
def test_the_header_names_the_organization_in_any_uuid_spelling(spelling):
    organization_id = uuid.uuid4()
    header = spelling.format(
        id=organization_id,
        id_upper=str(organization_id).upper(),
        hex=organization_id.hex,
    )
    request = RequestFactory().get("/", headers={"X-Organization-Id": header})

    assert get_organization_id(request) == organization_id


@pytest.mark.parametrize(
    ("header", "detail"),
    [
        (None, "X-Organization-Id header is required"),
        ("", "X-Organization-Id header is required"),
        ("not-a-uuid", "Invalid X-Organization-Id header"),
        ("8d2fd69f-bab1-42aa-a0c6-40662f61e9590", "Invalid X-Organization-Id header"),
    ],
)
def test_a_missing_or_malformed_header_is_an_invalid_request(header, detail):
    headers = {} if header is None else {"X-Organization-Id": header}
    request = RequestFactory().get("/", headers=headers)

    with pytest.raises(InvalidRequestError) as raised:
        get_organization_id(request)

    assert str(raised.value) == detail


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
@pytest.mark.django_db
def test_bad_organization_header_is_a_client_error(
    client, headers, route, org_header, detail
):
    del headers["X-Organization-Id"]
    if org_header is not None:
        headers["X-Organization-Id"] = org_header

    response = client.get(route.format(workspace_id=uuid.uuid4()), headers=headers)

    assert response.status_code == 400, response.content
    assert response.json() == {"detail": detail, "code": "invalid_request"}


@pytest.mark.django_db
def test_valid_organization_header_reaches_the_route(client, headers):
    response = client.get("/api/v1/workspaces/", headers=headers)

    assert response.status_code == 200, response.content


@pytest.mark.django_db
def test_unauthenticated_caller_still_gets_401(client):
    response = client.get("/api/v1/workspaces/")

    assert response.status_code == 401
