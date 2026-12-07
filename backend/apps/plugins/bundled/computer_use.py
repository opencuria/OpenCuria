"""Stable identity of the workspace Computer Use integration."""

import uuid

from pydantic import JsonValue

PLUGIN_ID = uuid.UUID("7ca41130-a36a-491d-83fa-cd912bcaaf52")
PLUGIN_SLUG = "computer-use"
SERVER_SLUG = "cua_repl"
ARTIFACT_ID = "computer-use"
VERSION = "0.3.11"
TOOL_POLICY: dict[str, JsonValue] = {
    "exposed_tools": ["js", "js_reset", "desktop"],
    "internal_tools": ["turn_ended"],
    "desktop_tools": ["js"],
    "execution_tools": ["js", "js_reset", "desktop"],
    "omit_tools_from": ["code_mode", "deferred"],
    "on_run_end": "turn_ended",
    "desktop_kind": "computeruse",
    "exclusive_input": True,
}
