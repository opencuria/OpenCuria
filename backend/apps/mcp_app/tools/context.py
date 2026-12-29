"""Orientation tools: who am I, what is connected, which models exist."""

from __future__ import annotations

from typing import Any

from asgiref.sync import sync_to_async

from apps.harness.engines.service import EngineCatalogService
from apps.harness.providers.base import ProviderError
from apps.harness.sessions.conversations import ConversationService
from apps.mcp_app import resolve
from apps.mcp_app.context import ToolContext
from apps.mcp_app.errors import ToolError
from apps.mcp_app.registry import (
    PublicVariant,
    Tenancy,
    ToolContract,
    ToolSpec,
    registrar,
)
from apps.mcp_app.results import compact, paginate
from apps.mcp_app.schema import OFFSET, enum, limit, obj, string
from apps.scheduled_tasks.services.tasks import ScheduledTaskService
from common.exceptions import AuthenticationError, NotFoundError
from common.workspace_lifecycle import WorkspaceStatus
from common.workspace_sharing import WorkspaceAccess

TOOLS: list[ToolSpec] = []
tool = registrar(TOOLS)

ENGINES = ["native", "claude", "codex"]


def _engines(ctx: ToolContext) -> list[dict[str, Any]]:
    """Return the selectable chat engines and their connection state."""
    rows = EngineCatalogService().list_engines(ctx.organization_id, ctx.user.id)
    return [
        compact(
            {
                "engine": row["id"],
                "name": row["name"],
                "connected": bool(row["connected"]),
                "default_model": row.get("default_model")
                or ("organization default" if row["id"] == "native" else None),
            }
        )
        for row in rows
    ]


def _context(ctx: ToolContext) -> dict[str, Any]:
    user = ctx.user
    data: dict[str, Any] = {
        "user": compact({"email": user.email, "name": user.get_full_name()}),
        "organization": {
            "organization_id": ctx.organization_id,
            "name": ctx.organization_name,
            "role": ctx.role,
        },
    }
    if ctx.workspace_id is not None:
        data["current_workspace_id"] = ctx.workspace_id
    counts: dict[str, Any] = {}
    workspaces = resolve.list_workspaces(ctx)
    counts["workspaces"] = len(workspaces)
    counts["workspaces_running"] = sum(
        1 for w in workspaces if w.status == WorkspaceStatus.RUNNING.value
    )
    chats = ConversationService().list_conversations(
        workspace_ids=[
            w.id for w in workspaces if w.access.allows(WorkspaceAccess.USE)
        ],
    )
    counts["chats"] = len(chats)
    counts["chats_running"] = sum(1 for c in chats if c["status"] == "busy")
    counts["chats_waiting_for_input"] = sum(1 for c in chats if c["needs_attention"])
    counts["scheduled_tasks"] = len(
        ScheduledTaskService().list(
            organization_id=ctx.organization_id, owner_id=user.id
        )
    )
    data["engines"] = _engines(ctx)
    counts["skills"] = len(resolve.list_skills(ctx))
    data["counts"] = counts
    return data


@tool(
    ToolContract(
        "opencuria_context",
        title="Show OpenCuria context",
        read_only=True,
        input_schema=obj({}),
        description="""
            Start here. Returns the signed-in user, the active organization and the
            user's role in it, counts of workspaces, chats (running / waiting for
            input), scheduled tasks and skills, the chat engines with their
            connection status, and current_workspace_id, the workspace the agent
            runs in.
        """,
        tenancy=Tenancy(grouped=True, shared=("user",)),
        public=PublicVariant(
            description="""
                Start here. Returns the signed-in user and each organization they
                belong to: their role, counts of workspaces, chats (running /
                waiting for input), scheduled tasks and skills, and the chat
                engines with their connection status.
            """
        ),
    )
)
async def opencuria_context(ctx: ToolContext, _args: dict[str, Any]) -> dict[str, Any]:
    """Show OpenCuria context (the ``opencuria_context`` tool)."""
    return await sync_to_async(_context)(ctx)


def _models(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    engine = args.get("engine", "native")
    try:
        models = EngineCatalogService().list_models(
            engine, ctx.organization_id, ctx.user.id
        )
    except ProviderError as exc:
        raise ToolError(
            "The model catalog is temporarily unavailable; check the provider "
            "account in OpenCuria settings or retry later."
        ) from exc
    except (AuthenticationError, NotFoundError) as exc:
        raise ToolError(
            f"The '{engine}' engine is not connected for this user. Connect a "
            "provider account in OpenCuria settings first (see opencuria_context)."
        ) from exc
    query = (args.get("query") or "").strip().casefold()
    rows = [
        compact(
            {
                "model": m.id,
                "name": m.name,
                "provider": m.provider,
                "reasoning_efforts": list(m.reasoning_efforts),
                "default_effort": m.default_effort,
                "context_length": m.context_length or None,
            }
        )
        for m in models
        if not query
        or query in m.id.casefold()
        or query in (m.name or "").casefold()
        or query in (m.provider or "").casefold()
    ]
    page, meta = paginate(
        rows, limit=args.get("limit", 30), offset=args.get("offset", 0)
    )
    return {"engine": engine, "models": page, **meta}


@tool(
    ToolContract(
        "model_list",
        title="List models",
        read_only=True,
        input_schema=obj(
            {
                "engine": enum(
                    ENGINES,
                    "Chat engine: 'native' (OpenCuria agent, uses the organization's "
                    "provider accounts), 'claude' (Claude Agent) or 'codex'.",
                    default="native",
                ),
                "query": string(
                    "Optional case-insensitive filter on model ID, name or provider, "
                    "e.g. 'sonnet' or 'openai'."
                ),
                "limit": limit(30, 200),
                "offset": OFFSET,
            }
        ),
        description="""
            List the models a chat engine can use, with their reasoning effort
            levels. Use the returned 'model' value as the model argument of
            chat_start, chat_send or scheduled_task_create. Set reasoning_effort
            on those tools to one of the returned reasoning_efforts. Omitting the
            model on creation uses the engine's default.
            Native catalogs can be long: filter with query.
        """,
        tenancy=Tenancy(grouped=True),
    )
)
async def model_list(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """List models (the ``model_list`` tool)."""
    return await sync_to_async(_models)(ctx, args)
