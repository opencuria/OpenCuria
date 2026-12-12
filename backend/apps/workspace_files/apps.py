"""Django app configuration for the workspace files app."""

from __future__ import annotations

from django.apps import AppConfig

# Django loads the AppConfig by its dotted path (INSTALLED_APPS).
__all__ = ["WorkspaceFilesConfig"]


class WorkspaceFilesConfig(AppConfig):
    """Configuration for the workspace files app (no models)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.workspace_files"
    verbose_name = "Workspace files"
