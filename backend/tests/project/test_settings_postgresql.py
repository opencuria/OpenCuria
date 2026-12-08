"""The PostgreSQL test settings are the development settings on another database."""

from __future__ import annotations

import os

from config.settings import development
from tests.support import settings_postgresql
from tests.support.settings_postgresql import postgresql_databases


def _settings(module: object) -> dict[str, object]:
    return {name: value for name, value in vars(module).items() if name.isupper()}


def test_every_development_setting_but_the_database_is_kept():
    kept = _settings(development)
    copied = _settings(settings_postgresql)

    assert copied.keys() == kept.keys()
    assert [name for name in kept if copied[name] is not kept[name]] == ["DATABASES"]
    assert copied["DATABASES"] == postgresql_databases(os.environ)


def test_the_database_is_the_server_the_db_variables_name():
    environ = {
        "DB_NAME": "ci",
        "DB_USER": "runner",
        "DB_PASSWORD": "pw",
        "DB_HOST": "/run/postgresql",
        "DB_PORT": "55432",
    }

    assert postgresql_databases(environ) == {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": "ci",
            "USER": "runner",
            "PASSWORD": "pw",
            "HOST": "/run/postgresql",
            "PORT": "55432",
        }
    }


def test_without_db_variables_the_production_defaults_apply():
    assert postgresql_databases({})["default"] == {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "opencuria",
        "USER": "opencuria",
        "PASSWORD": "",
        "HOST": "localhost",
        "PORT": "5432",
    }
