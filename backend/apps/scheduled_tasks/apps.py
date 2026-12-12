"""Django application of the scheduled tasks."""

from django.apps import AppConfig

# Django loads the AppConfig by its dotted path (INSTALLED_APPS).
__all__ = ["ScheduledTasksConfig"]


class ScheduledTasksConfig(AppConfig):
    """Scheduled prompts that start harness runs and keep their history."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.scheduled_tasks"
    verbose_name = "Scheduled tasks"

    def ready(self) -> None:
        """Subscribe task history to harness run events."""
        from apps.scheduled_tasks import signals

        signals.connect()
