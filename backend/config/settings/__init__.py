"""Settings per environment; ``select_settings_module`` picks the active one."""

from __future__ import annotations

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

ENVIRONMENTS = ("production", "development")

#: Optional variables of a source checkout; the process environment wins.
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def select_settings_module() -> None:
    """Point ``DJANGO_SETTINGS_MODULE`` at the ``DJANGO_ENV`` settings unless set.

    ``DJANGO_ENV`` defaults to ``production``; any value other than
    ``production`` or ``development`` is rejected.
    """
    if "DJANGO_SETTINGS_MODULE" in os.environ:
        return
    load_dotenv(ENV_FILE)
    environment = os.getenv("DJANGO_ENV", "production")
    if environment not in ENVIRONMENTS:
        raise ImproperlyConfigured(
            f"DJANGO_ENV must be one of {', '.join(ENVIRONMENTS)}, not {environment!r}"
        )
    os.environ["DJANGO_SETTINGS_MODULE"] = f"{__name__}.{environment}"
