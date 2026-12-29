"""
Base exception classes for opencuria backend.

All app-level exceptions should inherit from ServiceError to enable
consistent error handling in API views and consumers.
"""

from __future__ import annotations


class ServiceError(Exception):
    """Base exception for all service-layer errors."""

    def __init__(self, message: str, code: str = "service_error") -> None:
        self.message = message
        self.code = code
        super().__init__(message)


class NotFoundError(ServiceError):
    """Raised when a requested resource does not exist.

    Omit ``identifier`` when the message must not echo the requested ID.
    """

    def __init__(self, resource: str, identifier: str | None = None) -> None:
        super().__init__(
            message=(
                f"{resource} not found"
                if identifier is None
                else f"{resource} '{identifier}' not found"
            ),
            code="not_found",
        )
        self.resource = resource
        self.identifier = identifier


class ConflictError(ServiceError):
    """Raised when an operation conflicts with the current resource state."""

    def __init__(self, message: str, code: str = "conflict") -> None:
        super().__init__(message=message, code=code)


class InvalidRequestError(ServiceError):
    """Raised when a request lacks or malforms required context.

    The REST API answers it with HTTP 400 on every endpoint.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message=message, code="invalid_request")


class LinkInvalidError(ServiceError):
    """Raised when a link someone was sent is unknown, used up or expired.

    Password reset and invitation links never tell which of these it was.
    """

    def __init__(self, message: str = "This link is invalid or has expired.") -> None:
        super().__init__(message=message, code="link_invalid")


class AuthenticationError(ServiceError):
    """Raised when authentication fails."""

    def __init__(self, message: str = "Authentication failed") -> None:
        super().__init__(message=message, code="authentication_error")


class TooManyAttemptsError(ServiceError):
    """Raised when a caller exhausted its attempts; APIs answer HTTP 429."""

    def __init__(self, message: str = "Too many attempts. Try again later.") -> None:
        super().__init__(message=message, code="too_many_attempts")


class ServiceUnavailableError(ServiceError):
    """Raised when a required backend process is temporarily unreachable.

    The REST API answers it with HTTP 503 so clients can retry later.
    """

    def __init__(self, message: str, code: str = "service_unavailable") -> None:
        super().__init__(message=message, code=code)
