"""Django application of the published mobile apps."""

from django.apps import AppConfig

# Django loads the AppConfig by its dotted path (INSTALLED_APPS).
__all__ = ["MobileAppsConfig"]


class MobileAppsConfig(AppConfig):
    """Expo apps agents publish to their user's OpenCuria mobile app."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.mobile_apps"
    verbose_name = "Mobile apps"
