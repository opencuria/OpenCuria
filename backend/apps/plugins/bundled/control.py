"""Stable identity of the OpenCuria Control catalog integration.

It serves OpenCuria's own MCP server (workspaces, chats, plugins, scheduled
tasks) to the workspace agent. It keeps the id and slug of the former
OpenCuria plugin, so its releases, activations and tool names carry over.
"""

import uuid

PLUGIN_ID = uuid.UUID("128eb61c-0bc6-4c64-8a1b-2c9dc4e440b6")
PLUGIN_SLUG = "opencuria"
SERVER_SLUG = "mcp"
