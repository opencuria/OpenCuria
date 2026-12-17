"""Plugin payloads of the MCP tools and the translation of component arguments."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from apps.credentials.services.credentials import CredentialSvc
from apps.credentials.services.service_definitions import CredentialServiceSvc
from apps.mcp_app.errors import ToolError
from apps.mcp_app.tools.plugin_payloads import (
    plugin_components,
    plugin_details,
    plugin_summary,
    secret_key,
)
from apps.plugins.services.skill_imports import SkillImportError
from apps.plugins.services.skill_store import SkillStoreService
from tests.apps.mcp_app.conftest import World, _build_world


def requirement(key: str, **fields: Any) -> dict[str, Any]:
    return {
        "key": key,
        "service_name": f"{key} service",
        "service_slug": key,
        "credential_name": "",
        "description": "",
        "required": True,
        **fields,
    }


def mcp_server(**fields: Any) -> dict[str, Any]:
    return {
        "id": uuid.uuid4(),
        "name": "Tools",
        "slug": "tools",
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "@acme/mcp", "a b"],
        "env": {
            "MODE": "fast",
            "GH_TOKEN": "{{ credential.gh }}",
            "NPM_TOKEN": "{{credential.npm}}",
            "LOST": "{{credential.lost}}",
            "MIXED": "Bearer {{credential.gh}}",
        },
        "url": "",
        "headers": {},
        "auth_type": "none",
        "oauth_requirement_key": "",
        **fields,
    }


def plugin(**fields: Any) -> dict[str, Any]:
    return {
        "id": uuid.uuid4(),
        "name": "Acme",
        "slug": "acme",
        "description": "Deploys the Acme app. " * 20,
        "origin": "organization",
        "scope": "organization",
        "editable": False,
        "org_enabled": True,
        "skills": [
            {"id": uuid.uuid4(), "name": "Guide", "description": "", "body": "Use v2."}
        ],
        "mcp_servers": [mcp_server()],
        "credential_requirements": [
            requirement("gh", credential_name="CI token"),
            requirement("npm"),
            requirement("optional", required=False),
        ],
        **fields,
    }


# -- Summaries and details ------------------------------------------------


def test_summaries_name_components_and_required_credentials():
    summary = plugin_summary(plugin())
    assert summary["skills"] == ["Guide"]
    assert summary["mcp_servers"] == ["Tools"]
    assert summary["required_credentials"] == ["gh service", "npm service"]
    assert summary["active_in_organization"] is True
    assert len(summary["description"]) <= 201
    assert "editable" not in summary


def test_organization_release_is_shown_to_admins_of_shared_plugins_only():
    assert "active_in_organization" not in plugin_summary(plugin(), admin=False)
    personal = plugin_summary(plugin(scope="personal", editable=True))
    assert "active_in_organization" not in personal
    assert personal["editable"] is True


def test_details_describe_server_secrets_without_values():
    details = plugin_details(plugin())
    assert details["description"] == plugin()["description"]
    (server,) = details["mcp_servers"]
    assert server["command"] == "npx -y @acme/mcp 'a b'"
    assert server["env"] == {"MODE": "fast", "MIXED": "Bearer {{credential.gh}}"}
    assert server["secrets"] == {
        "GH_TOKEN": "credential 'CI token'",
        "NPM_TOKEN": "each workspace attaches its own credential of 'npm service'",
        "LOST": "missing credential",
    }
    assert "auth_type" not in server
    assert details["skills"][0]["body"] == "Use v2."
    assert details["credential_requirements"][0] == {
        "key": "gh",
        "service": "gh service",
        "service_slug": "gh",
        "credential": "CI token",
        "required": True,
    }
    assert details["credential_requirements"][2]["required"] is False


def test_http_servers_show_headers_and_oauth():
    remote = mcp_server(
        transport="streamable_http",
        command="",
        args=[],
        url="https://mcp.example/mcp",
        env={},
        headers={"X-Team": "core", "X-Key": "{{credential.npm}}"},
        auth_type="oauth",
        oauth_requirement_key="connect",
    )
    (server,) = plugin_details(plugin(mcp_servers=[remote]))["mcp_servers"]
    assert server["headers"] == {"X-Team": "core"}
    assert server["secrets"] == {
        "X-Key": "each workspace attaches its own credential of 'npm service'"
    }
    assert (server["url"], server["auth_type"], server["oauth_requirement_key"]) == (
        "https://mcp.example/mcp",
        "oauth",
        "connect",
    )
    assert "command" not in server
    assert "env" not in server


def test_members_see_only_the_names_of_shared_servers():
    member = plugin_details(plugin(), admin=False)
    assert member["mcp_servers"] == [{"name": "Tools", "slug": "tools"}]
    personal = plugin_details(plugin(scope="personal"), admin=False)
    assert "command" in personal["mcp_servers"][0]


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("GITHUB_TOKEN", "github_token"),
        (" My Key.v2 ", "my_key_v2"),
        ("x-api-key", "x-api-key"),
        ("--__", "secret"),
        ("äöü", "secret"),
    ],
)
def test_secret_names_become_requirement_keys(name, key):
    assert secret_key(name) == key


# -- Component arguments --------------------------------------------------


@pytest.fixture
def world(db) -> World:
    return _build_world()


def stored(**fields: Any) -> dict[str, Any]:
    return {
        "name": "Acme",
        "skills": [{"id": "skill-1", "name": "Guide"}],
        "mcp_servers": [mcp_server(id="server-1")],
        "credential_requirements": [
            {
                "key": "gh",
                "description": "GitHub",
                "required": True,
                "service_id": "service-gh",
                "credential_id": "credential-gh",
            },
            {
                "key": "npm",
                "description": "",
                "required": False,
                "service_id": "service-npm",
            },
        ],
        **fields,
    }


def test_skills_get_positions_and_keep_ids_by_name(world):
    values = plugin_components(
        world.ctx(),
        {"skills": [{"name": "New", "body": "b"}, {"name": "GUIDE", "body": "c"}]},
        stored(),
    )
    assert values == {
        "skills": [
            {"name": "New", "body": "b", "position": 0},
            {"name": "GUIDE", "body": "c", "position": 1, "id": "skill-1"},
        ]
    }


def test_servers_keep_ids_by_name_or_slug(world):
    values = plugin_components(
        world.ctx(),
        {
            "mcp_servers": [
                {"name": "tools"},
                {"name": "Other", "slug": "tools"},
                {"name": "New"},
            ]
        },
        stored(
            mcp_servers=[mcp_server(id="server-1", env={})], credential_requirements=[]
        ),
    )
    assert [server.get("id") for server in values["mcp_servers"]] == [
        "server-1",
        "server-1",
        None,
    ]
    assert values["credential_requirements"] == []


def test_secret_values_become_placeholders_and_new_services(world):
    values = plugin_components(
        world.ctx(),
        {
            "name": "Fresh",
            "mcp_servers": [
                {
                    "name": "Tools",
                    "env": {"MODE": "fast"},
                    "secrets": {"API_TOKEN": "sk-1"},
                },
                {
                    "name": "Remote",
                    "transport": "sse",
                    "secrets": {"X-Key": {"per_user": True}},
                },
            ],
        },
    )
    tools, remote = values["mcp_servers"]
    assert tools["env"] == {"MODE": "fast", "API_TOKEN": "{{credential.api_token}}"}
    assert "secrets" not in tools
    assert remote["headers"] == {"X-Key": "{{credential.x-key}}"}
    assert values["credential_requirements"] == [
        {
            "key": "api_token",
            "description": "",
            "required": True,
            "new_service": {"name": "API_TOKEN (Fresh)", "env_var_name": "API_TOKEN"},
            "credential_id": None,
            "value": "sk-1",
        },
        {
            "key": "x-key",
            "description": "",
            "required": True,
            "new_service": {"name": "X-Key (Fresh)", "env_var_name": "X-Key"},
            "credential_id": None,
        },
    ]


def test_known_secrets_keep_their_service_and_credential(world):
    values = plugin_components(
        world.ctx(),
        {
            "mcp_servers": [
                {"name": "Tools", "secrets": {"GH": None, "NPM": "new-value"}}
            ]
        },
        stored(),
    )
    by_key = {item["key"]: item for item in values["credential_requirements"]}
    assert by_key["gh"] == {
        "key": "gh",
        "description": "GitHub",
        "required": True,
        "service_id": "service-gh",
        "credential_id": "credential-gh",
    }
    assert by_key["npm"]["service_id"] == "service-npm"
    assert by_key["npm"]["value"] == "new-value"
    assert by_key["npm"]["credential_id"] is None


def test_a_secret_without_value_or_saved_credential_is_refused(world):
    with pytest.raises(ToolError, match="Secret 'NEW' has nothing saved yet"):
        plugin_components(
            world.ctx(), {"mcp_servers": [{"name": "Tools", "secrets": {"NEW": None}}]}
        )


def test_secrets_may_link_an_existing_credential(world):
    service = CredentialServiceSvc().create_secret_service(
        name="Deploy", env_var_name="DEPLOY", organization_id=world.org.id
    )
    credential = CredentialSvc().create_personal_credential(
        service_id=service.id,
        name="my deploy key",
        value="v",
        user=world.user,
        org_id=world.org.id,
    )
    values = plugin_components(
        world.ctx(),
        {
            "mcp_servers": [
                {
                    "name": "Tools",
                    "secrets": {"DEPLOY": {"credential": "my deploy key"}},
                }
            ]
        },
    )
    (linked,) = values["credential_requirements"]
    assert (linked["service_id"], linked["credential_id"]) == (
        service.id,
        credential.id,
    )
    assert "new_service" not in linked


def test_secrets_removed_from_every_server_are_retired(world):
    current = stored(
        mcp_servers=[
            mcp_server(
                id="server-1",
                env={"GH_TOKEN": "{{credential.gh}}", "N": "{{credential.npm}}"},
            )
        ]
    )
    values = plugin_components(
        world.ctx(),
        {"mcp_servers": [{"name": "Tools", "env": {"N": "{{credential.npm}}"}}]},
        current,
    )
    assert [item["key"] for item in values["credential_requirements"]] == ["npm"]


def test_explicit_requirements_resolve_services_and_credentials(world):
    service = CredentialServiceSvc().create_secret_service(
        name="Registry", env_var_name="REGISTRY", organization_id=world.org.id
    )
    credential = CredentialSvc().create_personal_credential(
        service_id=service.id,
        name="registry key",
        value="v",
        user=world.user,
        org_id=world.org.id,
    )
    values = plugin_components(
        world.ctx(),
        {
            "credential_requirements": [
                {
                    "key": "registry",
                    "service": "Registry",
                    "credential": "registry key",
                },
                {
                    "key": "plain",
                    "service": service.slug,
                    "required": False,
                    "description": "d",
                },
            ]
        },
        stored(),
    )
    assert values["credential_requirements"] == [
        {
            "key": "registry",
            "description": "",
            "required": True,
            "service_id": service.id,
            "credential_id": credential.id,
        },
        {
            "key": "plain",
            "description": "d",
            "required": False,
            "service_id": service.id,
        },
    ]


def test_unknown_services_name_the_listing_tool(world):
    with pytest.raises(ToolError, match="workspace_options"):
        plugin_components(
            world.ctx(), {"credential_requirements": [{"key": "a", "service": "Nope"}]}
        )


def test_metadata_only_changes_keep_the_stored_components(world):
    assert plugin_components(world.ctx(), {"name": "Renamed"}, stored()) == {}


def test_oauth_requirements_of_kept_servers_are_not_retired(world):
    current = stored(
        mcp_servers=[mcp_server(id="server-1", env={"C": "{{credential.gh}}"})]
    )
    remote = {
        "name": "Remote",
        "transport": "streamable_http",
        "auth_type": "oauth",
        "oauth_requirement_key": "gh",
    }
    values = plugin_components(world.ctx(), {"mcp_servers": [remote]}, current)
    assert [item["key"] for item in values["credential_requirements"]] == ["gh", "npm"]


def test_explicit_requirements_are_never_retired(world):
    service = CredentialServiceSvc().create_secret_service(
        name="Registry", env_var_name="REGISTRY", organization_id=world.org.id
    )
    values = plugin_components(
        world.ctx(),
        {
            "mcp_servers": [{"name": "Tools", "env": {}}],
            "credential_requirements": [{"key": "gh", "service": "Registry"}],
        },
        stored(),
    )
    assert [item["key"] for item in values["credential_requirements"]] == ["gh"]
    assert values["credential_requirements"][0]["service_id"] == service.id


def test_skill_sources_add_imported_folders_to_the_kept_skills(
    world, monkeypatch: pytest.MonkeyPatch
):
    draft = {"name": "pdf", "description": "PDFs.", "body": "Use it.", "files": []}
    monkeypatch.setattr(
        SkillStoreService, "import_git", lambda _self, source: ([draft], [source])
    )
    current = stored(
        skills=[{"id": "skill-1", "name": "Guide", "description": "d", "body": "b"}]
    )

    values = plugin_components(
        world.ctx(),
        {"skill_sources": ["anthropics/skills/pdf"], "settings": [{"key": "region"}]},
        current,
    )

    assert values == {
        "skills": [
            {
                "name": "Guide",
                "description": "d",
                "body": "b",
                "position": 0,
                "id": "skill-1",
            },
            {**draft, "position": 1},
        ],
        "settings": [{"key": "region"}],
    }


def test_a_skill_source_that_fails_to_import_names_itself(
    world, monkeypatch: pytest.MonkeyPatch
):
    def fail(_self: SkillStoreService, source: str) -> tuple[list[Any], list[str]]:
        raise SkillImportError("No SKILL.md found at this source")

    monkeypatch.setattr(SkillStoreService, "import_git", fail)

    with pytest.raises(ValueError, match=r"'acme/none'.*No SKILL"):
        plugin_components(world.ctx(), {"skill_sources": ["acme/none"]}, None)


def test_details_show_settings_files_and_setup_to_who_may_change_them():
    details = plugin(
        scope="personal",
        category="documents",
        has_setup=True,
        setup_script_linux="echo ready\n",
        setup_script_windows="",
        settings=[
            {
                "key": "region",
                "label": "Region",
                "type": "select",
                "required": True,
                "default": "eu",
                "options": ["eu", "us"],
            }
        ],
        skills=[
            {
                "id": "s",
                "name": "pdf",
                "description": "PDFs",
                "body": "b",
                "license": "Apache-2.0",
                "source_url": "https://github.com/a/b/tree/c/pdf",
                "files": [{"path": "scripts/run.py"}],
            }
        ],
    )

    data = plugin_details(details, admin=False)

    assert data["category"] == "documents"
    assert data["has_setup"] is True
    assert data["setup_script_linux"] == "echo ready\n"
    assert data["setup_script_windows"] is None
    assert data["settings"] == [
        {
            "key": "region",
            "label": "Region",
            "type": "select",
            "required": True,
            "default": "eu",
            "options": ["eu", "us"],
        }
    ]
    assert data["skills"][0]["files"] == ["scripts/run.py"]
    assert data["skills"][0]["license"] == "Apache-2.0"
    shared = plugin_details({**details, "scope": "organization"}, admin=False)
    assert "setup_script_linux" not in shared
