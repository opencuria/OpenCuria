"""Tests for the identity and mode every in-process MCP tool call runs with."""

from __future__ import annotations

import uuid

import pytest

from apps.accounts.models import User
from apps.mcp_app.context import ToolContext
from apps.mcp_app.errors import ToolError


def _context(role: str = "member", mode: str = "build") -> ToolContext:
    return ToolContext(
        user=User(email="agent@example.com"),
        organization_id=uuid.uuid4(),
        organization_name="Acme",
        role=role,
        workspace_id=uuid.uuid4(),
        mode=mode,
    )


def test_admins_pass_the_admin_check() -> None:
    """Only the admin role administers the organization."""
    admin = _context("admin")

    assert admin.is_admin
    admin.require_admin("change plugins")


def test_members_get_an_actionable_refusal() -> None:
    """The message names the action, the role and the organization."""
    with pytest.raises(ToolError) as raised:
        _context("member").require_admin("change plugins")

    assert raised.value.message == (
        "Only organization admins can change plugins. The user is a 'member' of 'Acme'."
    )


@pytest.mark.parametrize(
    ("caller", "requested", "expected"),
    [
        ("build", None, "build"),
        ("plan", None, "plan"),
        ("build", "plan", "plan"),
        ("build", "build", "build"),
        ("plan", "plan", "plan"),
    ],
)
def test_work_runs_in_the_callers_mode_or_a_stricter_one(
    caller: str, requested: str | None, expected: str
) -> None:
    """Without a request the caller's mode is used."""
    assert _context(mode=caller).mode_for(requested) == expected


def test_a_plan_agent_cannot_start_build_work() -> None:
    """A looser mode is refused with the mode to use instead."""
    with pytest.raises(ToolError, match="runs in plan mode") as raised:
        _context(mode="plan").mode_for("build")

    assert "Use mode 'plan'" in raised.value.message
