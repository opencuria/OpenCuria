"""Print which execution workers there are and what they do."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand
from typing_extensions import override

from apps.harness.execution.administration import execution_status


class Command(BaseCommand):
    """Print the execution workers as JSON (``ExecutionStatus``)."""

    help = "Print the execution workers, their state and their runs as JSON"

    @override
    def handle(self, *args: object, **options: object) -> None:
        """Print one JSON object."""
        self.stdout.write(json.dumps(execution_status(), indent=2))
