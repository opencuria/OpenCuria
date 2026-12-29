"""Chat references are IDs; labels may name where a candidate lives."""

from __future__ import annotations

import uuid

import pytest

from apps.mcp_app import resolve
from apps.mcp_app.errors import ToolError


def test_chat_references_must_be_ids() -> None:
    chat = uuid.uuid4()

    assert resolve.chat_id(f" {chat} ") == chat
    with pytest.raises(ToolError, match="'yesterday' is not a chat ID"):
        resolve.chat_id("yesterday")
    assert resolve.chat_not_found(chat).message == (
        f"Chat {chat} not found. Find chats with chat_list."
    )


def test_labels_name_where_a_candidate_lives() -> None:
    match = resolve.Match[tuple[str, str]](
        kind="thing",
        list_tool="thing_list",
        id_of=lambda pair: pair[1],
        names_of=lambda pair: [pair[1]],
        where=lambda pair: pair[0],
    )

    assert match.label(("Acme", "x")) == "'x' (x) in 'Acme'"
    with pytest.raises(ToolError, match="Did you mean: 'xy' \\(xy\\) in 'Acme'"):
        resolve.pick([("Acme", "xy")], "x", match)
