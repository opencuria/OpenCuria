"""Response schemas of the harness engine router (``apps.harness.api.engines``)."""

from __future__ import annotations

from typing import Literal

from ninja import Schema

from apps.harness.models.sessions import HarnessSessionMode

#: The execution engines a session can run on.
HarnessId = Literal["native", "claude", "codex"]


class HarnessEngineOut(Schema):
    """Public engine availability and connection state."""

    id: HarnessId
    name: str
    modes: list[HarnessSessionMode]
    connected: bool
    default_model: str | None
    default_effort: str | None


class EngineModelOut(Schema):
    """Harness model using the shared picker model shape."""

    id: str
    name: str
    provider: str = ""
    reasoning_efforts: list[str] = []
    default_effort: str = ""
    supports_tools: bool = False
    context_length: int = 0
    max_output_tokens: int = 0
