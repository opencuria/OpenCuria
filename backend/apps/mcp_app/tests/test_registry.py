"""Guards for the model-facing tool contract: few, consistent, well described."""

from __future__ import annotations

import jsonschema

from apps.mcp_app.tools import TOOLS

PREFIXES = ("opencuria_", "model_", "workspace_", "chat_", "plugin_")
PREFIXES += ("scheduled_task_", "app_")
READ_ONLY_VERBS = ("_list", "_get", "_read", "_options", "_context")


def _walk_properties(schema: dict, path: str):
    for name, prop in schema.get("properties", {}).items():
        yield f"{path}.{name}", prop
        if prop.get("type") == "object":
            yield from _walk_properties(prop, f"{path}.{name}")
        items = prop.get("items")
        if isinstance(items, dict) and items.get("type") == "object":
            yield from _walk_properties(items, f"{path}.{name}[]")


def test_every_tool_has_a_strict_documented_schema():
    for tool in TOOLS:
        schema = tool.input_schema
        jsonschema.Draft202012Validator.check_schema(schema)
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False, tool.name
        assert set(schema.get("required", [])) <= set(schema["properties"])
        for path, prop in _walk_properties(schema, tool.name):
            if prop.get("type") == "object" and "additionalProperties" in prop:
                if prop["additionalProperties"] is not False:
                    continue
            assert prop.get("description"), f"{path} needs a description"


def test_members_are_not_offered_admin_only_tools_or_arguments():
    """Admin-only tools and arguments are hidden; the text never points at them."""
    admin = {tool.name: tool.for_role(admin=True) for tool in TOOLS}
    member = {tool.name: spec for tool in TOOLS if (spec := tool.for_role(admin=False))}
    # Members manage their personal plugins with the same tools.
    assert {"plugin_create", "plugin_update", "plugin_delete"} <= set(member)
    assert "scope" in admin["plugin_create"].input_schema["properties"]
    assert "scope" not in member["plugin_create"].input_schema["properties"]
    assert "enable" in member["plugin_create"].input_schema["properties"]
    activation = admin["plugin_set_active"].input_schema
    assert "organization" in activation["properties"]
    assert "organization" not in member["plugin_set_active"].input_schema["properties"]
    for role in (admin, member):
        assert "workspace" not in role["plugin_set_active"].input_schema["required"]
    for tool in member.values():
        jsonschema.Draft202012Validator.check_schema(tool.input_schema)
        text = tool.description + str(tool.input_schema)
        assert "admin" not in text.lower(), tool.name
