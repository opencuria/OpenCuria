"""Plugin tool arguments: admin-only scopes, and the workspace a plugin goes to."""

from __future__ import annotations

import pytest

from apps.mcp_app.tools.plugin_schemas import activation_schema, create_schema


def _properties(schema) -> set[str]:
    return set(schema["properties"])


@pytest.mark.parametrize(
    ("admin", "public", "has", "lacks"),
    [
        (True, False, {"scope", "enable"}, {"workspace"}),
        (False, False, {"enable"}, {"scope", "workspace"}),
        (True, True, {"scope", "workspace"}, {"enable"}),
        (False, True, {"workspace"}, {"scope", "enable"}),
    ],
)
def test_new_plugins_go_to_the_agents_or_a_named_workspace(
    admin: bool, public: bool, has: set[str], lacks: set[str]
) -> None:
    properties = _properties(create_schema(admin=admin, public=public))

    assert has <= properties
    assert not lacks & properties


@pytest.mark.parametrize(
    ("admin", "public", "required", "default_text"),
    [
        (True, False, ["plugin", "active"], "defaults to the current workspace"),
        (False, False, ["plugin", "active"], "defaults to the current workspace"),
        (True, True, ["plugin", "active"], "not needed with organization_wide"),
        (False, True, ["plugin", "active", "workspace"], "Workspace ID or name."),
    ],
)
def test_activation_names_the_workspace_unless_it_is_the_agents_own(
    admin: bool, public: bool, required: list[str], default_text: str
) -> None:
    schema = activation_schema(admin=admin, public=public)

    assert schema["required"] == required
    properties = schema["properties"]
    assert isinstance(properties, dict)
    assert default_text in str(properties["workspace"])
    assert ("organization_wide" in _properties(schema)) is admin
