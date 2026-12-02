#!/usr/bin/env python
"""Django's command-line utility for administrative tasks."""

from __future__ import annotations

import sys


def main() -> None:
    """Run administrative tasks."""
    try:
        from django.core.management import execute_from_command_line

        from config.settings import select_settings_module
    except ImportError as exc:
        raise ImportError(
            "Couldn't import Django. Are you sure it's installed and "
            "available on your PYTHONPATH environment variable? Did you "
            "forget to activate a virtual environment?"
        ) from exc
    select_settings_module()
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
