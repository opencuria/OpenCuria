"""Session titles and summaries, independent of agent run orchestration.

The caller schedules background tasks and owns provider-turn holds. This service
uses their frozen account authority to generate, validate and persist metadata;
callbacks publish changes without depending on the session lifecycle service.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any, TypedDict, Unpack

import structlog
from asgiref.sync import sync_to_async

from apps.harness.agent_settings.service import ProviderConfigService
from apps.harness.contracts.engine import RunOptions
from apps.harness.media.references import label_file_references
from apps.harness.models.sessions import HarnessPart
from apps.harness.native.runner import HarnessRunner
from apps.harness.native.small_model import build_small_model_runner
from apps.harness.provider_turns.service import ProviderTurnService
from apps.harness.providers.base import ProviderAdapter
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from common.database_outages import outlast_outage_sync
from common.exceptions import NotFoundError
from common.generated import realtime_frontend as frontend_events

log = structlog.get_logger(__name__)

FRONTEND_EVENT_SUMMARY = frontend_events.HARNESS_SESSION_SUMMARY
TITLE_GENERATION_TIMEOUT_SECONDS = 60


class TurnAuthority(TypedDict, total=False):
    """The provider-turn hold and account scope a metadata job runs under."""

    #: Provider turn whose hold the job uses; absent: None (none).
    provider_turn_id: uuid.UUID | str | None
    #: Provider accounts per provider; absent: None (current selection).
    account_ids: dict[str, str] | None
    #: User the job acts for; absent: None.
    initiated_by_id: int | None


class MetadataSeams(TypedDict, total=False):
    """Collaborators a metadata service may be given (defaults otherwise)."""

    #: Session repository; absent: HarnessSessionRepository.
    sessions: type[HarnessSessionRepository]
    #: Message repository; absent: HarnessMessageRepository.
    messages: type[HarnessMessageRepository]
    #: Provider turn service; absent: ProviderTurnService().
    turns: ProviderTurnService
    #: Builds a provider per organization; absent: None (the resolver).
    provider_factory: Callable[[uuid.UUID], ProviderAdapter] | None


class SessionMetadataService:
    """Generate session metadata without owning or scheduling agent runs."""

    def __init__(
        self,
        *,
        emit: Callable[
            [frontend_events.ServerEvent[Any], dict[str, Any], str], Awaitable[None]
        ],
        conversations_changed: Callable[[uuid.UUID], Awaitable[None]],
        renamed: Callable[[uuid.UUID], None],
        **seams: Unpack[MetadataSeams],
    ) -> None:
        """Inject persistence, provider authority and change notifications."""
        self.sessions = seams.get("sessions") or HarnessSessionRepository
        self.messages = seams.get("messages") or HarnessMessageRepository
        self.turns = seams.get("turns") or ProviderTurnService()
        self._provider_factory = seams.get("provider_factory")
        self._emit = emit
        self._conversations_changed = conversations_changed
        self._renamed = renamed

    async def is_enabled(self, organization_id: uuid.UUID) -> bool:
        """Return whether the organization configured a metadata model."""
        try:
            config = await sync_to_async(ProviderConfigService().get_config)(
                organization_id
            )
        except NotFoundError:
            return False
        return bool((config.small_model or "").strip())

    def summary_material(self, session_id: uuid.UUID, assistant_id: uuid.UUID) -> str:
        """Collect user requests and closing replies through the settled turn."""
        sections: list[str] = []
        has_request = False
        for row in self.messages.list_for_summary(session_id, assistant_id):
            if row.role == "user":
                if row.summary_content.strip():
                    sections.append(f"User:\n{row.summary_content.strip()}")
                    has_request = True
                continue
            parts = row.summary_parts
            for part in parts:
                if part.type == "steer" and part.summary_text.strip():
                    sections.append(f"User:\n{part.summary_text.strip()}")
                    has_request = True
            answer = _assistant_summary_content(parts)
            if answer:
                sections.append(f"Agent's final reply:\n{answer}")
        return "\n\n".join(sections) if has_request else ""

    async def _turn_cancelled(self, authority: TurnAuthority) -> bool:
        """Return whether the frozen provider turn was revoked meanwhile."""
        turn_id = authority.get("provider_turn_id")
        if not turn_id:
            return False
        return bool(await outlast_outage_sync(self.turns.cancellation_reason, turn_id))

    async def _small_runner(
        self, organization_id: uuid.UUID, authority: TurnAuthority
    ) -> tuple[HarnessRunner, str] | None:
        """Build the organization's small-model runner under *authority*."""
        turn_id = authority.get("provider_turn_id")
        return await build_small_model_runner(
            organization_id,
            user_id=authority.get("initiated_by_id"),
            account_ids=authority.get("account_ids"),
            provider_factory=self._provider_factory,
            on_account_used=(
                partial(self.turns.register_use, turn_id) if turn_id else None
            ),
        )

    async def generate_summary(
        self,
        *,
        session_id: uuid.UUID,
        assistant_id: uuid.UUID,
        workspace_id: uuid.UUID,
        organization_id: uuid.UUID,
        **authority: Unpack[TurnAuthority],
    ) -> None:
        """Store a brief recap of the user's goal after a run settles.

        Runs for every engine (the small model comes from the org's provider
        config, not from the session's engine) and never raises.
        """
        try:
            summary = await self._summarize(
                session_id, assistant_id, organization_id, authority
            )
            if not summary:
                return
            stored = await outlast_outage_sync(
                self.sessions.set_summary_for_turn, session_id, assistant_id, summary
            )
            if stored:
                await self._emit(
                    FRONTEND_EVENT_SUMMARY,
                    {
                        "workspace_id": str(workspace_id),
                        "session_id": str(session_id),
                        "summary": summary,
                    },
                    str(workspace_id),
                )
        except Exception:  # summary must never break runs
            # Provider errors may quote the prompt and conversation material.
            log.warning(
                "harness_summary_generation_failed",
                session_id=str(session_id),
                exc_info=True,
                secret_safe=True,
            )

    async def _summarize(
        self,
        session_id: uuid.UUID,
        assistant_id: uuid.UUID,
        organization_id: uuid.UUID,
        authority: TurnAuthority,
    ) -> str:
        """Return the normalized recap, or "" when there is nothing to store."""
        if await self._turn_cancelled(authority):
            return ""
        small = await self._small_runner(organization_id, authority)
        if small is None:
            return ""
        runner, small_model = small
        material = await outlast_outage_sync(
            self.summary_material, session_id, assistant_id
        )
        if not material:
            return ""
        result = await runner.run(
            material, "summary", small_model, "build", RunOptions(auto_approve=True)
        )
        if await self._turn_cancelled(authority):
            return ""
        return _normalize_generated_summary(result.output or "")

    async def generate_title(
        self,
        *,
        session_id: uuid.UUID,
        prompt: str,
        organization_id: uuid.UUID,
        **authority: Unpack[TurnAuthority],
    ) -> None:
        """Title any engine using the org's small model and frozen authority."""
        try:
            session = await outlast_outage_sync(self.sessions.get_by_id, session_id)
            auto_title = title_from_prompt(prompt)
            if session is None or session.title != auto_title:
                return
            title = await self._title(prompt, organization_id, authority)
            if not title:
                return
            stored = await outlast_outage_sync(
                self.sessions.set_generated_title, session_id, auto_title, title
            )
            if stored and session.parent_id is None:
                await self._conversations_changed(session.workspace_id)
                await sync_to_async(self._renamed)(session.id)
        except Exception:  # title must never break runs
            # Provider errors may quote the prompt and conversation material.
            log.warning(
                "harness_title_generation_failed",
                session_id=str(session_id),
                exc_info=True,
                secret_safe=True,
            )

    async def _title(
        self, prompt: str, organization_id: uuid.UUID, authority: TurnAuthority
    ) -> str:
        """Return the normalized generated title, or "" when none applies."""
        if await self._turn_cancelled(authority):
            return ""
        small = await self._small_runner(organization_id, authority)
        if small is None:
            return ""
        runner, small_model = small
        result = await asyncio.wait_for(
            runner.run(
                prompt, "title", small_model, "build", RunOptions(auto_approve=True)
            ),
            timeout=TITLE_GENERATION_TIMEOUT_SECONDS,
        )
        if await self._turn_cancelled(authority):
            return ""
        return _normalize_generated_title(result.output or "")


def _normalize_generated_title(text: str) -> str:
    """Clamp a generated title to at most eight words and 255 chars."""
    lines = [line for line in (text or "").splitlines() if line.strip()]
    title = " ".join(lines[0].split()) if lines else ""
    title = title.strip("#*`\"'“”„ ").replace("**", "").replace("`", "")
    words = title.split()
    if len(words) > 8:
        title = " ".join(words[:8])
    return title[:255]


def title_from_prompt(prompt: str) -> str:
    """Derive a short session title from the first prompt line.

    File mentions show as their file names, as in the composer.
    """
    first_line = (prompt or "").strip().splitlines()[0] if prompt.strip() else ""
    title = " ".join(label_file_references(first_line).split())[:80]
    return title or "Harness session"


def _normalize_generated_summary(text: str) -> str:
    """Reduce model output to one plain line of at most 100 chars."""
    lines = [line for line in (text or "").splitlines() if line.strip()]
    summary = " ".join(lines[0].split()) if lines else ""
    summary = summary.replace("*", "").replace("`", "").strip("\"'“”„ ")
    if len(summary) > 100:
        summary = summary[:100].rsplit(" ", 1)[0].rstrip(",;:- ") + "…"
    return summary


def _assistant_summary_content(parts: list[HarnessPart]) -> str:
    """Select closing prose outside Worked, like chat-core's message-copy rule.

    Summary rows project only text/steer output into ``summary_text``. Walk
    backwards through visible text; work, plans, compaction, and steers end the
    final answer.
    """
    has_subtask = any(part.type == "subtask" for part in parts)
    patched_calls = {
        part.call_id for part in parts if part.type == "patch" and part.call_id
    }
    answer: list[str] = []
    for part in reversed(parts):
        if part.type in {"step-start", "step-finish"}:
            continue
        text = part.summary_text
        if part.type == "text":
            if text:
                answer.append(text)
            continue
        if part.type == "steer" and not text:
            continue
        if part.type == "tool":
            tool = str((part.display or {}).get("tool") or "").strip().lower()
            if tool == "question" and part.state in {
                "pending",
                "running",
            }:
                continue
            if has_subtask and (tool == "task" or part.title.startswith("Subagent:")):
                continue
            if (
                tool in {"edit", "write"}
                and part.state != "error"
                and part.call_id in patched_calls
            ):
                continue
        break
    return "".join(reversed(answer)).strip()
