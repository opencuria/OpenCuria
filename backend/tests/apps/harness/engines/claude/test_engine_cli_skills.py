"""The real pinned Claude CLI gets a skill only with the message that selected it."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

from apps.harness.contracts.message_skills import MessageSkills
from apps.harness.tools import default_tool_registry
from apps.plugins.services.skill_documents import SkillPackage
from tests.apps.harness.contracts.steering_fixtures import recording_channel
from tests.apps.harness.engines.claude.claude_fixtures import (
    FixtureSessionStore,
    require_pinned_cli,
)
from tests.apps.harness.engines.claude.cli_fixtures import (
    run_local_cli_fixture,
    system_text,
    tool_schemas,
)


def _user_texts(request: dict[str, Any]) -> list[str]:
    """Return the text blocks of the conversation's user messages, in order."""
    texts: list[str] = []
    for message in request["messages"]:
        content = message["content"]
        if message["role"] != "user":
            continue
        if isinstance(content, str):
            texts.append(content)
            continue
        texts.extend(block["text"] for block in content if block["type"] == "text")
    return texts


async def test_real_cli_gets_skills_only_with_the_message_that_selected_them(
    tmp_path: Path,
) -> None:
    """A prompt and a steer carry their own skill; the next turn adds none."""
    await require_pinned_cli()
    review = MessageSkills(("s1",), (SkillPackage("REVIEW_SKILL: read every file."),))
    brief = MessageSkills(("s2",), (SkillPackage("BRIEF_SKILL: one sentence."),))
    store = FixtureSessionStore()
    session_id = str(uuid.uuid4())
    channel, delivered = recording_channel()

    async def steer_while_tool_waits() -> None:
        channel.submit("STEERED_TEXT", skills=brief)
        # Give the input feed time to hand the message to the CLI.
        await asyncio.sleep(1)

    first = await run_local_cli_fixture(
        tmp_path,
        tool_name="mcp__opencuria__question",
        tool_arguments={
            "questions": [
                {
                    "question": "Continue?",
                    "header": "Fixture",
                    "options": [{"label": "Yes", "description": "Continue"}],
                    "multiple": False,
                }
            ]
        },
        tools=default_tool_registry(),
        prompt="FIRST_PROMPT",
        message_skills=review,
        steering=channel,
        question_hook=steer_while_tool_waits,
        store=store,
        session_id=session_id,
    )
    following = await run_local_cli_fixture(
        tmp_path,
        tool_name="",
        tool_arguments={},
        tools=default_tool_registry(),
        prompt="SECOND_PROMPT",
        store=store,
        session_id=session_id,
        external_session_id=str(first.result.metadata["external_session_id"]),
    )

    assert delivered == [["STEERED_TEXT"]]
    opening = next(request for request in first.requests if tool_schemas(request))
    assert any(
        text.endswith(f"{review.context}FIRST_PROMPT") for text in _user_texts(opening)
    )
    resumed = [request for request in following.requests if tool_schemas(request)]
    texts = _user_texts(resumed[-1])
    assert sum("REVIEW_SKILL" in text for text in texts) == 1
    [steered] = [text for text in texts if "STEERED_TEXT" in text]
    assert f"{brief.context}STEERED_TEXT" in steered
    [second] = [text for text in texts if "SECOND_PROMPT" in text]
    assert "_SKILL" not in second
    for request in [*first.requests, *following.requests]:
        assert "_SKILL" not in system_text(request)
