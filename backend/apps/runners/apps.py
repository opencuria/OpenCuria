from __future__ import annotations

from django.apps import AppConfig
from django.db.models.signals import post_migrate


class RunnersConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.runners"
    verbose_name = "Runners"

    def ready(self) -> None:
        """Guard plugin credentials and seed the global image recipes."""
        from apps.runners.services import catalog

        from . import signals  # noqa: F401 -- registers the receivers

        post_migrate.connect(catalog.seed, sender=self)
