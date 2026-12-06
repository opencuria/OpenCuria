"""Django application of the published mobile apps."""

from django.apps import AppConfig


class MobileAppsConfig(AppConfig):
    """Expo apps agents publish to their user's OpenCuria mobile app."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.mobile_apps"
    verbose_name = "Mobile apps"
