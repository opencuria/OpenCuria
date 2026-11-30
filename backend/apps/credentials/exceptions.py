"""Errors of the credentials app shared by its OAuth workflows and transport."""


class OAuthError(ValueError):
    """Sanitized OAuth protocol/configuration error."""


class McpOAuthUnauthorizedError(RuntimeError):
    """The bound OAuth credential is unavailable or rejected."""
