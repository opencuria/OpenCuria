"""The PostgreSQL database of every environment, read from the ``DB_*`` variables.

Development, tests and installations share the engine, so migrations, locks and
queries that work in one work in the others.
"""

from __future__ import annotations

from collections.abc import Mapping

#: A server that dies in the wrong moment, with its container, says no goodbye. Without
#: these limits a new connection waits for it for a minute and a query for a quarter of
#: an hour, although the next server is there within seconds. A slow query is not cut
#: off: the server's machine answers for it.
_CONNECT_SECONDS = 5
_SILENT_SECONDS = 15
_SILENCE = {
    "connect_timeout": _CONNECT_SECONDS,
    "tcp_user_timeout": _SILENT_SECONDS * 1000,
    "keepalives_idle": _SILENT_SECONDS,
    "keepalives_interval": 5,
    "keepalives_count": 3,
}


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
            "OPTIONS": dict(_SILENCE),
        }
    }
