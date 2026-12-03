"""Django admin configuration for the plugins app.

Global plugins are editable by staff here; org-owned plugins are managed
by org admins through the REST API. The built-in OpenCuria plugin and its
MCP server cannot be deleted.
"""

from __future__ import annotations

from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest
from typing_extensions import override

from apps.plugins.models import (
    OrgPluginActivation,
    Plugin,
    PluginCredentialRequirement,
    PluginMcpServer,
    PluginSkill,
    WorkspacePluginActivation,
)
from apps.plugins.services.catalog import BUILTIN_PLUGINS

BUILTIN_PLUGIN_IDS = {seed.id for seed in BUILTIN_PLUGINS}


class PluginSkillInline(admin.TabularInline[PluginSkill, Plugin]):
    """A plugin's skills, edited on the plugin page."""

    model = PluginSkill
    extra = 0
    fields = ["name", "slug", "position", "body"]


class PluginMcpServerInline(admin.TabularInline[PluginMcpServer, Plugin]):
    """A plugin's MCP servers; the built-in plugins keep theirs."""

    model = PluginMcpServer
    extra = 0
    fields = ["name", "slug", "transport", "command", "url"]

    @override
    def has_delete_permission(
        self, request: HttpRequest, obj: Plugin | None = None
    ) -> bool:
        if obj is not None and obj.id in BUILTIN_PLUGIN_IDS:
            return False
        return super().has_delete_permission(request, obj)


class PluginCredentialRequirementInline(
    admin.TabularInline[PluginCredentialRequirement, Plugin]
):
    """A plugin's credential requirements, edited on the plugin page."""

    model = PluginCredentialRequirement
    extra = 0
    fields = ["key", "credential_service", "required", "description"]


@admin.register(Plugin)
class PluginAdmin(admin.ModelAdmin[Plugin]):
    """Global plugins for staff; the built-in plugins cannot be deleted."""

    list_display = [
        "name",
        "slug",
        "organization",
        "enabled",
        "published",
        "created_at",
    ]
    list_filter = ["enabled", "published", "organization"]
    search_fields = ["name", "slug", "organization__name"]
    prepopulated_fields = {"slug": ("name",)}
    readonly_fields = ["id", "created_at", "updated_at"]
    inlines = [
        PluginSkillInline,
        PluginMcpServerInline,
        PluginCredentialRequirementInline,
    ]

    @override
    def has_delete_permission(
        self, request: HttpRequest, obj: Plugin | None = None
    ) -> bool:
        if obj is not None and obj.id in BUILTIN_PLUGIN_IDS:
            return False
        return super().has_delete_permission(request, obj)

    @override
    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Plugin]) -> None:
        for plugin in queryset:
            if self.has_delete_permission(request, plugin):
                plugin.delete()


@admin.register(PluginSkill)
class PluginSkillAdmin(admin.ModelAdmin[PluginSkill]):
    """Skills of every plugin."""

    list_display = ["name", "slug", "plugin", "position"]
    list_filter = ["plugin"]
    search_fields = ["name", "slug"]
    readonly_fields = ["id", "created_at", "updated_at"]


@admin.register(PluginMcpServer)
class PluginMcpServerAdmin(admin.ModelAdmin[PluginMcpServer]):
    """MCP servers of every plugin; those of built-in plugins stay."""

    list_display = ["name", "slug", "plugin", "transport"]
    list_filter = ["transport", "plugin"]
    search_fields = ["name", "slug"]
    readonly_fields = ["id", "created_at", "updated_at"]

    @override
    def has_delete_permission(
        self, request: HttpRequest, obj: PluginMcpServer | None = None
    ) -> bool:
        if obj is not None and obj.plugin_id in BUILTIN_PLUGIN_IDS:
            return False
        return super().has_delete_permission(request, obj)

    @override
    def delete_queryset(
        self, request: HttpRequest, queryset: QuerySet[PluginMcpServer]
    ) -> None:
        for server in queryset:
            if self.has_delete_permission(request, server):
                server.delete()


@admin.register(PluginCredentialRequirement)
class PluginCredentialRequirementAdmin(admin.ModelAdmin[PluginCredentialRequirement]):
    """Credential requirements of every plugin."""

    list_display = ["key", "plugin", "credential_service", "required"]
    list_filter = ["required", "plugin"]
    readonly_fields = ["id", "created_at", "updated_at"]


@admin.register(OrgPluginActivation)
class OrgPluginActivationAdmin(admin.ModelAdmin[OrgPluginActivation]):
    """Which plugins each organization released."""

    list_display = ["id", "organization", "plugin", "created_at"]
    list_filter = ["organization", "plugin"]
    readonly_fields = ["id", "created_at", "updated_at"]


@admin.register(WorkspacePluginActivation)
class WorkspacePluginActivationAdmin(admin.ModelAdmin[WorkspacePluginActivation]):
    """Which plugins each workspace enabled."""

    list_display = ["id", "workspace", "plugin", "created_at"]
    list_filter = ["plugin"]
    readonly_fields = ["id", "created_at", "updated_at"]
