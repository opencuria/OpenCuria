"""Django app configuration of the web previews."""

from __future__ import annotations

from django.apps import AppConfig
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

# Django loads the AppConfig by its dotted path (INSTALLED_APPS).
__all__ = ["PreviewsConfig"]


class PreviewsConfig(AppConfig):
    """Web previews of workspace processes (no models of their own)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.previews"
    verbose_name = "Web previews"

    def ready(self) -> None:
        """Refuse to start with a malformed preview configuration."""
        from apps.runners.domain.previews import parse_preview_settings

        try:
            parse_preview_settings(
                settings.PUBLIC_URL, settings.PREVIEW_DOMAIN, settings.PREVIEW_PORTS
            )
        except ValueError as exc:
            raise ImproperlyConfigured(str(exc)) from exc
