"""
Production settings for opencuria backend.

PostgreSQL, DEBUG=False, strict security.
"""

from __future__ import annotations

import os

from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403 -- extends the base settings
from .base import LOG_LEVEL, REDIS_URL
from .logging_setup import logging_settings

DEBUG = False

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "")
if (
    len(SECRET_KEY) < 50
    or len(set(SECRET_KEY)) < 5
    or SECRET_KEY.lower().startswith(("change", "insecure", "django-insecure"))
):
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY must be a random value of at least 50 characters"
    )

CREDENTIAL_ENCRYPTION_KEY = os.getenv("CREDENTIAL_ENCRYPTION_KEY", "")
try:
    Fernet(CREDENTIAL_ENCRYPTION_KEY)
except ValueError as exc:
    raise ImproperlyConfigured(
        "CREDENTIAL_ENCRYPTION_KEY must be a Fernet key. Generate one with: "
        'python -c "from cryptography.fernet import Fernet; '
        'print(Fernet.generate_key().decode())"'
    ) from exc

MCP_OAUTH_CALLBACK_URL = os.getenv("MCP_OAUTH_CALLBACK_URL", "").strip()
MCP_OAUTH_FRONTEND_RETURN_URL = os.getenv("MCP_OAUTH_FRONTEND_RETURN_URL", "").strip()
if not MCP_OAUTH_CALLBACK_URL or not MCP_OAUTH_FRONTEND_RETURN_URL:
    raise ImproperlyConfigured(
        "MCP_OAUTH_CALLBACK_URL and MCP_OAUTH_FRONTEND_RETURN_URL must be set "
        "in production"
    )

# Mobile push goes only through this end-to-end encrypted push proxy; it must
# match the proxy built into the mobile app. Empty turns mobile push off.
PUSH_PROXY_URL = os.getenv("PUSH_PROXY_URL", "https://push.opencuria.dev").strip()

ALLOWED_HOSTS = [
    h.strip()
    for h in [*os.getenv("DJANGO_ALLOWED_HOSTS", "").split(","), "localhost"]
    if h.strip()
]

# Shared by all backend processes: login throttles, desktop ticket nonces.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,
    }
}

# The bundled proxy puts the client address last in X-Forwarded-For.
NINJA_NUM_PROXIES = 1

# PostgreSQL for production
DATABASES = {
    "default": {
        # Django's PostgreSQL backend; requests reuse each other's connections.
        "ENGINE": "common.postgresql",
        "NAME": os.getenv("DB_NAME", "opencuria"),
        "USER": os.getenv("DB_USER", "opencuria"),
        "PASSWORD": os.getenv("DB_PASSWORD", ""),
        "HOST": os.getenv("DB_HOST", "localhost"),
        "PORT": os.getenv("DB_PORT", "5432"),
        # The engine bounds how long connections stay open.
        "CONN_MAX_AGE": None,
    }
}

# CSRF
CSRF_TRUSTED_ORIGINS = os.getenv(
    "CSRF_TRUSTED_ORIGINS",
    os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:5173"),
).split(",")

# The web app's origin (compose: PUBLIC_URL), where previews send logins.
PUBLIC_URL = (
    os.getenv("PUBLIC_URL", "").strip() or CSRF_TRUSTED_ORIGINS[0].strip()
).rstrip("/")

# Compose sets CSRF_TRUSTED_ORIGINS to PUBLIC_URL; the proxy terminates TLS.
DESKTOP_COOKIE_SECURE = all(
    origin.strip().startswith("https://") for origin in CSRF_TRUSTED_ORIGINS
)

# CORS
CORS_ALLOWED_ORIGINS = os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:5173").split(
    ","
)

# Socket.IO CORS — used by common.realtime
SIO_CORS_ALLOWED_ORIGINS = os.getenv(
    "SIO_CORS_ALLOWED_ORIGINS",
    os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:5173"),
).split(",")

# Static files — use manifest storage for cache-busting fingerprints
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

# Security
SECURE_CONTENT_TYPE_NOSNIFF = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
X_FRAME_OPTIONS = "DENY"
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# One JSON object per line for the log collector.
LOGGING = logging_settings(LOG_LEVEL, "json")
