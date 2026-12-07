"""Runner RPC failures of Git, editor and voice calls as REST answers."""

from __future__ import annotations

import pytest

from apps.runners.exceptions import (
    RunnerOfflineError,
    RunnerTimeoutError,
    WorkspaceNotFoundError,
    WorkspaceStateError,
)
from apps.runners.schemas.errors import RUNNER_CALL_ERRORS, git_error_to_response
from common.exceptions import (
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
)


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (NotFoundError("Repository", "r"), 404, "not_found"),
        (WorkspaceNotFoundError("w"), 404, "not_found"),
        (RunnerTimeoutError("git:log", 30), 504, "runner_timeout"),
        (RunnerOfflineError("r"), 409, "runner_offline"),
        (WorkspaceStateError("Workspace is stopped"), 409, "workspace_conflict"),
        (ConflictError("Index locked", code="index_locked"), 409, "index_locked"),
        (ValueError("Branch name is invalid"), 400, "validation_error"),
        (RuntimeError("git command timed out"), 504, "runner_timeout"),
        (RuntimeError("Request TIMEOUT after 5s"), 504, "runner_timeout"),
        (RuntimeError("fatal: not a git repository"), 502, "runner_call_failed"),
        (OSError("Connection reset"), 502, "runner_call_failed"),
        (ServiceUnavailableError("Model offline"), 502, "runner_call_failed"),
    ],
)
def test_each_failure_gets_its_status_and_code(error, status, code):
    answer = git_error_to_response(error)
    assert answer.status_code == status
    assert (answer.value.detail, answer.value.code) == (str(error), code)


def test_only_runtime_errors_with_a_timeout_message_are_timeouts():
    answer = git_error_to_response(OSError("connect timed out"))
    assert (answer.status_code, answer.value.code) == (502, "runner_call_failed")


def test_programming_errors_are_not_runner_call_errors():
    assert isinstance(RunnerOfflineError("r"), RUNNER_CALL_ERRORS)
    assert isinstance(OSError("x"), RUNNER_CALL_ERRORS)
    assert not isinstance(TypeError("x"), RUNNER_CALL_ERRORS)
    assert not isinstance(KeyError("x"), RUNNER_CALL_ERRORS)
