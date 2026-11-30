"""
Django base settings for opencuria backend.

Shared settings across all environments.
"""

from __future__ import annotations

import os
from pathlib import Path

from corsheaders.defaults import default_headers

# Build paths: BASE_DIR = backend/
BASE_DIR = Path(__file__).resolve().parent.parent.parent

# install.sh tag of this deployment (compose.yml); new runners install the same.
# Only authenticated admins see it. Empty for source checkouts.
OPENCURIA_VERSION = os.getenv("OPENCURIA_VERSION", "").strip()

# SECRET_KEY and CREDENTIAL_ENCRYPTION_KEY are set per environment.
MCP_OAUTH_CALLBACK_URL = os.getenv("MCP_OAUTH_CALLBACK_URL", "").strip()
MCP_OAUTH_FRONTEND_RETURN_URL = os.getenv("MCP_OAUTH_FRONTEND_RETURN_URL", "").strip()

# Host names (or IP literals) of self-hosted model servers on private networks
# that provider base URLs may use; every other provider host must be public.
PROVIDER_PRIVATE_HOSTS = [
    host.strip().lower()
    for host in os.getenv("PROVIDER_PRIVATE_HOSTS", "").split(",")
    if host.strip()
]

# Hosting-owned push key files, validated and loaded at startup.
# Leave all APNs values or the FCM path empty to disable that provider.
APNS_TEAM_ID = os.getenv("APNS_TEAM_ID", "").strip()
APNS_KEY_ID = os.getenv("APNS_KEY_ID", "").strip()
APNS_PRIVATE_KEY_FILE = os.getenv("APNS_PRIVATE_KEY_FILE", "").strip()
FCM_SERVICE_ACCOUNT_FILE = os.getenv("FCM_SERVICE_ACCOUNT_FILE", "").strip()

DEBUG = False

ALLOWED_HOSTS: list[str] = []

# Voice input sends up to 8 MiB of compressed audio as base64 JSON. Keep the
# request bounded while allowing ten-minute recordings and pointing manifests.
DATA_UPLOAD_MAX_MEMORY_SIZE = 12 * 1024 * 1024


# --- Application definition ---

INSTALLED_APPS = [
    # Django
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Third-party
    "corsheaders",
    # Local apps
    "apps.accounts",
    "apps.organizations",
    "apps.runners",
    "apps.credentials",
    "apps.harness",
    "apps.scheduled_tasks",
    "apps.notifications",
    "apps.plugins",
    "apps.mcp_app",
    "apps.mobile_apps",
    "apps.workspace_files",
    "apps.licensing",
]

MIDDLEWARE = [
    # First, so every other middleware sees the plain body.
    "common.compression.JsonGzipMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# --- Database ---
# Overridden per environment

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}


# --- Auth ---

AUTH_USER_MODEL = "accounts.User"

# JWT settings (used by DjangoJWTBackend, ignored by KeycloakBackend)
JWT_ACCESS_TOKEN_LIFETIME_MINUTES = int(
    os.getenv("JWT_ACCESS_TOKEN_LIFETIME_MINUTES", "1440")
)
JWT_REFRESH_TOKEN_LIFETIME_DAYS = int(
    os.getenv("JWT_REFRESH_TOKEN_LIFETIME_DAYS", "30")
)

# Pluggable auth backend (an AuthBackend subclass path). Compose passes every
# variable below, so an empty value means the default.
AUTH_BACKEND_CLASS = (
    os.getenv("AUTH_BACKEND_CLASS", "").strip()
    or "apps.accounts.auth_backends.DjangoJWTBackend"
)

# Optional external SSO (Keycloak-compatible OIDC)
SSO_ENABLED = os.getenv("SSO_ENABLED", "false").lower() in {"1", "true", "yes", "on"}
SSO_PROVIDER = os.getenv("SSO_PROVIDER", "keycloak").strip().lower() or "keycloak"
SSO_KEYCLOAK_BASE_URL = os.getenv("SSO_KEYCLOAK_BASE_URL", "").strip().rstrip("/")
SSO_KEYCLOAK_REALM = os.getenv("SSO_KEYCLOAK_REALM", "").strip()
SSO_KEYCLOAK_CLIENT_ID = os.getenv("SSO_KEYCLOAK_CLIENT_ID", "").strip()
SSO_KEYCLOAK_CLIENT_SECRET = os.getenv("SSO_KEYCLOAK_CLIENT_SECRET", "").strip()
SSO_KEYCLOAK_SCOPE = (
    os.getenv("SSO_KEYCLOAK_SCOPE", "").strip() or "openid email profile"
)

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"  # noqa: E501
    },
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]


# --- Internationalization ---

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True


# --- Static files ---

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# Uploaded and published files (e.g. agent-built apps). Backend and execution
# processes must share this directory, so deployments point it at their volume.
MEDIA_ROOT = Path(os.getenv("MEDIA_ROOT", str(BASE_DIR / "media")))

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}


# --- CORS ---

CORS_ALLOW_HEADERS = list(default_headers) + [
    "X-Organization-Id",
]
# MCP OAuth initiation stores a host-only, state-scoped HttpOnly cookie on
# this backend from the cross-origin browser API request.
CORS_ALLOW_CREDENTIALS = True


# --- Misc ---

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Socket.IO CORS — default allows all in dev, restricted in production.py
SIO_CORS_ALLOWED_ORIGINS = "*"

# Mark the desktop viewer cookie Secure (production: the public URL is https).
DESKTOP_COOKIE_SECURE = False

# A chat's Computer Use REPL and desktop reservation close after this idle time.
COMPUTER_USE_SESSION_IDLE_SECONDS = float(
    os.getenv("COMPUTER_USE_SESSION_IDLE_SECONDS", "900")
)


# --- Logging (structlog) ---

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "structured": {
            "()": "django.utils.log.ServerFormatter",
            "format": "%(asctime)s %(levelname)s %(name)s %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "structured",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": os.getenv("DJANGO_LOG_LEVEL", "INFO"),
    },
    "loggers": {
        # APNs destinations contain private device tokens in their URL paths.
        "httpx": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        "httpcore": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        "hpack": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        "h2": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        "django": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "apps": {
            "handlers": ["console"],
            "level": "DEBUG",
            "propagate": False,
        },
    },
}
