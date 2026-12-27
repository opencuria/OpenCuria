"""Every environment runs on the PostgreSQL database the ``DB_*`` variables name."""

from __future__ import annotations

import socket
import time

import pytest
from django.db import DEFAULT_DB_ALIAS, OperationalError, connections

from common.postgresql import base
from config.settings.database_setup import postgresql_databases

_LIMITS = {
    "connect_timeout": 5,
    "tcp_user_timeout": 15000,
    "keepalives_idle": 15,
    "keepalives_interval": 5,
    "keepalives_count": 3,
}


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
            "OPTIONS": _LIMITS,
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
        "OPTIONS": _LIMITS,
    }


@pytest.mark.django_db
def test_a_server_that_never_answers_is_given_up_within_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(base, "_server", base.Server())
    with socket.create_server(("127.0.0.1", 0)) as silent:
        port = str(silent.getsockname()[1])
        settings = postgresql_databases({"DB_HOST": "127.0.0.1", "DB_PORT": port})
        database = connections[DEFAULT_DB_ALIAS].copy()
        database.settings_dict = {**database.settings_dict, **settings["default"]}
        database.settings_dict["OPTIONS"] = {**_LIMITS, "connect_timeout": 2}

        started = time.monotonic()
        with pytest.raises(OperationalError, match="timeout expired"):
            database.ensure_connection()

    assert time.monotonic() - started < 4


@pytest.mark.django_db
def test_a_connection_to_a_server_that_vanished_ends_by_itself() -> None:
    connection = connections[DEFAULT_DB_ALIAS]
    connection.ensure_connection()

    # A duplicate: closing it leaves the connection open.
    with socket.fromfd(
        connection.connection.fileno(), socket.AF_INET, socket.SOCK_STREAM
    ) as tcp:
        assert tcp.getsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT) == 15000
        assert tcp.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
        assert tcp.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE) == 15
