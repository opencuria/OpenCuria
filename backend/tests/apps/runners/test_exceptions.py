"""Runners errors: their HTTP families, codes and messages that never echo secrets."""

from __future__ import annotations

from apps.runners.exceptions import (
    AdminRoleRequiredError,
    ImageRecipeNotFoundError,
    ImageRecipeValidationError,
    RunnerNotFoundError,
    RunnerOfflineError,
    RunnerTimeoutError,
    WorkspaceNotFoundError,
    WorkspaceOwnerRequiredError,
    WorkspaceStateError,
)
from common.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    ServiceError,
)


def test_admin_role_is_a_forbidden_service_error():
    error = AdminRoleRequiredError()
    assert not isinstance(error, NotFoundError | ConflictError)
    assert (error.message, error.code) == ("Admin role required", "forbidden")


def test_a_missing_recipe_names_only_the_resource():
    error = ImageRecipeNotFoundError("Image recipe")
    assert isinstance(error, NotFoundError)
    assert (error.message, error.code, error.identifier) == (
        "Image recipe not found",
        "not_found",
        None,
    )


def test_recipe_validation_keeps_its_message_and_default_code():
    assert ImageRecipeValidationError("Bad packages").code == "validation_error"
    error = ImageRecipeValidationError("Name taken", code="name_conflict")
    assert (error.message, error.code) == ("Name taken", "name_conflict")
    assert not isinstance(error, NotFoundError | ConflictError)


def test_missing_runners_and_workspaces_name_the_requested_id():
    runner = RunnerNotFoundError("r-1")
    workspace = WorkspaceNotFoundError("w-1")
    assert (runner.message, runner.identifier) == ("Runner 'r-1' not found", "r-1")
    assert (workspace.message, workspace.resource) == (
        "Workspace 'w-1' not found",
        "Workspace",
    )


def test_offline_runners_and_state_conflicts_are_conflicts():
    offline = RunnerOfflineError("r-1")
    state = WorkspaceStateError("Workspace is stopped")
    assert isinstance(offline, ConflictError)
    assert isinstance(state, ConflictError)
    assert (offline.message, offline.code) == ("Runner 'r-1' is offline", "conflict")
    assert state.message == "Workspace is stopped"


def test_a_timeout_names_the_operation_and_rounded_budget():
    error = RunnerTimeoutError("git:status", 29.6)
    assert isinstance(error, ConflictError | ServiceError)
    assert error.message == "Runner did not respond to 'git:status' within 30s"
    assert (error.operation, error.timeout) == ("git:status", 29.6)


def test_owner_only_changes_are_refused_as_forbidden():
    """REST answers 403 with a code clients tell apart from other refusals."""
    error = WorkspaceOwnerRequiredError()
    assert isinstance(error, AuthenticationError)
    assert not isinstance(error, NotFoundError | ConflictError)
    assert error.code == "owner_required"
    assert error.message == (
        "Only the workspace owner can change its sharing, credentials and plugins"
    )
