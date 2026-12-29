"""
Django base settings for opencuria backend.

Shared settings across all environments.
"""

from __future__ import annotations

import os
from pathlib import Path

import django_stubs_ext
from corsheaders.defaults import default_headers

from config.settings.email_setup import email_settings

# Django classes the type checker treats as generic (ModelAdmin[Model], ...)
# accept subscripts at runtime too.
django_stubs_ext.monkeypatch()

# Build paths: BASE_DIR = backend/
BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Version of the installed release (compose.release.yml); new runners install the
# same. Installations from a source checkout have none: 0.0-local is never
# compared, checked for updates or offered to a runner.
OPENCURIA_VERSION = os.getenv("OPENCURIA_VERSION", "").strip() or "0.0-local"
# Name of the installed release: unique per build, where a version may be built
# twice. Execution workers tell each other apart by it.
OPENCURIA_RELEASE = os.getenv("OPENCURIA_RELEASE", "").strip() or OPENCURIA_VERSION
# Where the newest release is looked up; install.sh uses the same name for mirrors.
OPENCURIA_RELEASE_POINTERS = (
    os.getenv("OPENCURIA_RELEASE_POINTERS", "").strip().rstrip("/")
    or "https://raw.githubusercontent.com/opencuria/OpenCuria/releases"
)
# How long a replaced execution worker lets its runs finish before it asks them
# to continue in the new one.
EXECUTION_HANDOVER_AFTER_SECONDS = float(
    os.getenv("EXECUTION_HANDOVER_AFTER_SECONDS", "600")
)

# Each environment (development.py, production.py) defines what differs:
# DEBUG, SECRET_KEY, CREDENTIAL_ENCRYPTION_KEY, MCP_OAUTH_* URLs,
# PUSH_PROXY_URL, ALLOWED_HOSTS, PUBLIC_URL, CSRF_TRUSTED_ORIGINS, DATABASES,
# STORAGES, SIO_CORS_ALLOWED_ORIGINS, DESKTOP_COOKIE_SECURE and LOGGING.
# Settings modules never redefine a name.

# Host names (or IP literals) of self-hosted model servers on private networks
# that provider base URLs may use; every other provider host must be public.
PROVIDER_PRIVATE_HOSTS = [
    host.strip().lower()
    for host in os.getenv("PROVIDER_PRIVATE_HOSTS", "").split(",")
    if host.strip()
]

# Web previews of workspace processes (README "Web previews"): a port range on
# the host of PUBLIC_URL, or a domain whose subdomains are previews.
# Neither turns previews off; apps.previews validates them on startup.
PREVIEW_PORTS = os.getenv("PREVIEW_PORTS", "").strip()
PREVIEW_DOMAIN = os.getenv("PREVIEW_DOMAIN", "").strip().lower().rstrip(".")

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
    "apps.oauth_server",
    "apps.gateway",
    "apps.mobile_apps",
    "apps.previews",
    "apps.workspace_files",
    "apps.licensing",
    "apps.instance",
    # Composition root: process entry points (management commands) wiring the apps
    "config",
]

MIDDLEWARE = [
    # First, so every other middleware sees the plain body.
    "common.compression.JsonGzipMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Last: the only sync-only middleware decides where Django changes from async
    # to sync. Every middleware above it runs in that one worker thread call; one
    # below it would cost two thread switches per request.
    "whitenoise.middleware.WhiteNoiseMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES: list[dict[str, object]] = [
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

# --- Auth ---

AUTH_USER_MODEL = "accounts.User"
# Signs in to Django's admin only; the API has AUTH_BACKEND_CLASS.
AUTHENTICATION_BACKENDS = ["apps.accounts.admin_login.AdminLoginBackend"]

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

# Optional outgoing email over SMTP (email_setup.py, common/mail.py): password
# reset and invitation mails. Without SMTP_HOST no email leaves the instance;
# features then offer links to copy instead.
_EMAIL = email_settings(os.environ)
SMTP_HOST = _EMAIL.host
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = _EMAIL.host
EMAIL_PORT = _EMAIL.port
EMAIL_HOST_USER = _EMAIL.user
EMAIL_HOST_PASSWORD = _EMAIL.password
EMAIL_USE_TLS = _EMAIL.use_tls
EMAIL_USE_SSL = _EMAIL.use_ssl
EMAIL_TIMEOUT = 15
DEFAULT_FROM_EMAIL = _EMAIL.sender
SERVER_EMAIL = _EMAIL.sender

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"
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


# --- CORS ---

CORS_ALLOW_HEADERS = [*default_headers, "X-Organization-Id"]
# MCP OAuth initiation stores a host-only, state-scoped HttpOnly cookie on
# this backend from the cross-origin browser API request.
CORS_ALLOW_CREDENTIALS = True


# --- Misc ---

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# The Redis every backend process shares (API server, execution service,
# lifecycle worker): runner reply relay and, in production, the cache.
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

# Socket.IO events reach the clients of every backend process (API server and
# execution service) through Redis pub/sub; None keeps them in this process.
SOCKETIO_REDIS_URL: str | None = REDIS_URL

# Streams and requests wait this long for a runner whose connection ended before
# they fail. Shorter than the runner's leases (420 s), which end after them.
RUNNER_RECONNECT_GRACE_SECONDS = float(
    os.getenv("RUNNER_RECONNECT_GRACE_SECONDS", "300")
)

# A chat's Computer Use REPL and desktop reservation close after this idle time.
COMPUTER_USE_SESSION_IDLE_SECONDS = float(
    os.getenv("COMPUTER_USE_SESSION_IDLE_SECONDS", "900")
)

# A Claude run waits this long between turns for its background tasks (shells,
# agents), which wake the agent when they end, before it stops them.
CLAUDE_BACKGROUND_TASK_WAIT_SECONDS = float(
    os.getenv("CLAUDE_BACKGROUND_TASK_WAIT_SECONDS", str(6 * 60 * 60))
)


# --- Logging (structlog over the standard library: logging_setup.py) ---

LOG_LEVEL = os.getenv("DJANGO_LOG_LEVEL", "INFO")
LOGGING_CONFIG = "config.settings.logging_setup.configure_logging"
