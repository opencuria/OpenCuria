"""Base settings read the environment; empty compose values keep the defaults."""

from __future__ import annotations

import pytest

from config.settings import base
from tests.config.interpreter_fixtures import run_python


def test_private_provider_hosts_are_trimmed_lowercase_and_never_empty() -> None:
    result = run_python(
        f"import {base.__name__} as base; print(base.PROVIDER_PRIVATE_HOSTS)",
        PROVIDER_PRIVATE_HOSTS=" Lab.Local , ,10.0.0.5,",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "['lab.local', '10.0.0.5']"


def test_empty_compose_values_keep_the_auth_defaults() -> None:
    """compose.yml passes the optional SSO variables, empty when unset."""
    result = run_python(
        "from django.conf import settings; print(settings.AUTH_BACKEND_CLASS, "
        "settings.SSO_ENABLED, settings.SSO_PROVIDER, settings.SSO_KEYCLOAK_SCOPE, "
        "sep='|')",
        DJANGO_SETTINGS_MODULE="config.settings.development",
        AUTH_BACKEND_CLASS="",
        SSO_ENABLED="",
        SSO_PROVIDER="",
        SSO_KEYCLOAK_SCOPE="",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().split("|") == [
        "apps.accounts.auth_backends.DjangoJWTBackend",
        "False",
        "keycloak",
        "openid email profile",
    ]


@pytest.mark.parametrize(
    ("redis_url", "expected"),
    [(None, "redis://localhost:6379/0"), ("redis://redis:6379/1", None)],
)
def test_socketio_events_cross_processes_through_redis(
    redis_url: str | None, expected: str | None
) -> None:
    """API server and execution service share Socket.IO clients via REDIS_URL."""
    env = {"DJANGO_SETTINGS_MODULE": "config.settings.development"}
    if redis_url is not None:
        env["REDIS_URL"] = redis_url

    result = run_python(
        "from django.conf import settings; "
        "print(settings.REDIS_URL, settings.SOCKETIO_REDIS_URL)",
        **env,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [expected or redis_url] * 2
