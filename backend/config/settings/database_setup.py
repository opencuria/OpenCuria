"""The PostgreSQL database of every environment, read from the ``DB_*`` variables.

Development, tests and installations share the engine, so migrations, locks and
queries that work in one work in the others.
"""

from __future__ import annotations

from collections.abc import Mapping


def postgresql_databases(environ: Mapping[str, str]) -> dict[str, dict[str, object]]:
    """Return ``DATABASES`` for the database the ``DB_*`` variables name."""
    return {
        "default": {
            # Django's PostgreSQL backend; requests reuse each other's connections.
            "ENGINE": "common.postgresql",
            "NAME": environ.get("DB_NAME", "opencuria"),
            "USER": environ.get("DB_USER", "opencuria"),
            "PASSWORD": environ.get("DB_PASSWORD", ""),
            "HOST": environ.get("DB_HOST", "localhost"),
            "PORT": environ.get("DB_PORT", "5432"),
            # The engine bounds how long connections stay open.
            "CONN_MAX_AGE": None,
        }
    }
