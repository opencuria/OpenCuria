"""Write the REST contract (OpenAPI document) to ``contracts/openapi.json``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from typing_extensions import override

from config.openapi import CONTRACT_PATH, REGENERATE_COMMAND, render_contract
from config.urls import api


class Command(BaseCommand):
    """Export the API's OpenAPI document, or check that the export is current."""

    help = "Write the OpenAPI document of the REST API to contracts/openapi.json"

    @override
    def add_arguments(self, parser: CommandParser) -> None:
        """Accept ``--check`` and an output path."""
        parser.add_argument(
            "--check",
            action="store_true",
            help="Fail if the file differs from the live schema instead of writing.",
        )
        parser.add_argument("--output", type=Path, default=CONTRACT_PATH)

    @override
    def handle(self, *args: Any, **options: Any) -> None:
        """Write (or compare) the deterministic rendering of the document."""
        output: Path = options["output"]
        document = render_contract(api)
        if options["check"]:
            current = output.read_text(encoding="utf-8") if output.exists() else ""
            if current != document:
                msg = f"{output} is out of date; run `{REGENERATE_COMMAND}`."
                raise CommandError(msg)
            return
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(document, encoding="utf-8")
        self.stdout.write(f"Wrote {output}")
