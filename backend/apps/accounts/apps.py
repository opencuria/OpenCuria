"""Django app configuration for the accounts app."""

from __future__ import annotations

from django.apps import AppConfig
from django.db.models.signals import pre_migrate

from common.migration_guard import refuse_unknown_migrations

# Django loads the AppConfig by its dotted path (INSTALLED_APPS).
__all__ = ["AccountsConfig"]


class AccountsConfig(AppConfig):
    """Configuration for the accounts app (the custom user model)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.accounts"
    verbose_name = "Accounts"

    def ready(self) -> None:
        """Refuse unknown (pre-1.0 or newer) databases before any migration."""
        pre_migrate.connect(refuse_unknown_migrations, sender=self)
