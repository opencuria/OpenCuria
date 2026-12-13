"""Computer Use configuration, tenant authorization and migration contracts."""

import json

import pytest

from apps.accounts.models import APIKeyPermission
from apps.harness.agent_settings.service import ComputerUseConfigService
from apps.harness.models.agent_settings import ComputerUseConfig
from tests.apps.harness.support.helpers import api_client

URL = "/api/v1/computer-use-config/"
pytestmark = pytest.mark.django_db


def test_defaults_and_partial_update(org_members):
    service = ComputerUseConfigService()
    org = org_members["org"]
    assert service.get_or_default(org.id) == service.DEFAULTS
    assert not ComputerUseConfig.objects.exists()
    assert service.save_config(org.id, {"enable_recording": True}) == {
        **service.DEFAULTS,
        "enable_recording": True,
    }
    assert service.save_config(org.id, {"max_steps": 23})["enable_recording"] is True
    assert ComputerUseConfig.objects.count() == 1


def test_api_permissions_and_tenant_boundary(org_members):
    fixture = org_members
    read = api_client(
        user=fixture["owner"],
        org=fixture["org"],
        permissions=[APIKeyPermission.HARNESS_READ.value],
    )
    run = api_client(
        user=fixture["owner"],
        org=fixture["org"],
        permissions=[APIKeyPermission.HARNESS_RUN.value],
    )
    assert read.get(URL).status_code == 200
    assert read.put(URL, data="{}", content_type="application/json").status_code == 403
    assert run.get(URL).status_code == 403
    # Members read the org-wide runtime settings; only admins change them.
    denied = run.put(
        URL,
        data=json.dumps({"enable_recording": True}),
        content_type="application/json",
    )
    assert denied.status_code == 403
    assert denied.json()["code"] == "forbidden"
    assert not ComputerUseConfig.objects.exists()
    admin = api_client(
        user=fixture["admin"],
        org=fixture["org"],
        permissions=[APIKeyPermission.HARNESS_RUN.value],
    )
    response = admin.put(
        URL,
        data=json.dumps({"enable_recording": True}),
        content_type="application/json",
    )
    assert response.status_code == 200
    assert response.json()["enable_recording"] is True
    stranger = api_client(
        user=fixture["outsider"],
        org=fixture["org"],
        permissions=[APIKeyPermission.HARNESS_READ.value],
    )
    assert stranger.get(URL).status_code == 404


def test_strict_partial_payload(org_members):
    """Invalid fields never create configuration rows."""
    fixture = org_members
    client = api_client(
        user=fixture["owner"],
        org=fixture["org"],
        permissions=[
            APIKeyPermission.HARNESS_READ.value,
            APIKeyPermission.HARNESS_RUN.value,
        ],
    )
    for payload in ({"grounding_model": "obsolete"}, {"enable_recording": "false"}):
        assert (
            client.put(
                URL, data=json.dumps(payload), content_type="application/json"
            ).status_code
            == 422
        )
    assert not ComputerUseConfig.objects.exists()
