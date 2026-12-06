"""Immutable execution settings captured when a durable run is submitted."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from apps.harness.json_types import is_array, is_object
from common.exceptions import ConflictError

if TYPE_CHECKING:
    from apps.harness.models.sessions import HarnessSession


#: The engine settings a snapshot fences, all strings.
_TEXT_FIELDS = ("mode", "agent_name", "model", "reasoning_effort", "harness_id")


@dataclass(frozen=True)
class RunSettingsSnapshot:
    """Fence delayed commands and keep skill hydration from changing their engine."""

    mode: str
    agent_name: str
    model: str
    reasoning_effort: str
    harness_id: str
    skill_ids: tuple[str, ...]

    @classmethod
    def capture(cls, session: HarnessSession) -> RunSettingsSnapshot:
        """Copy configuration identities only, never credentials or engine secrets."""
        return cls(
            mode=getattr(session, "mode", None) or "",
            agent_name=getattr(session, "agent_name", None) or "",
            model=getattr(session, "model", None) or "",
            reasoning_effort=getattr(session, "reasoning_effort", None) or "",
            harness_id=getattr(session, "harness_id", None) or "native",
            skill_ids=tuple(getattr(session, "skill_ids", None) or []),
        )

    def to_payload(self) -> dict[str, Any]:
        """Serialize a stable version fence alongside encrypted command arguments."""
        payload = asdict(self)
        payload["skill_ids"] = list(self.skill_ids)
        return payload

    @classmethod
    def from_payload(cls, payload: object) -> RunSettingsSnapshot:
        """Validate the stored DTO before comparing it with current configuration."""
        invalid = ValueError("Invalid run settings snapshot")
        if not is_object(payload):
            raise invalid
        data = payload
        if set(data) != {*_TEXT_FIELDS, "skill_ids"}:
            raise invalid
        texts = {
            field: value
            for field in _TEXT_FIELDS
            if isinstance(value := data[field], str)
        }
        skill_ids = data["skill_ids"]
        if len(texts) != len(_TEXT_FIELDS) or not is_array(skill_ids):
            raise invalid
        skills = tuple(value for value in skill_ids if isinstance(value, str))
        if len(skills) != len(skill_ids):
            raise invalid
        return cls(**texts, skill_ids=skills)

    def require_current(self, session: HarnessSession) -> None:
        """Refuse a queued prompt whose options changed after it was submitted."""
        if self != self.capture(session):
            raise ConflictError(
                "Chat settings changed while this run was queued; send it again "
                "with the current settings",
                code="run_configuration_changed",
            )

    def retain_execution_settings(self, session: HarnessSession) -> None:
        """Keep skill-persistence rereads from replacing the captured run options.

        Skills retain their separately validated selection. Provider defaults are
        resolved later against this captured model/effort rather than a reread.
        """
        session.mode = self.mode
        session.agent_name = self.agent_name
        session.model = self.model
        session.reasoning_effort = self.reasoning_effort
        session.harness_id = self.harness_id
