"""Fixtures shared by the Claude engine event tests."""

from __future__ import annotations

from typing import Any

import pytest

from apps.harness.engines.claude.engine import ClaudeEngine
from apps.harness.engines.claude.events import StepState
from apps.harness.engines.shared.observers import EngineObservers
from apps.harness.tools.base import ToolRegistry
from tests.apps.harness.engines.claude.events_fixtures import FakeAccessor


@pytest.fixture
async def engine_events() -> tuple[ClaudeEngine, list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    engine = ClaudeEngine(
        tools=ToolRegistry(),
        accessor=FakeAccessor(),
        observers=EngineObservers(emit=emit),
    )
    engine.step_states = {"": StepState()}
    return engine, events
