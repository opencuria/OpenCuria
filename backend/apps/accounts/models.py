"""
Custom User model for opencuria backend.

Using a custom User model from the start to allow future extension
without migration headaches.
"""

from __future__ import annotations

import enum
import hmac
from datetime import datetime
from typing import ClassVar

from django.contrib.auth import models as auth_models
from django.db import models

from common.models import (
    blank_char,
    creation_timestamp,
    optional_timestamp,
    uuid_primary_key,
)


class APIKeyPermission(str, enum.Enum):
    """
    Fine-grained permissions that can be assigned to an API key.

    Apply to the REST API; ``MCP`` opens the public MCP endpoint instead.
    """

    # Workspaces
    WORKSPACES_READ = "workspaces:read"
    WORKSPACES_CREATE = "workspaces:create"
    WORKSPACES_UPDATE = "workspaces:update"
    WORKSPACES_STOP = "workspaces:stop"
    WORKSPACES_RESUME = "workspaces:resume"
    WORKSPACES_DELETE = "workspaces:delete"

    # Workspace git integration (additive; existing keys are never auto-granted these)
    WORKSPACES_GIT_READ = "workspaces:git_read"
    WORKSPACES_GIT_WRITE = "workspaces:git_write"

    # Terminal
    TERMINAL_ACCESS = "terminal:access"

    # Background processes (additive; existing keys are never auto-granted these)
    WORKSPACES_PROCESSES_READ = "workspaces:processes_read"
    WORKSPACES_PROCESSES_RUN = "workspaces:processes_run"

    # Runners
    RUNNERS_READ = "runners:read"
    RUNNERS_WRITE = "runners:write"

    # Organizations
    ORGANIZATIONS_READ = "organizations:read"
    ORGANIZATIONS_WRITE = "organizations:write"

    # Credentials
    CREDENTIALS_READ = "credentials:read"
    CREDENTIALS_WRITE = "credentials:write"
    ORG_CREDENTIAL_SERVICES_READ = "org_credential_services:read"
    ORG_CREDENTIAL_SERVICES_WRITE = "org_credential_services:write"

    # Images
    IMAGES_READ = "images:read"
    IMAGES_CREATE = "images:create"
    IMAGES_DELETE = "images:delete"
    IMAGES_CLONE = "images:clone"

    # Image definitions
    IMAGE_DEFINITIONS_READ = "image_definitions:read"
    IMAGE_DEFINITIONS_WRITE = "image_definitions:write"
    IMAGE_DEFINITIONS_MANAGE_RUNNERS = "image_definitions:manage_runners"

    # Skills (read-only; skills are edited as part of their plugin)
    SKILLS_READ = "skills:read"

    # Plugins (additive; existing keys are never auto-granted these)
    PLUGINS_READ = "plugins:read"
    PLUGINS_WRITE = "plugins:write"

    # Harness (M6, additive; existing keys are never auto-granted these)
    HARNESS_READ = "harness:read"
    HARNESS_RUN = "harness:run"
    HARNESS_PERMISSIONS = "harness:permissions"
    HARNESS_PROVIDERS = "harness:providers"

    # Public MCP endpoint: every MCP tool in all of the user's organizations
    # (additive; existing keys are never auto-granted it)
    MCP = "mcp"

    @classmethod
    def all_values(cls) -> list[str]:
        """Return all permission string values."""
        return [p.value for p in cls]


class UserManager(auth_models.UserManager["User"]):
    """Custom manager that uses email as the unique identifier.

    Keeps Django's ``create_user`` signature; ``username`` defaults to the email.
    Like the original ``BaseUserManager`` subclass it stays out of migrations
    (Django's ``UserManager`` opts in), so the migration state is unchanged.
    """

    use_in_migrations = False

    def create_user(
        self,
        username: str | None = None,
        email: str | None = None,
        password: str | None = None,
        **extra_fields: object,
    ) -> User:
        """Create and return a regular user with the given email and password."""
        if not email:
            raise ValueError("Email is required")
        email = self.normalize_email(email)
        user = self.model(email=email, username=username or email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(
        self,
        username: str | None = None,
        email: str | None = None,
        password: str | None = None,
        **extra_fields: object,
    ) -> User:
        """Create and return a superuser."""
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        return self.create_user(username, email, password, **extra_fields)


class User(auth_models.AbstractUser):
    """
    Custom user model for opencuria.

    Uses email as the primary login field instead of username.
    """

    id: int
    email: models.EmailField[str, str] = models.EmailField(unique=True)
    # Inherited fields, typed here: django-stubs leaves their generics unsolved.
    password: models.CharField[str, str]
    username: models.CharField[str, str]
    first_name: models.CharField[str, str]
    last_name: models.CharField[str, str]
    is_staff: models.BooleanField[bool, bool]
    is_superuser: models.BooleanField[bool, bool]

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    objects = UserManager()

    class Meta:
        db_table = "accounts_user"
        verbose_name = "user"
        verbose_name_plural = "users"

    def __str__(self) -> str:
        return self.email


class LoginSession(models.Model):
    """One sign-in of one device: its tokens, web previews and desktop viewers.

    Every password or SSO login opens a session; access and refresh tokens and
    the browser surfaces' cookies name it, so ending it ends all of them at
    once while the user's other devices stay signed in.
    """

    id = uuid_primary_key()
    user: models.ForeignKey[User] = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="login_sessions"
    )
    user_id: int
    user_agent = blank_char(512)
    #: The user's session auth hash at sign-in: a new password ends the session.
    auth_hash: models.CharField[str, str] = models.CharField(max_length=128)
    created_at = creation_timestamp()
    last_used_at: models.DateTimeField[datetime, datetime] = models.DateTimeField()
    #: Refreshing the tokens moves it on; past it the refresh token is dead too.
    expires_at: models.DateTimeField[datetime, datetime] = models.DateTimeField()
    revoked_at = optional_timestamp()

    class Meta:
        db_table = "accounts_loginsession"
        verbose_name = "login session"
        verbose_name_plural = "login sessions"
        indexes = [
            models.Index(
                fields=["user", "expires_at"], name="accounts_session_user_expiry"
            )
        ]

    def __str__(self) -> str:
        return f"{self.user} ({self.id})"

    def is_live(self, at: datetime) -> bool:
        """Whether the session still signs its user in at *at*.

        It ends when revoked, when it expires, when the account is disabled
        and when the password changes by any path.
        """
        return (
            self.revoked_at is None
            and self.expires_at > at
            and self.user.is_active
            and hmac.compare_digest(self.auth_hash, self.user.get_session_auth_hash())
        )


class SsoIdentity(models.Model):
    """External OIDC identity bound to a local account by issuer and subject.

    SSO logins resolve accounts through this binding, never through the
    mutable ``email`` claim alone.
    """

    user: models.ForeignKey[User] = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="sso_identities"
    )
    user_id: int
    issuer: models.CharField[str, str] = models.CharField(max_length=255)
    subject: models.CharField[str, str] = models.CharField(max_length=255)
    created_at = creation_timestamp()

    class Meta:
        db_table = "accounts_ssoidentity"
        verbose_name = "SSO identity"
        verbose_name_plural = "SSO identities"
        constraints = [
            models.UniqueConstraint(
                fields=["issuer", "subject"], name="accounts_sso_identity_unique"
            )
        ]

    def __str__(self) -> str:
        return f"{self.issuer} {self.subject}"


class APIKey(models.Model):
    """
    Long-lived API key for external integrations (n8n, Zapier, custom scripts).

    The raw token is never stored — only its SHA-256 hash. The token is
    returned exactly once at creation time and cannot be retrieved again.
    """

    id = uuid_primary_key()
    user: models.ForeignKey[User] = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="api_keys"
    )
    user_id: int
    name: models.CharField[str, str] = models.CharField(max_length=255)
    key_hash: models.CharField[str, str] = models.CharField(max_length=64, unique=True)
    key_prefix: models.CharField[str, str] = models.CharField(max_length=12)
    is_active: models.BooleanField[bool, bool] = models.BooleanField(default=True)
    created_at = creation_timestamp()
    last_used_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    expires_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    permissions: models.JSONField[list[str], list[str]] = models.JSONField(
        default=list,
        blank=True,
        help_text=("List of permission strings. An empty list grants no access."),
    )

    class Meta:
        db_table = "accounts_apikey"
        verbose_name = "API key"
        verbose_name_plural = "API keys"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.name} ({self.key_prefix}...)"

    def has_permission(self, permission: APIKeyPermission | str) -> bool:
        """
        Check if this API key has the given permission.

        Permissions are an explicit allowlist.
        """
        perm_value = (
            permission.value if isinstance(permission, APIKeyPermission) else permission
        )
        return perm_value in (self.permissions or [])
