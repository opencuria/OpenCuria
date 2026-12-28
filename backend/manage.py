#!/usr/bin/env python
"""Django's command-line utility for administrative tasks."""

from __future__ import annotations

import signal
import sys
from types import FrameType

from django.core.management import execute_from_command_line

from config.settings import select_settings_module


def _end(signum: int, _frame: FrameType | None) -> None:
    """End a command that does not handle the signal itself, or not yet."""
    sys.exit(128 + signum)


def main() -> None:
    """Run administrative tasks."""
    # Without a handler, a container's first process ignores SIGTERM: a worker
    # stopped while it still started would miss it and be killed with its runs.
    signal.signal(signal.SIGTERM, _end)
    select_settings_module()
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
