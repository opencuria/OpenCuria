"""Core capabilities: admins switch them per organization; lists omit them."""

from __future__ import annotations

import json

import pytest
from django.test import Client

from apps.accounts.models import APIKeyPermission
from apps.organizations.models import MembershipRole
from apps.plugins import api as plugins_api
from apps.plugins.bundled import apps as bundled_apps
from apps.plugins.bundled import computer_use
from apps.plugins.models import OrgPluginOptOut
from tests.apps.plugins.api_fixtures import api_context

pytestmark = pytest.mark.django_db

CORE = "/api/v1/plugins/core/"


def put(client: Client, path: str, headers: dict[str, str], enabled: bool):
    return client.put(
        path,
        data=json.dumps({"enabled": enabled}),
        content_type="application/json",
        headers=headers,
    )


def test_admins_see_and_switch_core_capabilities(client: Client):
    ctx = api_context()

    listed = client.get(CORE, headers=ctx["headers"])
    assert listed.status_code == 200
    assert {item["name"]: item["enabled"] for item in listed.json()} == {
        "Apps": True,
        "Computer Use": True,
    }

    off = put(client, f"{CORE}{computer_use.PLUGIN_ID}/", ctx["headers"], False)
    assert off.status_code == 200
    assert off.json()["enabled"] is False
    assert OrgPluginOptOut.objects.filter(
        organization=ctx["org"], plugin_id=computer_use.PLUGIN_ID
    ).exists()
    states = {
        item["id"]: item["enabled"]
        for item in client.get(CORE, headers=ctx["headers"]).json()
    }
    assert states == {
        str(computer_use.PLUGIN_ID): False,
        str(bundled_apps.PLUGIN_ID): True,
    }

    on = put(client, f"{CORE}{computer_use.PLUGIN_ID}/", ctx["headers"], True)
    assert on.json()["enabled"] is True
    assert not OrgPluginOptOut.objects.exists()


def test_core_routes_are_served_before_the_plugin_routes():
    paths = list(plugins_api.plugin_router.path_operations)
    assert paths.index("/core/") < paths.index("/{plugin_id}/")
    assert paths.index("/icons/{sha256}/") < paths.index("/{plugin_id}/")


def test_members_never_reach_core_settings(client: Client):
    ctx = api_context(role=MembershipRole.MEMBER)

    assert client.get(CORE, headers=ctx["headers"]).status_code == 403
    response = put(client, f"{CORE}{bundled_apps.PLUGIN_ID}/", ctx["headers"], False)
    assert response.status_code == 403
    assert not OrgPluginOptOut.objects.exists()


def test_core_switches_need_their_api_key_scopes(client: Client):
    reader = api_context(permissions=[APIKeyPermission.PLUGINS_WRITE.value])
    assert client.get(CORE, headers=reader["headers"]).status_code == 403
    writer = api_context(permissions=[APIKeyPermission.PLUGINS_READ.value])
    response = put(client, f"{CORE}{bundled_apps.PLUGIN_ID}/", writer["headers"], False)
    assert response.status_code == 403


def test_only_core_plugins_can_be_switched(client: Client):
    ctx = api_context()
    catalog_plugin = next(
        item for item in client.get("/api/v1/plugins/", headers=ctx["headers"]).json()
    )

    response = put(client, f"{CORE}{catalog_plugin['id']}/", ctx["headers"], False)

    assert response.status_code == 404


def test_plugin_lists_show_catalog_origins_and_never_core(client: Client):
    ctx = api_context()

    plugins = client.get("/api/v1/plugins/", headers=ctx["headers"]).json()

    origins = {plugin["slug"]: plugin["origin"] for plugin in plugins}
    assert "computer-use" not in origins
    assert "apps" not in origins
    assert origins["opencuria"] == origins["notion"] == "catalog"
    notion = next(plugin for plugin in plugins if plugin["slug"] == "notion")
    assert notion["icon_url"].startswith("/plugins/icons/")
    assert notion["registry_name"] == "com.notion/mcp"
    assert notion["scope"] == "builtin"
    detail = client.patch(
        f"/api/v1/plugins/{computer_use.PLUGIN_ID}/",
        data=json.dumps({"name": "x"}),
        content_type="application/json",
        headers=ctx["headers"],
    )
    assert detail.status_code == 404
