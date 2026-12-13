"""Django app config for the harness app."""

from __future__ import annotations

from django.apps import AppConfig

# Django loads the AppConfig by its dotted path (INSTALLED_APPS).
__all__ = ["HarnessConfig"]


class HarnessConfig(AppConfig):
    """App config for the agent harness."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.harness"

    def ready(self) -> None:
        """Register deletion signals and the runner-service gateway."""
        from apps.harness import signals
        from apps.harness.runner_gateway import RunnerHarnessGateway
        from apps.runners.services.infra.harness_gateway import (
            register_harness_gateway,
        )

        signals.connect()
        register_harness_gateway(RunnerHarnessGateway())
