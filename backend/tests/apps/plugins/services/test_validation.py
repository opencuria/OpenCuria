"""Normalization and validation of plugin, skill, MCP server and requirement payloads."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from apps.credentials.models import CredentialService
from apps.plugins.services.validation import (
    DEFAULT_REQUEST_TIMEOUT_SECONDS,
    DEFAULT_STARTUP_TIMEOUT_SECONDS,
    McpServerValues,
    PayloadTypeError,
    RequirementLink,
    assert_unique_slugs,
    is_payload,
    normalize_mcp_payload,
    normalize_requirement_key,
    normalize_skill_payload,
    normalize_slug,
    placeholder_keys,
    split_command_line,
    validate_name,
    validate_no_oauth_placeholders,
    validate_oauth_requirements,
    validate_placeholder_mapping,
)
from common.exceptions import ConflictError

OAUTH_URL = "https://mcp.example/mcp"
ORG = uuid.uuid4()


# -- Names, slugs and keys ------------------------------------------------


def test_slugs_are_normalized_and_bounded():
    assert normalize_slug("  My Plugin! v2 ") == "my-plugin-v2"
    with pytest.raises(ValueError, match="Skill slug must not be empty"):
        normalize_slug("!!!", field="Skill slug")
    with pytest.raises(ValueError, match="at most 255"):
        normalize_slug("a" * 256)


@pytest.mark.parametrize("key", ["github_token", "API-key", "a", "_private_"])
def test_requirement_keys_are_stable_identifiers(key):
    assert normalize_requirement_key(f" {key} ") == key


@pytest.mark.parametrize(
    ("key", "message"),
    [
        ("", "must not be empty"),
        ("a" * 256, "too long"),
        ("-leading", "stable identifier"),
        ("trailing-", "stable identifier"),
        ("with space", "stable identifier"),
        ("dot.ted", "stable identifier"),
    ],
)
def test_unstable_requirement_keys_are_refused(key, message):
    with pytest.raises(ValueError, match=message):
        normalize_requirement_key(key)


def test_names_are_stripped_and_bounded():
    assert validate_name("  Acme  ") == "Acme"
    with pytest.raises(ValueError, match="Skill name must not be empty"):
        validate_name("   ", field="Skill name")
    with pytest.raises(ValueError, match="at most 255"):
        validate_name("n" * 256)


def test_payloads_are_mappings_with_text_keys():
    assert is_payload({"name": "x"})
    assert not is_payload({1: "x"})
    assert not is_payload(["name"])


# -- Env and header mappings ----------------------------------------------


def test_mappings_keep_literals_and_credential_placeholders():
    assert validate_placeholder_mapping(
        {" TOKEN ": "{{ credential.github_token }}", "MODE": "fast"}, field="MCP env"
    ) == {"TOKEN": "{{ credential.github_token }}", "MODE": "fast"}


@pytest.mark.parametrize(
    ("mapping", "error", "message"),
    [
        (["A"], PayloadTypeError, "MCP env must be a mapping"),
        ({"A": 1}, PayloadTypeError, "keys and values must be strings"),
        ({1: "a"}, PayloadTypeError, "keys and values must be strings"),
        ({"  ": "a"}, ValueError, "keys must be 1..256"),
        ({"k" * 257: "a"}, ValueError, "keys must be 1..256"),
        ({"A": "v" * 4097}, ValueError, "exceeds 4096"),
        ({"A": "{{ env.HOME }}"}, ValueError, "unsupported placeholder"),
        ({"A": "{{credential.a}} }}"}, ValueError, "unsupported placeholder"),
        ({f"K{i}": "v" for i in range(65)}, ValueError, "at most 64 entries"),
    ],
)
def test_malformed_mappings_are_refused(mapping, error, message):
    with pytest.raises(error, match=message):
        validate_placeholder_mapping(mapping, field="MCP env")


def test_placeholder_keys_are_found_in_text_only():
    assert placeholder_keys("{{credential.a}}-{{ credential.b.c }}") == ["a", "b.c"]
    assert placeholder_keys({"a": "{{credential.a}}"}) == []


def test_duplicate_component_slugs_conflict():
    assert_unique_slugs(["a", "b"], "skill")
    with pytest.raises(ConflictError, match="Duplicate skill slug 'a'"):
        assert_unique_slugs(["a", "b", "a"], "skill")


# -- Skills ---------------------------------------------------------------


def test_normalize_skill_payload_uses_and_strips_frontmatter():
    document = "---\nname: Deploy\ndescription: Ships the app.\n---\n\nRun deploy."
    normalized = normalize_skill_payload({"body": document}, 0)
    assert normalized["name"] == "Deploy"
    assert normalized["slug"] == "deploy"
    assert normalized["description"] == "Ships the app."
    assert normalized["body"] == "Run deploy."

    explicit = normalize_skill_payload(
        {"name": "Ship", "description": "Mine.", "body": document}, 3
    )
    assert (explicit["name"], explicit["description"], explicit["position"]) == (
        "Ship",
        "Mine.",
        3,
    )
    derived = normalize_skill_payload(
        {"name": "Docs", "body": "```\n# Heading\n\nProse  line.\n"}, 0
    )
    assert derived["description"] == "Heading"

    for item, message in (
        ({"name": "Long", "description": "x" * 1025, "body": "b"}, "1024"),
        ({"name": "Empty", "body": "---\nname: x\n---\n"}, "must not be empty"),
        ({"body": "No name anywhere."}, "Skill name must not be empty"),
        ({"name": "Typed", "description": 5, "body": "b"}, "must be text"),
    ):
        with pytest.raises(ValueError, match=message):
            normalize_skill_payload(item, 0)


def test_skill_ids_positions_and_descriptions_are_normalized():
    skill_id = uuid.uuid4()
    skill = normalize_skill_payload(
        {
            "id": skill_id,
            "name": "Ship",
            "description": "  Ships\n the   app. ",
            "body": "b",
            "position": "7",
        },
        0,
    )
    assert (skill["id"], skill["position"], skill["description"]) == (
        skill_id,
        7,
        "Ships the app.",
    )
    assert (
        normalize_skill_payload({"name": "S", "body": "b", "id": 42}, 2)["id"] == "42"
    )
    assert (
        normalize_skill_payload({"name": "S", "body": "b", "id": ""}, 2)["id"] is None
    )
    assert normalize_skill_payload({"name": "S", "body": "b"}, 2)["position"] == 2


@pytest.mark.parametrize(
    ("changes", "error", "message"),
    [
        ({"position": "first"}, ValueError, "must be an integer"),
        ({"position": -1}, ValueError, "between 0 and 10000"),
        ({"position": 10_001}, ValueError, "between 0 and 10000"),
        ({"body": ["b"]}, PayloadTypeError, "Skill body must be text"),
        ({"body": "x" * 200_001}, ValueError, "at most 200000"),
        ({"body": "  \n "}, ValueError, "Skill body must not be empty"),
    ],
)
def test_malformed_skills_are_refused(changes, error, message):
    with pytest.raises(error, match=message):
        normalize_skill_payload({"name": "S", "body": "b", **changes}, 0)


# -- MCP servers ----------------------------------------------------------


def server(**fields: Any) -> McpServerValues:
    return normalize_mcp_payload({"name": "Acme MCP", "command": "acme-mcp", **fields})


def http_server(**fields: Any) -> McpServerValues:
    return normalize_mcp_payload(
        {
            "name": "Remote",
            "transport": "streamable_http",
            "url": "https://remote.example/mcp",
            **fields,
        }
    )


def oauth_server(**fields: Any) -> McpServerValues:
    return http_server(
        url=OAUTH_URL, auth_type="oauth", oauth_requirement_key="connect", **fields
    )


def test_stdio_servers_get_defaults():
    values = server()
    assert values == {
        "id": None,
        "name": "Acme MCP",
        "slug": "acme-mcp",
        "transport": "stdio",
        "command": "acme-mcp",
        "args": [],
        "cwd": "/workspace",
        "env": {},
        "resources": {},
        "tool_policy": {},
        "runtime_artifact": {},
        "url": "",
        "headers": {},
        "auth_type": "none",
        "oauth_requirement_key": "",
        "startup_timeout_seconds": DEFAULT_STARTUP_TIMEOUT_SECONDS,
        "request_timeout_seconds": DEFAULT_REQUEST_TIMEOUT_SECONDS,
    }


def test_command_lines_split_without_a_shell():
    assert split_command_line("uvx", ["tool"]) == ("uvx", ["tool"])
    assert split_command_line("uvx  tool --flag 'a b'", []) == (
        "uvx",
        ["tool", "--flag", "a b"],
    )
    with pytest.raises(ValueError, match="command is required"):
        split_command_line("   ", [])


def test_http_servers_keep_url_headers_and_timeouts():
    values = http_server(
        headers={"X-Team": "{{credential.team}}"},
        startup_timeout_seconds="30",
        request_timeout_seconds=1,
    )
    assert (values["transport"], values["url"], values["command"]) == (
        "streamable_http",
        "https://remote.example/mcp",
        "",
    )
    assert values["headers"] == {"X-Team": "{{credential.team}}"}
    assert (values["startup_timeout_seconds"], values["request_timeout_seconds"]) == (
        30,
        1,
    )


def test_runtime_declarations_are_stored_compactly():
    values = server(
        resources={"desktop": {"activation": "first_tool"}},
        tool_policy={"internal_tools": ["stop"], "on_run_end": "stop"},
        runtime_artifact={"id": "computer-use", "version": "1.0"},
    )
    assert values["resources"] == {"desktop": {"activation": "first_tool"}}
    assert values["tool_policy"] == {"internal_tools": ["stop"], "on_run_end": "stop"}
    assert values["runtime_artifact"] == {"id": "computer-use", "version": "1.0"}


@pytest.mark.parametrize(
    ("fields", "error", "message"),
    [
        ({"transport": "builtin"}, ValueError, "transport must be one of"),
        ({"transport": "ftp"}, ValueError, "transport must be one of"),
        ({"command": 5}, PayloadTypeError, "command must be a string"),
        ({"args": "-y"}, PayloadTypeError, "list of strings"),
        ({"args": ["-y", 1]}, PayloadTypeError, "list of strings"),
        ({"args": ["a"] * 65}, ValueError, "at most 64 entries"),
        ({"args": ["a" * 1025]}, ValueError, "maximum length"),
        ({"args": ["a\x00b"]}, ValueError, "null bytes"),
        ({"command": ""}, ValueError, "command is required"),
        ({"command": "acme;rm"}, ValueError, "single executable"),
        ({"command": "a" * 1025}, ValueError, "command exceeds maximum length"),
        ({"url": "https://x.example"}, ValueError, "url must be empty for stdio"),
        ({"url": 5}, PayloadTypeError, "url must be a string"),
        ({"cwd": "   "}, ValueError, "cwd must not be empty"),
        ({"cwd": "/a\x00"}, ValueError, "cwd is invalid"),
        ({"startup_timeout_seconds": "soon"}, ValueError, "must be integers"),
        ({"request_timeout_seconds": 601}, ValueError, "between 1 and 600"),
        ({"startup_timeout_seconds": -1}, ValueError, "between 1 and 600"),
        ({"startup_timeout_seconds": "0"}, ValueError, "between 1 and 600"),
        ({"auth_type": "basic"}, ValueError, "'none' or 'oauth'"),
        ({"oauth_requirement_key": "connect"}, ValueError, "requires auth_type"),
        (
            {"auth_type": "oauth", "oauth_requirement_key": "c"},
            ValueError,
            "only supported for HTTP",
        ),
        ({"name": ""}, ValueError, "MCP server name must not be empty"),
    ],
)
def test_malformed_stdio_servers_are_refused(fields, error, message):
    with pytest.raises(error, match=message):
        server(**fields)


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"url": ""}, "http\\(s\\) URL"),
        ({"url": "ftp://remote.example"}, "http\\(s\\) URL"),
        ({"url": "https://x.example/" + "a" * 2048}, "url exceeds maximum length"),
        ({"command": "acme"}, "command/args must be empty"),
        ({"args": ["--x"]}, "command/args must be empty"),
        ({"auth_type": "oauth"}, "require oauth_requirement_key"),
        (
            {
                "auth_type": "oauth",
                "oauth_requirement_key": "c",
                "headers": {"AUTHORIZATION": "Bearer x"},
            },
            "Authorization header is managed",
        ),
        ({"runtime_artifact": {"id": "a", "version": "1"}}, "require stdio"),
        ({"resources": {"desktop": {}}}, "desktop resources require stdio"),
    ],
)
def test_malformed_http_servers_are_refused(fields, message):
    with pytest.raises(ValueError, match=message):
        http_server(**fields)


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"tool_policy": {"on_run_end": "stop"}}, "lifecycle tool must be declared"),
        (
            {"tool_policy": {"internal_tools": ["a"], "exposed_tools": ["a", "b"]}},
            "cannot be exposed",
        ),
        (
            {"tool_policy": {"hidden_tools": ["b"], "exposed_tools": ["a", "b"]}},
            "Hidden tools cannot be exposed",
        ),
        ({"tool_policy": {"exclusive_input": True}}, "Exclusive input requires"),
        (
            {"tool_policy": {"desktop_kind": "computeruse"}},
            "Computer-use tools require",
        ),
        (
            {"resources": {"desktop": {}}, "env": {"DISPLAY": ":1"}},
            "supplies DISPLAY and XAUTHORITY",
        ),
    ],
)
def test_inconsistent_runtime_declarations_are_refused(fields, message):
    with pytest.raises(ValueError, match=message):
        server(**fields)


def test_desktop_servers_may_declare_desktop_tools():
    values = server(
        resources={"desktop": {}},
        tool_policy={"desktop_kind": "computeruse", "exclusive_input": True},
    )
    assert values["tool_policy"] == {
        "desktop_kind": "computeruse",
        "exclusive_input": True,
    }


# -- OAuth requirements ---------------------------------------------------


def oauth_service(**fields: Any) -> CredentialService:
    values = {
        "name": "Connect",
        "credential_type": "mcp_oauth",
        "oauth_server_url": OAUTH_URL,
        "organization_id": None,
        **fields,
    }
    return CredentialService(**values)


def link(
    service: CredentialService, key: str = "connect", **fields: Any
) -> RequirementLink:
    return RequirementLink(key=key, service=service, **fields)


def test_oauth_servers_bind_to_their_required_service():
    validate_oauth_requirements(
        [oauth_server(), server()], [link(oauth_service())], organization_id=ORG
    )
    validate_oauth_requirements(
        [oauth_server()],
        [link(oauth_service(organization_id=ORG), required=True)],
        organization_id=ORG,
    )


@pytest.mark.parametrize(
    ("requirements", "message"),
    [
        ([], "must reference a required MCP OAuth service"),
        ([link(oauth_service(), key="other")], "must reference a required"),
        ([link(oauth_service(credential_type="api_key"))], "must reference a required"),
        ([link(oauth_service(), required=False)], "must reference a required"),
        (
            [link(oauth_service(oauth_server_url="https://other.example/mcp"))],
            "must exactly match",
        ),
        (
            [link(oauth_service(organization_id=uuid.uuid4()))],
            "not visible to the plugin organization",
        ),
    ],
)
def test_oauth_servers_without_a_matching_service_are_refused(requirements, message):
    with pytest.raises(ValueError, match=message):
        validate_oauth_requirements([oauth_server()], requirements, organization_id=ORG)


def test_oauth_services_are_only_for_oauth_servers():
    with pytest.raises(ValueError, match="only be used by OAuth MCP servers"):
        validate_oauth_requirements(
            [server()], [link(oauth_service())], organization_id=ORG
        )
    api_key = link(oauth_service(credential_type="api_key"), key="token")
    validate_oauth_requirements([server()], [api_key], organization_id=ORG)


def test_oauth_stdio_values_are_refused_even_when_built_by_hand():
    stdio = server()
    stdio["auth_type"] = "oauth"
    stdio["oauth_requirement_key"] = "connect"
    with pytest.raises(ValueError, match="only on HTTP MCP transports"):
        validate_oauth_requirements(
            [stdio], [link(oauth_service())], organization_id=ORG
        )


def test_oauth_grants_never_fill_env_or_header_placeholders():
    requirements = [
        link(oauth_service()),
        link(oauth_service(credential_type="api_key"), key="token"),
    ]
    validate_no_oauth_placeholders(
        [server(env={"TOKEN": "{{credential.token}}"})], requirements
    )
    for leaking in (
        server(env={"GRANT": "Bearer {{credential.connect}}"}),
        http_server(headers={"X-Grant": "{{ credential.connect }}"}),
    ):
        with pytest.raises(ValueError, match="cannot be used as plugin placeholders"):
            validate_no_oauth_placeholders([leaking], requirements)
