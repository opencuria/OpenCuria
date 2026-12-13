"""Django app configuration for the licensing app."""

from __future__ import annotations

from django.apps import AppConfig

# Django loads the AppConfig by its dotted path (INSTALLED_APPS).
__all__ = ["LicensingConfig"]


class LicensingConfig(AppConfig):
    """Windows guest licensing: product key pool, user licenses, admission."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.licensing"
    verbose_name = "Licensing"
