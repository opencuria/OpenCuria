"""Django app configuration for the credentials app."""

from __future__ import annotations

from django.apps import AppConfig
from django.db.models.signals import post_migrate


class CredentialsConfig(AppConfig):
    """Configuration for the credentials app."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.credentials"
    verbose_name = "Credentials"

    def ready(self) -> None:
        """Seed the service catalog and activations for new organizations."""
        from apps.credentials.services import catalog

        from . import signals  # noqa: F401 -- registers the receivers

        post_migrate.connect(catalog.seed, sender=self)
