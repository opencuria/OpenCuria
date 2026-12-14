"""Point the user at an element of a web preview (the AI companion).

The web app shows a process's preview next to the chat. This tool names an
element; the web app reacts to the tool call in the chat: it opens the
preview, and the preview's bridge script scrolls to the element and outlines
it with the note. The tool itself only checks that the preview exists.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field
from typing_extensions import override

from apps.harness.access.base import RunnerAccessorError

from .base import Tool, ToolContext, ToolError, ToolResult

#: Longest note shown next to the element.
MAX_NOTE = 200


class PreviewShowArgs(BaseModel):
    """Arguments for the preview_show tool."""

    model_config = ConfigDict(extra="forbid")
    process: str = Field(
        description="Name of the for_user process whose web preview to show."
    )
    selector: str = Field(
        default="",
        max_length=500,
        description=(
            "CSS selector of the element, e.g. '#save' or "
            "'[data-testid=add]' (from the recording timeline)."
        ),
    )
    text: str = Field(
        default="",
        max_length=200,
        description="Visible text of the element when no selector fits.",
    )
    note: str = Field(
        default="", max_length=MAX_NOTE, description="Short note shown next to it."
    )
    path: str = Field(
        default="",
        max_length=2000,
        description="Page of the preview to open first, e.g. '/settings'.",
    )


class PreviewShowTool(Tool[PreviewShowArgs]):
    """Highlight an element of a process's web preview for the user."""

    name = "preview_show"
    permission_key = "preview"
    description = (
        "Show the user an element of a web preview: OpenCuria opens the "
        "process's preview next to the chat, scrolls to the element and "
        "outlines it with your note. Name it by CSS selector or visible "
        "text, e.g. from the user's recording timeline. Needs a for_user "
        "process with a preview URL."
    )
    args_schema = PreviewShowArgs

    @override
    def title(self, args: PreviewShowArgs) -> str:
        """Return a short title for a preview_show invocation."""
        target = args.selector or args.text or args.path
        return f"Show {target[:80]} in {args.process}"

    @override
    async def execute(
        self, args: BaseModel | dict[str, object], ctx: ToolContext
    ) -> ToolResult:
        """Check the preview and describe what the web app shows."""
        try:
            validated = self.coerce_args(args)
        except ValueError as exc:
            raise ToolError(str(exc), tool=self.name) from exc
        path = validated.path.strip()
        if not (validated.selector.strip() or validated.text.strip() or path):
            raise ToolError("Name a selector, a text or a path.", tool=self.name)
        if path and (not path.startswith("/") or path.startswith("//")):
            raise ToolError("path must start with a single '/'.", tool=self.name)
        try:
            record = await ctx.accessor.process_get(
                validated.process.strip(), session_id=ctx.session_id or None
            )
        except (RunnerAccessorError, TimeoutError, ValueError) as exc:
            raise ToolError(str(exc), tool=self.name) from exc
        preview_url = str(record.get("preview_url") or "")
        if not preview_url:
            raise ToolError(
                f"Process '{validated.process}' has no web preview: start the "
                "web app with process_start(for_user=true); previews need "
                "PREVIEW_DOMAIN or PREVIEW_PORTS on the server.",
                tool=self.name,
            )
        return ToolResult(
            output=(
                f"Showing it in the preview of '{record.get('name')}' "
                f"({preview_url}) when the user has OpenCuria open next to "
                "this chat; the element is outlined if the page has it."
            ),
            metadata={
                "process_id": str(record.get("process_id", "")),
                "name": str(record.get("name", "")),
                "preview_url": preview_url,
                "selector": validated.selector.strip(),
                "text": validated.text.strip(),
                "note": validated.note.strip(),
                "path": path,
            },
        )
