from __future__ import annotations

from django.apps import AppConfig
from django.db.models.signals import pre_migrate


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.accounts"
    verbose_name = "Accounts"

    def ready(self) -> None:
        """Refuse unknown (pre-1.0 or newer) databases before any migration."""
        from common.migration_guard import refuse_unknown_migrations

        pre_migrate.connect(refuse_unknown_migrations, sender=self)
