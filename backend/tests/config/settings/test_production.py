"""Production settings fail closed on weak secrets and use the shared Redis.

They also admit the hosts the bundled compose setup sends requests under.
"""

from __future__ import annotations

import re
import secrets
import subprocess
from urllib.parse import urlsplit

import pytest
from cryptography.fernet import Fernet

from tests.config.interpreter_fixtures import BACKEND_DIR, run_python

REPOSITORY = BACKEND_DIR.parent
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


def test_production_reuses_postgresql_connections() -> None:
    """The engine keeps idle connections, so Django must not expire them."""
    result = run_python(
        "from django.db import connections; "
        "connection = connections['default']; "
        "print(connection.vendor, type(connection).__module__, "
        "connection.settings_dict['CONN_MAX_AGE'])",
        DJANGO_SETTINGS_MODULE="config.settings.production",
        DJANGO_SECRET_KEY=STRONG_SECRET,
        CREDENTIAL_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        MCP_OAUTH_CALLBACK_URL="https://cp.example.com/api/v1/mcp-oauth/callback/",
        MCP_OAUTH_FRONTEND_RETURN_URL="https://cp.example.com/",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["postgresql", "common.postgresql.base", "None"]


def _compose_allowed_hosts(env_value: str | None) -> str:
    """Return DJANGO_ALLOWED_HOSTS as compose.release.yml hands it over."""
    compose = (REPOSITORY / "compose.release.yml").read_text(encoding="utf-8")
    line = re.search(r"^\s+DJANGO_ALLOWED_HOSTS: (.+)$", compose, re.MULTILINE)
    assert line is not None, "compose.release.yml passes no DJANGO_ALLOWED_HOSTS"
    # Compose interpolation of ${NAME:-default} from the installation's .env.
    return re.sub(
        r"\$\{DJANGO_ALLOWED_HOSTS:-([^}]*)\}",
        lambda default: env_value or default[1],
        line[1],
    )


@pytest.mark.parametrize("env_value", [None, "cp.example.com,127.0.0.1"])
def test_the_bundled_proxy_may_ask_whether_a_preview_gets_a_certificate(
    env_value: str | None,
) -> None:
    """Caddy asks through its own port for the backend, under the name of that.

    A host Django refuses answers 400, and Caddy then gets no certificate.
    """
    caddyfile = (REPOSITORY / "Caddyfile").read_text(encoding="utf-8")
    ask = re.search(r"^\s*ask (\S+)$", caddyfile, re.MULTILINE)
    assert ask is not None, "the Caddyfile asks nobody before on-demand certificates"
    host = urlsplit(ask[1]).hostname
    assert host, ask[1]
    result = run_python(
        "from django.conf import settings; "
        "from django.http.request import validate_host; "
        f"print(validate_host({host!r}, settings.ALLOWED_HOSTS), "
        "'cp.example.com' in settings.ALLOWED_HOSTS)",
        DJANGO_SETTINGS_MODULE="config.settings.production",
        DJANGO_SECRET_KEY=STRONG_SECRET,
        CREDENTIAL_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        MCP_OAUTH_CALLBACK_URL="https://cp.example.com/api/v1/mcp-oauth/callback/",
        MCP_OAUTH_FRONTEND_RETURN_URL="https://cp.example.com/",
        DJANGO_ALLOWED_HOSTS=_compose_allowed_hosts(env_value),
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["True", str(env_value is not None)]
