#!/usr/bin/env python
"""Django's command-line utility for administrative tasks."""

from __future__ import annotations

import sys

from django.core.management import execute_from_command_line

from config.settings import select_settings_module


def main() -> None:
    """Run administrative tasks."""
    select_settings_module()
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
