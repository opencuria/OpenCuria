"""Tests for the expected tool failures reported back to the model."""

from __future__ import annotations

from apps.mcp_app import server
from apps.mcp_app.errors import ToolError


def test_a_tool_error_carries_its_message_verbatim() -> None:
    """The message is the exception text and the model-facing failure."""
    error = ToolError("Workspace is stopped; call workspace_start first.")

    assert error.message == "Workspace is stopped; call workspace_start first."
    assert str(error) == error.message
    assert server._failure(error) == error.message


def test_other_expected_failures_get_a_prefix() -> None:
    """Only tool errors are shown unchanged; input errors are labelled."""
    assert server._failure(ValueError("bad limit")) == "Invalid input: bad limit"
