"""Django app configuration for the plugins app."""

from __future__ import annotations

from django.apps import AppConfig
from django.db.models.signals import post_migrate

# Django loads the AppConfig by its dotted path (INSTALLED_APPS).
__all__ = ["PluginsConfig"]


class PluginsConfig(AppConfig):
    """Configuration for the plugins app."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.plugins"
    verbose_name = "Plugins"

    def ready(self) -> None:
        """Seed the built-in and catalog plugins after every migrate."""
        from apps.plugins.services import catalog

        post_migrate.connect(catalog.seed, sender=self)
