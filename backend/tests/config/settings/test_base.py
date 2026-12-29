"""Base settings read the environment; empty compose values keep the defaults."""

from __future__ import annotations

import pytest
from django.utils.module_loading import import_string

from config.settings import base
from tests.config.interpreter_fixtures import run_python


def test_private_provider_hosts_are_trimmed_lowercase_and_never_empty() -> None:
    result = run_python(
        f"import {base.__name__} as base; print(base.PROVIDER_PRIVATE_HOSTS)",
        PROVIDER_PRIVATE_HOSTS=" Lab.Local , ,10.0.0.5,",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "['lab.local', '10.0.0.5']"


def test_requests_change_to_the_worker_thread_once() -> None:
    """A sync-only middleware above an async one costs two thread switches each."""
    async_capable = [
        getattr(import_string(path), "async_capable", False) for path in base.MIDDLEWARE
    ]

    assert async_capable == sorted(async_capable, reverse=True)


def test_empty_compose_values_keep_the_auth_defaults() -> None:
    """compose.release.yml passes the optional SSO variables, empty when unset."""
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


def _email_settings(**env: str) -> list[str]:
    result = run_python(
        "from django.conf import settings as s; print(s.SMTP_HOST, s.EMAIL_PORT, "
        "s.EMAIL_USE_TLS, s.EMAIL_USE_SSL, s.EMAIL_HOST_USER, s.DEFAULT_FROM_EMAIL, "
        "sep='|')",
        DJANGO_SETTINGS_MODULE="config.settings.development",
        **env,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip().split("|")


def test_empty_compose_values_leave_email_off() -> None:
    assert _email_settings(
        SMTP_HOST="",
        SMTP_PORT="",
        SMTP_USER="",
        SMTP_PASSWORD="",
        SMTP_SENDER="",
        SMTP_SECURITY="",
    ) == ["", "587", "True", "False", "", ""]


def test_smtp_variables_configure_django_email() -> None:
    assert _email_settings(
        SMTP_HOST="mail.example.com",
        SMTP_PORT="2525",
        SMTP_USER="bot@example.com",
        SMTP_SECURITY="ssl",
    ) == [
        "mail.example.com",
        "2525",
        "False",
        "True",
        "bot@example.com",
        "bot@example.com",
    ]
