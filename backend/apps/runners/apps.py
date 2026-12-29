"""Django application of runners, workspaces and runtime images."""

from __future__ import annotations

from django.apps import AppConfig
from django.db.models.signals import post_migrate

# Django loads the AppConfig by its dotted path (INSTALLED_APPS).
__all__ = ["RunnersConfig"]


class RunnersConfig(AppConfig):
    """Connect the app's signal receivers and seed the global image recipes."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.runners"
    verbose_name = "Runners"

    def ready(self) -> None:
        """Connect the receivers and the recipe seed after migrations."""
        from apps.runners import signals
        from apps.runners.services import catalog

        signals.connect()
        post_migrate.connect(catalog.seed, sender=self)
