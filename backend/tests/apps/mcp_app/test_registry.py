"""Guards for the model-facing tool contract: few, consistent, well described."""

from __future__ import annotations

from collections.abc import Iterator

import jsonschema
from pydantic import JsonValue

from apps.mcp_app.registry import ToolSpec
from apps.mcp_app.tenancy import LOCATORS
from apps.mcp_app.tools import TOOLS


def _object(value: JsonValue) -> dict[str, JsonValue]:
    assert isinstance(value, dict), value
    return value


def _names(value: JsonValue) -> set[str]:
    """Return the keys of a JSON object or the strings of a JSON array."""
    if isinstance(value, dict):
        return set(value)
    assert isinstance(value, list), value
    return {str(item) for item in value}


def _walk_properties(
    schema: dict[str, JsonValue], path: str
) -> Iterator[tuple[str, dict[str, JsonValue]]]:
    for name, value in _object(schema.get("properties", {})).items():
        prop = _object(value)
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
        assert _names(schema.get("required", [])) <= _names(schema["properties"])
        for path, prop in _walk_properties(schema, tool.name):
            open_map = (
                prop.get("type") == "object"
                and "additionalProperties" in prop
                and prop["additionalProperties"] is not False
            )
            if not open_map:
                assert prop.get("description"), f"{path} needs a description"


def _properties(spec: ToolSpec | None) -> set[str]:
    assert spec is not None
    return _names(spec.input_schema["properties"])


def test_members_are_not_offered_admin_only_tools_or_arguments():
    """Admin-only tools and arguments are hidden; the text never points at them."""
    admin = {tool.name: tool.for_role(admin=True) for tool in TOOLS}
    member = {tool.name: spec for tool in TOOLS if (spec := tool.for_role(admin=False))}
    # Members manage their personal plugins with the same tools.
    assert {"plugin_create", "plugin_update", "plugin_delete"} <= set(member)
    assert "scope" in _properties(admin["plugin_create"])
    assert "scope" not in _properties(member["plugin_create"])
    assert "enable" in _properties(member["plugin_create"])
    assert "organization_wide" in _properties(admin["plugin_set_active"])
    assert "organization_wide" not in _properties(member["plugin_set_active"])
    for role in (admin, member):
        activation = role["plugin_set_active"]
        assert activation is not None
        assert "workspace" not in _names(activation.input_schema["required"])
    for tool in member.values():
        jsonschema.Draft202012Validator.check_schema(tool.input_schema)
        text = tool.description + str(tool.input_schema)
        assert "admin" not in text.lower(), tool.name


def test_every_reference_argument_names_a_locator_and_an_argument() -> None:
    """The public server can find the organization of every declared reference."""
    for tool in TOOLS:
        schema = tool.for_public(admin=True)
        assert schema is not None
        properties = _names(schema.input_schema["properties"])
        for ref in tool.tenancy.refs:
            assert ref in LOCATORS, (tool.name, ref)
            assert ref in properties, (tool.name, ref)
        merge = tool.tenancy.merge
        if merge is not None:
            assert {"limit", "offset"} <= properties, tool.name


def test_public_contracts_fit_clients_outside_opencuria() -> None:
    """No own workspace, no next step; members never see admin text there."""
    for tool in TOOLS:
        for admin in (True, False):
            spec = tool.for_public(admin=admin)
            if spec is None:
                continue
            jsonschema.Draft202012Validator.check_schema(spec.input_schema)
            for phrase in ("current workspace", "your next step", "this workspace"):
                assert phrase not in spec.description, (tool.name, phrase)
                assert phrase not in str(spec.input_schema), (tool.name, phrase)
            if not admin:
                text = spec.description + str(spec.input_schema)
                assert "admin" not in text.lower(), tool.name
        variant = tool.public
        if variant is not None and tool.member_description and variant.description:
            assert variant.member_description, tool.name
        if variant is not None and tool.member_schema and variant.input_schema:
            assert variant.member_schema, tool.name


def test_admin_arguments_are_the_ones_members_lack() -> None:
    by_name = {tool.name: tool for tool in TOOLS}
    assert by_name["plugin_create"].admin_arguments() == {"scope"}
    assert by_name["plugin_set_active"].admin_arguments() == {"organization_wide"}
    assert by_name["workspace_list"].admin_arguments() == frozenset()


def test_annotations_mark_what_overwrites_interrupts_or_reaches_out() -> None:
    hints = {tool.name: tool.to_mcp().annotations for tool in TOOLS}
    for name in (
        "workspace_update",
        "workspace_stop",
        "workspace_delete",
        "chat_stop",
        "chat_delete",
        "plugin_update",
        "plugin_set_active",
        "plugin_delete",
        "scheduled_task_update",
        "scheduled_task_delete",
    ):
        annotation = hints[name]
        assert annotation is not None
        assert annotation.destructiveHint, name
    for name in ("chat_start", "workspace_create", "plugin_create", "app_publish"):
        annotation = hints[name]
        assert annotation is not None
        assert not annotation.destructiveHint, name
        assert not annotation.readOnlyHint, name
    open_world = {name for name, hint in hints.items() if hint and hint.openWorldHint}
    assert open_world == {"plugin_create", "plugin_update"}
