"""The development settings with the database on PostgreSQL.

The PostgreSQL-only tests skip on SQLite. Run them against a disposable server
named by the ``DB_*`` variables of the production settings (pytest-django
creates and drops its own ``test_<DB_NAME>`` database)::

    .venv/bin/pytest --ds=tests.support.settings_postgresql <test files>
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from config.settings import development

# Every development setting, copied by name: Django reads the uppercase names.
globals().update(
    {name: value for name, value in vars(development).items() if name.isupper()}
)


def postgresql_databases(environ: Mapping[str, str]) -> dict[str, dict[str, str]]:
    """Return ``DATABASES`` for the PostgreSQL server the ``DB_*`` variables name."""
    return {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": environ.get("DB_NAME", "opencuria"),
            "USER": environ.get("DB_USER", "opencuria"),
            "PASSWORD": environ.get("DB_PASSWORD", ""),
            "HOST": environ.get("DB_HOST", "localhost"),
            "PORT": environ.get("DB_PORT", "5432"),
        }
    }


DATABASES = postgresql_databases(os.environ)
