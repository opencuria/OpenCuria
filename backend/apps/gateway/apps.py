"""Django app configuration of the workspace gateway."""

from __future__ import annotations

from django.apps import AppConfig

# Django loads the AppConfig by its dotted path (INSTALLED_APPS).
__all__ = ["GatewayConfig"]


class GatewayConfig(AppConfig):
    """Forwarding from browsers and apps to workspace processes (no models)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.gateway"
    verbose_name = "Workspace gateway"
