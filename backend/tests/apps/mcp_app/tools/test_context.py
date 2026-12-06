"""The orientation tool."""

from __future__ import annotations

import pytest

from tests.apps.mcp_app.conftest import ok

pytestmark = pytest.mark.django_db(transaction=True)


async def test_context_reports_workspace_scope_and_counts(world):
    data = await ok(world.ctx(), "opencuria_context")

    assert data["organization"]["name"] == world.org.name
    assert data["organization"]["role"] == "member"
    assert data["current_workspace_id"] == str(world.workspace.id)
    assert data["counts"] == {
        "workspaces": 1,
        "workspaces_running": 1,
        "chats": 0,
        "chats_running": 0,
        "chats_waiting_for_input": 0,
        "scheduled_tasks": 0,
        "skills": 0,
    }
    assert {engine["engine"] for engine in data["engines"]} == {
        "native",
        "claude",
        "codex",
    }
