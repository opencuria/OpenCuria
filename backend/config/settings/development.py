"""
Development settings for opencuria backend.

SQLite, DEBUG=True, relaxed security.
"""

from __future__ import annotations

import base64
import hashlib
import os

from .base import *  # noqa: F403 -- extends the base settings
from .base import BASE_DIR, LOG_LEVEL
from .logging_setup import logging_settings

DEBUG = True

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "development-only-insecure-secret-key")
# Development databases hold no real secrets; derive a key when none is set.
CREDENTIAL_ENCRYPTION_KEY = os.getenv("CREDENTIAL_ENCRYPTION_KEY") or (
    base64.urlsafe_b64encode(hashlib.sha256(SECRET_KEY.encode()).digest()).decode()
)

MCP_OAUTH_CALLBACK_URL = os.getenv(
    "MCP_OAUTH_CALLBACK_URL", "http://127.0.0.1:8000/api/v1/mcp-oauth/callback/"
).strip()
MCP_OAUTH_FRONTEND_RETURN_URL = os.getenv(
    "MCP_OAUTH_FRONTEND_RETURN_URL", "http://127.0.0.1:5173/?settings=credentials"
).strip()

# Everyone can derive the push identity of the default secret key above, and
# development servers would share it at the public push proxy: push stays off
# unless PUSH_PROXY_URL is set (with a DJANGO_SECRET_KEY of your own).
PUSH_PROXY_URL = os.getenv("PUSH_PROXY_URL", "").strip()

ALLOWED_HOSTS = ["*"]

# The Vite dev server of the web app; it proxies the API on the same origin.
PUBLIC_URL = os.getenv("PUBLIC_URL", "http://127.0.0.1:5173").strip().rstrip("/")
CSRF_TRUSTED_ORIGINS = [PUBLIC_URL, "http://localhost:5173", "http://127.0.0.1:5173"]

# SQLite for local development
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.getenv("SQLITE_PATH", str(BASE_DIR / "db.sqlite3")),
        "OPTIONS": {
            # Acquire the writer reservation before any atomic-block reads.
            # A DEFERRED read-to-write upgrade can fail without honoring timeout.
            "transaction_mode": "IMMEDIATE",
            "timeout": 20,
        },
    }
}

# CORS — allow all origins in development
CORS_ALLOW_ALL_ORIGINS = True
SIO_CORS_ALLOWED_ORIGINS = "*"

# The development server is plain HTTP.
DESKTOP_COOKIE_SECURE = False

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}
# Development never runs collectstatic: WhiteNoise serves the apps' static
# files through the finders and rescans them per request. Explicit, not
# derived from DEBUG, so the test runner (DEBUG off) serves them the same way.
WHITENOISE_USE_FINDERS = True
WHITENOISE_AUTOREFRESH = True

# Readable key-value lines instead of the production JSON lines.
LOGGING = logging_settings(LOG_LEVEL, "console")
