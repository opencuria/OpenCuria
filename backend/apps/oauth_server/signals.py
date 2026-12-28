"""Receive account events: a recovered account keeps no connected app."""

from __future__ import annotations

from apps.accounts.events import on_password_reset
from apps.accounts.models import User
from apps.oauth_server.services.connected_apps import ConnectedAppService


def end_connected_apps(*, user: User, **_signal: object) -> None:
    """Revoke every grant, within the transaction that sets the password."""
    ConnectedAppService().revoke_all(user)


def connect() -> None:
    """Subscribe to password resets."""
    on_password_reset(end_connected_apps)
