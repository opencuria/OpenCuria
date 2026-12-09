"""Settings fail closed: production unless development is chosen explicitly."""

from __future__ import annotations

import os
import secrets
import subprocess
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured

import config.settings as settings_package
from tests.config.interpreter_fixtures import run_python

STRONG_SECRET = secrets.token_urlsafe(48)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Unset the selector variables; return a private ``.env`` path."""
    for name in ("DJANGO_SETTINGS_MODULE", "DJANGO_ENV"):
        monkeypatch.setenv(name, "recorded")
        monkeypatch.delenv(name)
    env_file = tmp_path / ".env"
    monkeypatch.setattr(settings_package, "ENV_FILE", env_file)
    return env_file


def test_settings_default_to_production(clean_env: Path) -> None:
    settings_package.select_settings_module()

    assert os.environ["DJANGO_SETTINGS_MODULE"] == "config.settings.production"


def test_env_file_selects_development(clean_env: Path) -> None:
    clean_env.write_text("DJANGO_ENV=development\n")

    settings_package.select_settings_module()

    assert os.environ["DJANGO_SETTINGS_MODULE"] == "config.settings.development"


def test_unknown_environment_is_rejected(
    clean_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DJANGO_ENV", "staging")

    with pytest.raises(ImproperlyConfigured, match="DJANGO_ENV"):
        settings_package.select_settings_module()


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


def test_unconfigured_process_fails_closed() -> None:
    """Without DJANGO_ENV and secrets, startup stops instead of using defaults."""
    result = run_python(
        "from pathlib import Path\n"
        "import config.settings as package\n"
        "package.ENV_FILE = Path('/nonexistent/.env')\n"
        "package.select_settings_module()\n"
        "from django.conf import settings\n"
        "settings.SECRET_KEY\n"
    )

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr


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
