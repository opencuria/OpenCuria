"""Print which version every runner has."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand
from typing_extensions import override

from apps.runners.enums import RunnerStatus
from apps.runners.services.composition import get_runner_service


class Command(BaseCommand):
    """Tell the installer which runners an update to a new major leaves behind."""

    help = "Print every runner with its version as JSON"

    @override
    def handle(self, *args: object, **options: object) -> None:
        """Print one JSON object; a runner that never told its version has null."""
        runners = get_runner_service().runner_lifecycle.list_runners()
        report = {
            "schema": 1,
            "runners": [
                {
                    "id": str(runner.id),
                    "name": runner.name,
                    "version": runner.version or None,
                    "online": runner.status == RunnerStatus.ONLINE.value,
                }
                for runner in runners
            ],
        }
        self.stdout.write(json.dumps(report, ensure_ascii=False))
