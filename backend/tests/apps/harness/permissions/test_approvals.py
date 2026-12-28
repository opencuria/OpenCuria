"""What the user reads in an approval and what a remembered answer covers."""

from __future__ import annotations

from apps.harness.permissions.approvals import Approval
from apps.harness.permissions.scopes import permission_scope

TITLE_CHARS = 240


def test_the_action_names_the_tool_and_the_reason() -> None:
    approval = Approval("Deletes the workspace demo", subject="hidden")
    assert approval.action("workspace_delete demo") == (
        "workspace_delete demo: Deletes the workspace demo"
    )
    assert approval.action("") == "Deletes the workspace demo"


def test_a_subject_binds_the_scope_without_showing_up_in_it() -> None:
    display = "chat_start: Starts a chat"
    plain = Approval("Starts a chat")
    first = Approval("Starts a chat", subject="prompt one")

    assert plain.scope("chat_start", display) == permission_scope(display, display)
    assert first.scope("chat_start", display) == permission_scope(
        f"{display}\nprompt one", display
    )
    assert "prompt one" not in first.scope("chat_start", display)
    others = [
        Approval("Starts a chat", subject="prompt two"),
        Approval("Stops a chat", subject="prompt one"),
        plain,
    ]
    scopes = {other.scope("chat_start", display) for other in others}
    assert first.scope("chat_start", display) not in scopes


def test_the_title_names_the_reason_and_stays_short() -> None:
    assert Approval("Deletes it").title("Delete") == "Delete: Deletes it"
    long = Approval("x" * TITLE_CHARS).title("Delete")
    assert long == "Delete: " + "x" * (TITLE_CHARS - len("Delete: "))
