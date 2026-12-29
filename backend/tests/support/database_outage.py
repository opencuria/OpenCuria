"""A database that is away for the code under test."""

from __future__ import annotations

import pytest
from django.db import OperationalError

from common.postgresql.base import DatabaseWrapper


def take_database_away(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail every query as after a longer outage, until *monkeypatch* undoes it."""

    def lose_connection(_connection: DatabaseWrapper) -> None:
        raise OperationalError("server closed the connection unexpectedly")

    monkeypatch.setattr(DatabaseWrapper, "ensure_connection", lose_connection)
