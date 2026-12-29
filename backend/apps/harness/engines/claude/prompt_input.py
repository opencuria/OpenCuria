"""Build the user input stream (prompt, image history, steers) for the CLI."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import structlog

from apps.harness.contracts.message_skills import NO_MESSAGE_SKILLS
from apps.harness.contracts.steering import SteerEntry, SteeringChannel
from apps.harness.media.context import build_user_content
from apps.harness.providers.base import LLMMessage
from apps.harness.tools.skill import deliver_message_skills

from .engine_base import ClaudeEngineBase
from .events import SentMessage

log = structlog.get_logger(__name__)


def _user_message(content: str | list[dict[str, Any]], **extra: str) -> dict[str, Any]:
    """Return a message the user typed as the CLI reads it."""
    return {
        "type": "user",
        "message": {"role": "user", "content": content},
        "parent_tool_use_id": None,
        "session_id": "default",
        "origin": {"kind": "human"},
        **extra,
    }


class ClaudePromptInput(ClaudeEngineBase):
    """User prompt and steering input of :class:`ClaudeEngine`."""

    async def _input_stream(
        self, prompt: str, steering: SteeringChannel | None
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield the user prompt, then steers, until the task gate releases.

        The input stays open while a background task can still wake the
        agent: the SDK closes the CLI's stdin once this stream ends, and a
        follow-up turn without it runs without hooks or permission requests.
        A turn that goes on from another worker has its prompt already; only
        the steers the CLI there had not read yet are sent again.
        """
        await self._bound.wait()
        if self._resumed is None:
            yield _user_message(await self._prompt_with_history(prompt))
        else:
            self._image_history = [*(self._options.history if self._options else [])]
        # Messages typed while the turn runs, or while the agent waits for a
        # background task, reach the CLI as they arrive. The gate's release
        # ends the feed.
        for item in list(self._sent_messages):
            async for message in self._steer(item):
                yield message
        while steering is not None:
            entry = await steering.next()
            if entry is None:
                break
            item = SentMessage(entry)
            self._sent_messages.append(item)
            async for message in self._steer(item):
                yield message
        await self._task_gate.wait()

    async def _steer(self, item: SentMessage) -> AsyncIterator[dict[str, Any]]:
        """Yield a message for the running turn, unless the next worker gets it.

        ``priority: next`` makes the CLI fold it into the turn after the current
        tool; the default (``later``) would hold it back until the turn is over.
        """
        content = await self._steer_content(item.entry)
        if self.safe_point.leaving:
            return
        # The CLI has the message from here on, or a hook takes it back by its id.
        item.uuid = str(uuid.uuid4())
        yield _user_message(content, uuid=item.uuid, priority="next")

    async def _prompt_with_history(self, prompt: str) -> str | list[dict[str, Any]]:
        """Hydrate the prompt and what the session has to hear of the chat."""
        options = self._options
        history = options.history if options is not None else []
        told = self.session.told(history)
        skills = options.message_skills if options is not None else NO_MESSAGE_SKILLS
        context = await deliver_message_skills(self.accessor, skills)
        content = await build_user_content(
            LLMMessage(role="user", content=prompt, skill_context=context),
            accessor=self.accessor,
            history=told or history,
            include_history=bool(told),
            authorize_read=(
                options.authorize_file_read
                if options is not None and options.authorize_file_read is not None
                else self._authorize_media_read
            ),
        )
        self._image_history = [*history, LLMMessage(role="user", content=prompt)]
        return content

    async def _steer_content(self, entry: SteerEntry) -> str | list[dict[str, Any]]:
        """Hydrate a steered message like the prompt, without replaying history.

        A message that cannot be hydrated (e.g. an unreadable attachment) still
        reaches the agent as plain text: a failing input stream would otherwise
        end the CLI's stdin early.
        """
        options, text = self._options, entry.content
        try:
            context = await deliver_message_skills(self.accessor, entry.skills)
            content = await build_user_content(
                LLMMessage(role="user", content=text, skill_context=context),
                accessor=self.accessor,
                history=self._image_history,
                include_history=False,
                authorize_read=(
                    options.authorize_file_read
                    if options is not None and options.authorize_file_read is not None
                    else self._authorize_media_read
                ),
            )
        except Exception:
            log.warning(
                "claude_steer_hydration_failed", exc_info=True, secret_safe=True
            )
            content = f"{entry.skills.context}{text}"
        self._image_history.append(LLMMessage(role="user", content=text))
        return content

    async def _authorize_media_read(self, path: str) -> bool:
        """Apply the native Read policy to explicit user attachments as well."""
        if self._bridge is None or self._options is None:
            return False
        decision, tool, action, title = self._bridge.decide(
            "Read", {"file_path": path}, depth=self._options.depth
        )
        if decision == "deny":
            return False
        if decision == "allow":
            return True
        if self._options.on_permission is None:
            return False
        response = await self._options.on_permission(
            tool=tool,
            action=action,
            title=title,
            call_id=f"media-{uuid.uuid4()}",
            key="permission_read",
        )
        return response in {"once", "always", "allow", "approved", "yes"}
