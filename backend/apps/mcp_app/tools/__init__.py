"""Tool registry composed from the domain modules, in ``tools/list`` order.

Each domain module registers its tools with ``registrar(TOOLS)``; handlers
are thin adapters over the same services as the REST API.
"""

from __future__ import annotations

from apps.mcp_app.registry import ToolSpec

from . import apps, chats, context, plugins, scheduled_tasks, workspaces

DOMAINS = (context, workspaces, chats, plugins, scheduled_tasks, apps)

TOOLS: list[ToolSpec] = [tool for domain in DOMAINS for tool in domain.TOOLS]
