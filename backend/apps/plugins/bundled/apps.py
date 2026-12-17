"""Stable identity of the Apps core capability.

The agent sends Expo apps it builds to the user's OpenCuria mobile app with
two tools of OpenCuria's own MCP server (``builtin`` transport).
"""

import uuid

PLUGIN_ID = uuid.UUID("7e580893-7c9d-4ab6-afb6-5e519412ff38")
PLUGIN_SLUG = "apps"
SERVER_SLUG = "mcp"
#: The tools of OpenCuria's MCP server that belong to Apps, not to Control.
TOOLS = ("app_publish", "app_list")
