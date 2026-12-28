"""Backend-owned desktop lifecycle tool exposed by the Computer Use plugin."""

from __future__ import annotations

import asyncio
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from typing_extensions import override

from apps.harness.access.guest import guest_of
from apps.harness.computer_use.desktop import AgentDesktop, InputTurn

from .base import Tool, ToolContext, ToolError, ToolResult

_DESKTOP_CLAIM = (
    "Manage this agent's workspace desktop: start, stop, or status. "
    "Start waits for readiness and acquires your own claim even if another "
    "agent or viewer already keeps the display running. Computer Use and "
    "managed headed Playwright share this claim. "
)
_X11_SHELL_GUI = (
    "Before launching a GUI program with Bash, call start; DISPLAY and "
    "XAUTHORITY are already configured for agent shell commands. "
)
_SESSION_ISOLATED_GUI = (
    "GUI programs started from the shell run outside the desktop session and "
    "are not visible on it. "
)
_DESKTOP_LIFECYCLE = (
    "Stop releases only your claim; the desktop stays on while others hold "
    "it. Actually stopping the display closes its GUI applications. Status "
    "reports active, own_claim, own_claim_state, held_by_others, "
    "other_claim_count, and needs_start. If needs_start is true, call start "
    "before relying on the display. The claim ends automatically when this "
    "agent run finishes. "
)
_USER_CONTROL = (
    "request_user_control asks the user to take over the desktop and waits "
    "until they give control back: use it for captchas, passkeys, SMS or "
    "e-mail codes, or a login without a stored website login, and say in "
    "reason what they should do. While a user has control, your desktop and "
    "browser actions wait."
)
_OPERATED_NOTE = (
    "[The user operated the desktop since your last action: observe its "
    "current state before acting.]"
)
_PREEMPTED = (
    "The user took control of the desktop during this action, so its "
    "observation was withheld. Call again once they give control back."
)
_RETURNED = (
    "The user gave control back. Observe the desktop's current state before acting."
)


def observed_through(result: ToolResult, turn: InputTurn | None) -> ToolResult:
    """Shape a desktop result by what users did around the operation.

    A user who took control during it may have typed a password, so its
    observation is withheld; after a user operated the desktop the agent is
    told to observe again.
    """
    if turn is None:
        return result
    if turn.preempted:
        return ToolResult(output=_PREEMPTED, metadata=result.metadata)
    if not turn.user_operated:
        return result
    result.output = f"{_OPERATED_NOTE}\n{result.output}"
    if result.content is not None:
        result.content = [{"type": "text", "text": _OPERATED_NOTE}, *result.content]
    return result


class DesktopArgs(BaseModel):
    """Explicit actions are idempotent; a toggle would be unsafe to retry."""

    model_config = ConfigDict(extra="forbid")
    action: Literal["start", "stop", "status", "request_user_control"] = Field(
        description=(
            "Start or release this agent's desktop claim, inspect status, or "
            "ask the user to take over the desktop."
        )
    )
    reason: str = Field(
        default="",
        max_length=500,
        description="For request_user_control: what the user should do.",
    )


class DesktopTool(Tool[DesktopArgs]):
    """Use the same run claim as managed Computer Use and headed Playwright."""

    name = "mcp_computer-use_cua_repl_desktop"
    permission_key = name
    original_name = "desktop"
    native_mcp_server = "opencuria_computer_use_cua_repl"
    omit_tools_from = ("code_mode", "deferred")
    execution_tool = True
    annotations = None
    args_schema = DesktopArgs

    def __init__(self, desktop: AgentDesktop) -> None:
        self.desktop = desktop
        shell_gui = (
            _X11_SHELL_GUI
            if guest_of(getattr(desktop, "accessor", None)).x11_desktop
            else _SESSION_ISOLATED_GUI
        )
        self.description = (
            _DESKTOP_CLAIM + shell_gui + _DESKTOP_LIFECYCLE + _USER_CONTROL
        )

    def title(self, args: DesktopArgs) -> str:
        """Describe the concrete action for approvals and the timeline."""
        if getattr(args, "action", "") == "request_user_control":
            return "Desktop: waiting for you to take over"
        return f"Desktop: {getattr(args, 'action', 'status')}"

    @override
    async def execute(
        self, args: BaseModel | dict[str, object], ctx: ToolContext
    ) -> ToolResult:
        """Operate on the bound run identity, never caller-supplied lease IDs."""
        validated = self.coerce_args(args)
        if validated.action == "request_user_control":
            return await self._await_user(validated, ctx)
        try:
            result = await self.desktop.action(validated.action)
        except Exception as exc:
            raise ToolError(str(exc), tool=self.name) from exc
        return ToolResult(output=json.dumps(result), metadata=result)

    async def _await_user(self, args: DesktopArgs, ctx: ToolContext) -> ToolResult:
        """Wait until the user took the desktop over and gave it back.

        The chat shows the request with the reason; the run's question
        timeout (if any) bounds the wait.
        """
        patience = asyncio.timeout(ctx.question_timeout or None)
        try:
            async with patience:
                await self.desktop.await_user_turn()
        except Exception as exc:
            # A runner that is away times out too, and says so itself.
            late = "The user did not take over the desktop in time"
            text = late if patience.expired() else str(exc)
            raise ToolError(text, tool=self.name) from exc
        return ToolResult(
            output=_RETURNED,
            metadata={"user_control": "returned", "reason": args.reason},
        )
