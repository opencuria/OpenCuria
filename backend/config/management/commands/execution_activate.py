"""Give the work to one execution worker (the installer's rollback)."""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError, CommandParser
from typing_extensions import override

from apps.harness.contracts.workers import NoSuchWorkerError
from apps.harness.execution.administration import activate_worker


class Command(BaseCommand):
    """Make a live worker the active one; the others drain."""

    help = "Make a live execution worker the active one; the others drain"

    @override
    def add_arguments(self, parser: CommandParser) -> None:
        """Accept the worker."""
        parser.add_argument(
            "worker", help="The worker's owner id, its release or its version"
        )

    @override
    def handle(self, *args: object, worker: str, **options: object) -> None:
        """Switch in one transaction; the workers notice within seconds."""
        try:
            row = activate_worker(worker)
        except NoSuchWorkerError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"Execution worker {row.owner_id} ({row.release}) is active")
