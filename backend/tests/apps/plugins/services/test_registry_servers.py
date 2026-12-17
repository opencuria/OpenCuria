"""Registry ``server.json`` entries: parsing, transport choice, editor config."""

from __future__ import annotations

from typing import Any

import pytest

from apps.plugins.services.registry_servers import (
    RegistryEntryError,
    RegistryInput,
    RegistryVariable,
    choose_transport,
    mcp_config,
    parse_server,
    title_from_name,
)


def entry(**fields: Any) -> dict[str, Any]:
    return {"name": "io.github.acme/acme-mcp", "version": "1.2.3", **fields}


def test_a_response_and_a_bare_server_object_parse_alike():
    raw = entry(
        title="Acme",
        description="Deploys apps.",
        websiteUrl="https://acme.test",
        repository={"url": "https://github.com/acme/acme-mcp", "source": "github"},
        icons=[
            {"src": "https://acme.test/icon.svg", "mimeType": "image/svg+xml"},
            {"src": "http://acme.test/insecure.png", "sizes": ["32x32"]},
            {"src": "https://acme.test/dark.png", "sizes": ["64x64"], "theme": "DARK"},
        ],
    )

    server = parse_server({"server": raw, "_meta": {}})

    assert server == parse_server(raw)
    assert (server.title, server.description) == ("Acme", "Deploys apps.")
    assert server.website_url == "https://acme.test"
    assert server.repository_url == "https://github.com/acme/acme-mcp"
    assert [icon.src for icon in server.icons] == [
        "https://acme.test/icon.svg",
        "https://acme.test/dark.png",
    ]
    assert server.icons[1].sizes == ("64x64",)
    assert server.icons[1].theme == "dark"


@pytest.mark.parametrize("raw", [{}, {"name": "x"}, {"version": "1"}, [], "text"])
def test_entries_without_name_or_version_are_refused(raw):
    with pytest.raises(RegistryEntryError):
        parse_server(raw)


@pytest.mark.parametrize(
    ("name", "title", "domain"),
    [
        ("com.notion/mcp", "Notion", "notion.com"),
        ("app.linear/linear", "Linear", "linear.app"),
        ("io.github.acme/acme-mcp-server", "Acme", ""),
        ("io.github.acme/mcp", "Acme", ""),
        ("com.example/data_tools", "Data tools", "example.com"),
    ],
)
def test_titles_and_domains_come_from_the_name(name, title, domain):
    server = parse_server({"name": name, "version": "1"})
    assert title_from_name(name) == server.display_title == title
    assert server.namespace_domain == domain


def test_streamable_http_wins_over_sse_and_packages():
    server = parse_server(
        entry(
            remotes=[
                {"type": "sse", "url": "https://acme.test/sse"},
                {"type": "streamable-http", "url": "https://acme.test/mcp"},
                {"type": "websocket", "url": "https://acme.test/ws"},
                {"type": "sse", "url": "http://acme.test/plain"},
            ],
            packages=[
                {
                    "registryType": "npm",
                    "identifier": "acme",
                    "transport": {"type": "stdio"},
                }
            ],
        )
    )

    choice = choose_transport(server)

    assert (choice.transport, choice.url) == (
        "streamable_http",
        "https://acme.test/mcp",
    )
    assert choose_transport(server, remote_url="https://acme.test/sse").transport == (
        "sse"
    )
    with pytest.raises(RegistryEntryError, match="no remote"):
        choose_transport(server, remote_url="https://acme.test/other")


def test_npm_and_pypi_packages_run_pinned_with_fixed_arguments():
    npm = parse_server(
        entry(
            packages=[
                {
                    "registryType": "oci",
                    "identifier": "ghcr.io/acme/acme:1",
                    "transport": {"type": "stdio"},
                },
                {
                    "registryType": "npm",
                    "identifier": "@acme/mcp",
                    "transport": {"type": "stdio"},
                    "packageArguments": [
                        {"type": "positional", "value": "serve"},
                        {"type": "named", "name": "--port", "default": "8080"},
                        {"type": "named", "name": "--token", "value": "{token}"},
                        {"type": "named", "name": "--flagless"},
                        {
                            "type": "named",
                            "name": "--region",
                            "value": "{region}",
                            "variables": {"region": {"default": "eu"}},
                        },
                    ],
                },
            ]
        )
    )
    choice = choose_transport(npm)
    assert (choice.command, choice.args) == (
        "npx",
        ("-y", "@acme/mcp@1.2.3", "serve", "--port", "8080", "--region", "eu"),
    )

    pypi = parse_server(
        entry(
            packages=[
                {
                    "registryType": "pypi",
                    "identifier": "acme-mcp",
                    "version": "0.9",
                    "transport": {"type": "stdio"},
                }
            ]
        )
    )
    assert choose_transport(pypi).args == ("acme-mcp==0.9",)


def test_entries_nothing_can_run_are_refused():
    server = parse_server(
        entry(
            packages=[
                {
                    "registryType": "oci",
                    "identifier": "x",
                    "transport": {"type": "stdio"},
                },
                {
                    "registryType": "npm",
                    "identifier": "y",
                    "transport": {"type": "streamable-http"},
                },
            ]
        )
    )
    with pytest.raises(RegistryEntryError, match="no remote and no npm"):
        choose_transport(server)


def test_inputs_split_into_known_values_and_what_the_user_gives():
    server = parse_server(
        entry(
            remotes=[
                {
                    "type": "streamable-http",
                    "url": "https://{region}.acme.test/{tenant}/mcp",
                    "variables": {
                        "region": {"default": "eu"},
                        "tenant": {"isRequired": True},
                    },
                    "headers": [
                        {"name": "Authorization", "isSecret": True},
                        {
                            "name": "X-Key",
                            "value": "Bearer {key}",
                            "variables": {"key": {"isSecret": True}},
                        },
                        {"name": "X-Mode", "default": "fast"},
                        {"name": "X-Team", "isRequired": True},
                        {"name": "X-Optional"},
                        {"description": "no name"},
                    ],
                }
            ]
        )
    )

    choice = choose_transport(server)

    assert choice.url == "https://eu.acme.test/{tenant}/mcp"
    assert [item.name for item in choice.secrets()] == [
        "Authorization",
        "X-Key",
        "X-Team",
    ]
    assert choice.literal_inputs() == {"X-Mode": "fast"}
    # Values the user gives without a secret become plugin settings.
    assert mcp_config(choice, "acme") == {
        "mcpServers": {
            "acme": {
                "type": "http",
                "url": "https://{{setting.region}}.acme.test/{{setting.tenant}}/mcp",
                "headers": {
                    "Authorization": "${Authorization}",
                    "X-Key": "${X-Key}",
                    "X-Mode": "fast",
                    "X-Team": "{{setting.x_team}}",
                },
            }
        }
    }


def test_stdio_and_sse_configs_carry_env_and_type():
    stdio = choose_transport(
        parse_server(
            entry(
                packages=[
                    {
                        "registryType": "npm",
                        "identifier": "acme",
                        "transport": {"type": "stdio"},
                        "environmentVariables": [
                            {"name": "ACME_TOKEN", "isSecret": True},
                            {"name": "ACME_MODE", "value": "ci"},
                        ],
                    }
                ]
            )
        )
    )
    assert mcp_config(stdio, "acme") == {
        "mcpServers": {
            "acme": {
                "command": "npx",
                "args": ["-y", "acme@1.2.3"],
                "env": {"ACME_TOKEN": "${ACME_TOKEN}", "ACME_MODE": "ci"},
            }
        }
    }
    sse = choose_transport(
        parse_server(entry(remotes=[{"type": "sse", "url": "https://acme.test/sse"}]))
    )
    assert mcp_config(sse, "acme") == {
        "mcpServers": {"acme": {"type": "sse", "url": "https://acme.test/sse"}}
    }


def test_variables_with_secrets_or_without_defaults_stay_templates():
    item = RegistryInput(
        name="X",
        value="{a}-{b}-{c}",
        variables={
            "a": RegistryVariable(default="one"),
            "b": RegistryVariable(secret=True, default="hidden"),
        },
    )
    assert item.needs_secret()
    assert item.literal() is None
    unresolved = RegistryInput(
        name="Y", value="{a}-{c}", variables={"a": RegistryVariable(default="one")}
    )
    assert unresolved.literal() is None
    assert RegistryInput(name="Z", value="Bearer {api_key}").literal() is None
    resolved = RegistryInput(
        name="W", value="{a}", variables={"a": RegistryVariable(default="one")}
    )
    assert resolved.literal() == "one"
