"""Django app configuration for the instance app."""

from __future__ import annotations

from django.apps import AppConfig

# Django loads the AppConfig by its dotted path (INSTALLED_APPS).
__all__ = ["InstanceConfig"]


class InstanceConfig(AppConfig):
    """The installation itself: its version and the hint at a newer one."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.instance"
    verbose_name = "Instance"
