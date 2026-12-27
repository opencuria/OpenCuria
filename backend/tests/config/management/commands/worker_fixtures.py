"""Execution workers as the installer's commands see them."""

from __future__ import annotations

import json
from io import StringIO

from django.core.management import call_command

from apps.harness.execution.administration import ExecutionStatus


def run_command(*args: str) -> str:
    """Return what ``manage.py`` prints for *args*."""
    printed = StringIO()
    call_command(*args, stdout=printed)
    return printed.getvalue()


def status() -> ExecutionStatus:
    """Return the workers as ``execution_status`` prints them."""
    return json.loads(run_command("execution_status"))


def states() -> dict[str, str]:
    """Return the state of each worker by its release."""
    return {worker["release"]: worker["state"] for worker in status()["workers"]}
