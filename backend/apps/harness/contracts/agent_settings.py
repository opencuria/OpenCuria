"""Value objects the agent settings service, its repository and the API share."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AgentModelChoice:
    """The model and effort an organization stores for one agent."""

    model: str = ""
    effort: str = ""
    inherit_model: bool = False
    effort_strategy: str = "fixed"


@dataclass(frozen=True)
class RecentModelUse:
    """One composer model selection to remember for a user."""

    model: str
    effort: str = ""
    harness_id: str = "native"
    mode: str = "build"
