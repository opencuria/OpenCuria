"""Django application of the mobile push notifications."""

from django.apps import AppConfig

# Django loads the AppConfig by its dotted path (INSTALLED_APPS).
__all__ = ["NotificationsConfig"]


class NotificationsConfig(AppConfig):
    """Connect mobile delivery to the harness's public lifecycle events."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.notifications"

    def ready(self) -> None:
        """Register consumers without coupling the harness to this app."""
        from apps.notifications import signals
        from apps.notifications.configuration import get_push_settings

        signals.connect()
        get_push_settings()
