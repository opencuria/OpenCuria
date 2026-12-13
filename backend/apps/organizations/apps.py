"""Django app configuration for the organizations app."""

from __future__ import annotations

from django.apps import AppConfig

# Django loads the AppConfig by its dotted path (INSTALLED_APPS).
__all__ = ["OrganizationsConfig"]


class OrganizationsConfig(AppConfig):
    """Configuration for the organizations app (tenants and memberships)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.organizations"
    verbose_name = "Organizations"
