"""An office with workers whose runs may move, and permissions that ask."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

import pytest

from apps.harness.agents.definitions import AGENT_DEFINITIONS
from apps.plugins.models import OrgPluginOptOut, Plugin
from tests.apps.harness.support.workers import Office

RULES: dict[str, Any] = {
    "*": "allow",
    "question": "allow",
    "bash": {"*": "allow", "*#ask*": "ask"},
}


@pytest.fixture
async def office(
    harness_workspace: Any, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[Office]:
    """An installation without workers yet; every work marked ``#ask`` asks."""
    for agent in ("build", "general"):
        for tool, rule in RULES.items():
            monkeypatch.setitem(AGENT_DEFINITIONS[agent].permissions, tool, rule)
    # The built-in plugins open MCP servers for every run and need a desktop.
    async for plugin in Plugin.objects.all():
        await OrgPluginOptOut.objects.acreate(
            organization_id=harness_workspace.organization_id, plugin=plugin
        )
    office = Office(harness_workspace)
    try:
        yield office
    finally:
        await office.close()
