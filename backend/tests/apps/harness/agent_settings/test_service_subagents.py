"""Org-wide subagent config service and REST contract tests."""

import json

import pytest
from django.test import Client

from apps.accounts.models import APIKeyPermission
from apps.harness.agent_settings.service import SubagentConfigService
from apps.harness.constants import DEFAULT_MAX_DEPTH, MAX_SUBAGENT_DEPTH
from apps.harness.models.agent_settings import SubagentConfig
from apps.organizations.models import Organization
from tests.apps.harness.support.helpers import api_client

pytestmark = pytest.mark.django_db
URL = "/api/v1/subagent-config/"
READ = [APIKeyPermission.HARNESS_READ.value]
RUN = [APIKeyPermission.HARNESS_RUN.value]
INVALID = [True, False, 1.0, 2.5, "2", None, 0, -1, MAX_SUBAGENT_DEPTH + 1]


def test_service_defaults_and_upsert(org_members) -> None:
    """Reads do not write; saves upsert a single org-scoped row."""
    org_id = org_members["org"].id
    service = SubagentConfigService()
    assert service.get_or_default(org_id) == {"max_depth": DEFAULT_MAX_DEPTH}
    assert not SubagentConfig.objects.exists()
    assert service.save_config(org_id, 1) == {"max_depth": 1}
    row_id = SubagentConfig.objects.get().id
    assert service.save_config(org_id, MAX_SUBAGENT_DEPTH) == {
        "max_depth": MAX_SUBAGENT_DEPTH
    }
    assert SubagentConfig.objects.get().id == row_id
    other = Organization.objects.create(name="Other", slug="other-subagent")
    assert service.get_or_default(other.id) == {"max_depth": DEFAULT_MAX_DEPTH}
    service.save_config(other.id, 3)
    assert service.get_or_default(org_id)["max_depth"] == MAX_SUBAGENT_DEPTH
    assert SubagentConfig.objects.count() == 2


@pytest.mark.parametrize("value", INVALID)
def test_service_rejects_invalid_values(org_members, value) -> None:
    """Reject coercion and out-of-range values without changing stored data."""
    org_id = org_members["org"].id
    service = SubagentConfigService()
    with pytest.raises(ValueError, match="max_depth"):
        service.save_config(org_id, value)
    assert not SubagentConfig.objects.exists()
    service.save_config(org_id, 3)
    with pytest.raises(ValueError, match="max_depth"):
        service.save_config(org_id, value)
    assert service.get_or_default(org_id) == {"max_depth": 3}


def test_rest_roundtrip_and_default_input(org_members) -> None:
    """REST exposes only max_depth and uses default two for an omitted value."""
    read = api_client(
        user=org_members["owner"],
        org=org_members["org"],
        permissions=READ,
    )
    run = api_client(user=org_members["admin"], org=org_members["org"], permissions=RUN)
    assert read.get(URL).json() == {"max_depth": 2}
    assert not SubagentConfig.objects.exists()
    for value in (1, 5, MAX_SUBAGENT_DEPTH):
        response = run.put(
            URL, data=json.dumps({"max_depth": value}), content_type="application/json"
        )
        assert response.status_code == 200, response.content
        assert response.json() == {"max_depth": value}
        assert read.get(URL).json() == response.json()
    response = run.put(URL, data="{}", content_type="application/json")
    assert response.status_code == 200
    assert response.json() == {"max_depth": 2}


@pytest.mark.parametrize("value", INVALID)
def test_rest_validation(org_members, value) -> None:
    """Schema validation rejects non-integers and bounds before persistence."""
    run = api_client(user=org_members["owner"], org=org_members["org"], permissions=RUN)
    response = run.put(
        URL, data=json.dumps({"max_depth": value}), content_type="application/json"
    )
    assert response.status_code == 422, response.content
    assert not SubagentConfig.objects.exists()


def test_rest_permissions_and_membership(org_members) -> None:
    """Read/run permissions, admin role, authentication and membership."""
    for user, permissions, get_status, put_status in (
        ("admin", READ, 200, 403),
        ("admin", RUN, 403, 200),
        ("admin", [], 403, 403),
        ("owner", READ + RUN, 200, 403),
    ):
        client = api_client(
            user=org_members[user],
            org=org_members["org"],
            permissions=permissions,
        )
        assert client.get(URL).status_code == get_status
        assert (
            client.put(URL, data="{}", content_type="application/json").status_code
            == put_status
        )
    outsider = api_client(
        user=org_members["outsider"],
        org=org_members["org"],
        permissions=READ + RUN,
    )
    assert outsider.get(URL).status_code == 404
    assert (
        outsider.put(URL, data="{}", content_type="application/json").status_code == 404
    )
    anonymous = Client(HTTP_X_ORGANIZATION_ID=str(org_members["org"].id))
    assert anonymous.get(URL).status_code == 401
    assert (
        anonymous.put(URL, data="{}", content_type="application/json").status_code
        == 401
    )


def test_agent_configs_are_read_by_members_and_saved_by_admins(
    org_members,
) -> None:
    """Per-agent defaults apply org-wide, so only admins may change them."""
    url = "/api/v1/agent-configs/"
    payload = json.dumps({"configs": [{"agent": "build", "model": "acme/model"}]})
    member = api_client(
        user=org_members["owner"],
        org=org_members["org"],
        permissions=READ + RUN,
    )
    assert member.get(url).status_code == 200
    denied = member.put(url, data=payload, content_type="application/json")
    assert denied.status_code == 403
    assert denied.json()["code"] == "forbidden"
    admin = api_client(
        user=org_members["admin"],
        org=org_members["org"],
        permissions=READ + RUN,
    )
    saved = admin.put(url, data=payload, content_type="application/json")
    assert saved.status_code == 200, saved.content
    build = next(row for row in member.get(url).json() if row["agent"] == "build")
    assert build["model"] == "acme/model"
