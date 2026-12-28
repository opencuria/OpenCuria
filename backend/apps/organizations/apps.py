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

    def ready(self) -> None:
        """Let password reset links ask whether their admin still may."""
        from apps.accounts.services.password_reset import register_reset_authority
        from apps.organizations.services.members import may_reset_password

        register_reset_authority(may_reset_password)
