"""Every environment runs on the PostgreSQL database the ``DB_*`` variables name."""

from __future__ import annotations

from config.settings.database_setup import postgresql_databases


def test_the_variables_name_the_database() -> None:
    environ = {
        "DB_NAME": "ci",
        "DB_USER": "runner",
        "DB_PASSWORD": "pw",
        "DB_HOST": "/run/postgresql",
        "DB_PORT": "55432",
    }

    assert postgresql_databases(environ) == {
        "default": {
            "ENGINE": "common.postgresql",
            "NAME": "ci",
            "USER": "runner",
            "PASSWORD": "pw",
            "HOST": "/run/postgresql",
            "PORT": "55432",
            "CONN_MAX_AGE": None,
        }
    }


def test_without_variables_the_database_is_local_and_has_no_password() -> None:
    assert postgresql_databases({})["default"] == {
        "ENGINE": "common.postgresql",
        "NAME": "opencuria",
        "USER": "opencuria",
        "PASSWORD": "",
        "HOST": "localhost",
        "PORT": "5432",
        "CONN_MAX_AGE": None,
    }
