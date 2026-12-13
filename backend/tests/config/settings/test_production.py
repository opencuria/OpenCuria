"""Production settings fail closed on weak secrets and use the shared Redis."""

from __future__ import annotations

import secrets
import subprocess

import pytest
from cryptography.fernet import Fernet

from tests.config.interpreter_fixtures import run_python

STRONG_SECRET = secrets.token_urlsafe(48)


def _load_production(**env: str) -> subprocess.CompletedProcess[str]:
    return run_python(
        "from django.conf import settings; print(settings.DEBUG, "
        "settings.NINJA_NUM_PROXIES, settings.CACHES['default']['BACKEND'], "
        "settings.DESKTOP_COOKIE_SECURE)",
        DJANGO_SETTINGS_MODULE="config.settings.production",
        MCP_OAUTH_CALLBACK_URL="https://cp.example.com/api/v1/mcp-oauth/callback/",
        MCP_OAUTH_FRONTEND_RETURN_URL="https://cp.example.com/",
        **env,
    )


@pytest.mark.parametrize(
    ("public_url", "secure_cookie"),
    [("https://cp.example.com", "True"), ("http://203.0.113.7", "False")],
)
def test_production_accepts_generated_secrets(
    public_url: str, secure_cookie: str
) -> None:
    result = _load_production(
        DJANGO_SECRET_KEY=STRONG_SECRET,
        CREDENTIAL_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        CSRF_TRUSTED_ORIGINS=public_url,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [
        "False",
        "1",
        "django.core.cache.backends.redis.RedisCache",
        secure_cookie,
    ]


@pytest.mark.parametrize(
    "secret_key",
    ["", "change-me-in-production", "insecure-" + "x" * 60, "ab" * 40],
)
def test_production_rejects_weak_secret_keys(secret_key: str) -> None:
    result = _load_production(
        DJANGO_SECRET_KEY=secret_key,
        CREDENTIAL_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    )

    assert result.returncode != 0
    assert "ImproperlyConfigured: DJANGO_SECRET_KEY" in result.stderr


@pytest.mark.parametrize(
    "encryption_key", [None, "CHANGE_ME_generate_a_fernet_key", "not-a-key"]
)
def test_production_requires_a_fernet_key(encryption_key: str | None) -> None:
    env = {"DJANGO_SECRET_KEY": STRONG_SECRET}
    if encryption_key is not None:
        env["CREDENTIAL_ENCRYPTION_KEY"] = encryption_key

    result = _load_production(**env)

    assert result.returncode != 0
    assert "ImproperlyConfigured: CREDENTIAL_ENCRYPTION_KEY" in result.stderr


def test_production_caches_in_the_shared_redis() -> None:
    result = run_python(
        "from django.conf import settings; "
        "print(settings.CACHES['default']['LOCATION'])",
        DJANGO_SETTINGS_MODULE="config.settings.production",
        DJANGO_SECRET_KEY=STRONG_SECRET,
        CREDENTIAL_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        MCP_OAUTH_CALLBACK_URL="https://cp.example.com/api/v1/mcp-oauth/callback/",
        MCP_OAUTH_FRONTEND_RETURN_URL="https://cp.example.com/",
        REDIS_URL="redis://cache:6379/4",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "redis://cache:6379/4"
