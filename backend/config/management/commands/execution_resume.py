"""End a pause of the execution workers."""

from __future__ import annotations

from django.core.management.base import BaseCommand
from typing_extensions import override

from apps.harness.execution.administration import resume_execution


class Command(BaseCommand):
    """Let the active worker admit runs again."""

    help = "End execution_pause: agent runs are admitted again"

    @override
    def handle(self, *args: object, **options: object) -> None:
        """End the pause of every worker; without one do nothing."""
        resume_execution()
        self.stdout.write("Agent execution goes on")
