"""App-specific exceptions for the runners app."""

from __future__ import annotations

from common.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    ServiceError,
)


class AdminRoleRequiredError(ServiceError):
    """Raised when an organization-scoped mutation needs the admin role."""

    def __init__(self) -> None:
        super().__init__(message="Admin role required", code="forbidden")


class ImageRecipeNotFoundError(NotFoundError):
    """Raised when a recipe, its runner build or a runner is not visible.

    The message names only the resource so callers cannot probe other
    organizations' recipes by ID.
    """

    def __init__(self, resource: str) -> None:
        super().__init__(resource=resource)


class ImageRecipeValidationError(ServiceError):
    """Raised when an image recipe request carries invalid input."""

    def __init__(self, message: str, code: str = "validation_error") -> None:
        super().__init__(message=message, code=code)


class RunnerNotFoundError(NotFoundError):
    """Raised when a runner is not found."""

    def __init__(self, identifier: str) -> None:
        super().__init__(resource="Runner", identifier=identifier)


class RunnerOfflineError(ConflictError):
    """Raised when trying to dispatch a task to an offline runner."""

    def __init__(self, runner_id: str) -> None:
        super().__init__(message=f"Runner '{runner_id}' is offline")


class RunnerTimeoutError(ConflictError):
    """Raised when a runner RPC reply does not arrive before the budget."""

    def __init__(self, operation: str, timeout: float) -> None:
        super().__init__(
            message=f"Runner did not respond to {operation!r} within {timeout:.0f}s"
        )
        self.operation = operation
        self.timeout = timeout


class RunnerCallTimeoutError(RuntimeError):
    """Raised when a runner does not acknowledge a call in time."""

    def __init__(self, event: str) -> None:
        super().__init__(f"Runner call timed out for event '{event}'")


class WorkspaceNotFoundError(NotFoundError):
    """Raised when a workspace is not found."""

    def __init__(self, identifier: str) -> None:
        super().__init__(resource="Workspace", identifier=identifier)


class WorkspaceOwnerRequiredError(AuthenticationError):
    """Raised when a member changes what only the workspace owner may change.

    Members who manage a shared workspace never share it further nor touch
    the owner's credentials and plugins.
    """

    def __init__(self) -> None:
        super().__init__(
            "Only the workspace owner can change its sharing, credentials and plugins"
        )
        self.code = "owner_required"


class WorkspaceStateError(ConflictError):
    """Raised when a workspace operation conflicts with its current state."""


class HarnessActionError(RuntimeError):
    """Raised by the harness gateway when a runner-side action fails."""
