"""Django admin of plugins: shipped plugins and their servers stay."""

from __future__ import annotations

import uuid

import pytest
from django.contrib.admin.sites import site
from django.test import RequestFactory

from apps.plugins.admin import (
    SHIPPED_PLUGIN_IDS,
    PluginAdmin,
    PluginMcpServerAdmin,
    PluginMcpServerInline,
)
from apps.plugins.bundled import apps as bundled_apps
from apps.plugins.bundled import control
from apps.plugins.models import Plugin, PluginMcpServer
from apps.plugins.services.catalog import PLAYWRIGHT_PLUGIN_ID, seed_plugins
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db


@pytest.fixture
def request_of_staff():
    request = RequestFactory().post("/admin/plugins/plugin/")
    request.user = create_user(
        email=f"staff-{uuid.uuid4().hex[:6]}@x.test", is_staff=True, is_superuser=True
    )
    return request


@pytest.fixture
def builtin() -> Plugin:
    seed_plugins("default")
    return Plugin.objects.get(id=control.PLUGIN_ID)


def global_plugin(slug: str = "tools") -> Plugin:
    plugin = Plugin.objects.create(name="Tools", slug=f"{slug}-{uuid.uuid4().hex[:6]}")
    PluginMcpServer.objects.create(
        plugin=plugin, name="Tools", slug="tools", command="tools"
    )
    return plugin


def test_the_shipped_plugin_ids_are_core_control_and_catalog(builtin):
    assert {control.PLUGIN_ID, bundled_apps.PLUGIN_ID, PLAYWRIGHT_PLUGIN_ID} <= (
        SHIPPED_PLUGIN_IDS
    )
    assert builtin.organization_id is None


def test_built_in_plugins_cannot_be_deleted(request_of_staff, builtin):
    plugin_admin = PluginAdmin(Plugin, site)
    other = global_plugin()
    assert not plugin_admin.has_delete_permission(request_of_staff, builtin)
    assert plugin_admin.has_delete_permission(request_of_staff, other)
    assert plugin_admin.has_delete_permission(request_of_staff)
    plugin_admin.delete_queryset(
        request_of_staff, Plugin.objects.filter(id__in=[builtin.id, other.id])
    )
    assert Plugin.objects.filter(id=builtin.id).exists()
    assert not Plugin.objects.filter(id=other.id).exists()


def test_servers_of_built_in_plugins_cannot_be_deleted(request_of_staff, builtin):
    server_admin = PluginMcpServerAdmin(PluginMcpServer, site)
    kept = PluginMcpServer.objects.filter(plugin=builtin).first()
    assert kept is not None
    removable = global_plugin().mcp_servers.get()
    assert not server_admin.has_delete_permission(request_of_staff, kept)
    assert server_admin.has_delete_permission(request_of_staff, removable)
    server_admin.delete_queryset(
        request_of_staff, PluginMcpServer.objects.filter(id__in=[kept.id, removable.id])
    )
    assert PluginMcpServer.objects.filter(id=kept.id).exists()
    assert not PluginMcpServer.objects.filter(id=removable.id).exists()


def test_the_server_inline_keeps_built_in_servers(request_of_staff, builtin):
    inline = PluginMcpServerInline(Plugin, site)
    assert not inline.has_delete_permission(request_of_staff, builtin)
    assert inline.has_delete_permission(request_of_staff, global_plugin())


def test_staff_without_delete_rights_delete_nothing(builtin):
    request = RequestFactory().post("/admin/plugins/plugin/")
    request.user = create_user(
        email=f"viewer-{uuid.uuid4().hex[:6]}@x.test", is_staff=True
    )
    other = global_plugin()
    PluginAdmin(Plugin, site).delete_queryset(
        request, Plugin.objects.filter(id=other.id)
    )
    assert Plugin.objects.filter(id=other.id).exists()
