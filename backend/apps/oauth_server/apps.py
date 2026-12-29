"""Django app config for the OAuth authorization server."""

from __future__ import annotations

from django.apps import AppConfig

# Django loads the AppConfig by its dotted path (INSTALLED_APPS).
__all__ = ["OAuthServerConfig"]


class OAuthServerConfig(AppConfig):
    """App config for the OAuth authorization server of the MCP endpoint."""

    name = "apps.oauth_server"
    verbose_name = "OAuth server"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        """End connected apps when their user recovers the account."""
        from apps.oauth_server import signals

        signals.connect()
