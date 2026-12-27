"""Let the execution workers admit nothing for a while."""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError, CommandParser
from typing_extensions import override

from apps.harness.execution.administration import pause_execution

DEFAULT_SECONDS = 600


class Command(BaseCommand):
    """Pause the workers; new requests wait and runs stop at a safe point.

    ``execution_status`` tells which runs still execute. The pause ends with
    ``execution_resume`` or, when nobody calls that, by itself.
    """

    help = "Admit no agent runs until execution_resume, or for --seconds at most"

    @override
    def add_arguments(self, parser: CommandParser) -> None:
        """Accept the limit."""
        parser.add_argument(
            "--seconds",
            type=float,
            default=DEFAULT_SECONDS,
            help="When the pause ends by itself (default: %(default)s).",
        )

    @override
    def handle(self, *args: object, seconds: float, **options: object) -> None:
        """Start (or prolong) the pause and return at once."""
        if seconds <= 0:
            raise CommandError("--seconds must be positive")
        pause_execution(seconds)
        self.stdout.write(f"Agent execution pauses for at most {seconds:g} seconds")
