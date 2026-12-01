"""Built-in and catalog plugins, seeded after every ``migrate``.

Built-ins belong to the code: they are rewritten from these constants on every
run, so changing them needs no migration. Catalog plugins may be edited by
staff in the Django admin and are only created when neither their id nor their
global slug exists. Seeding never activates a plugin for an organization.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from django.apps import AppConfig
from django.apps import apps as installed_apps
from django.apps.registry import Apps

from apps.credentials.catalog import NOTION_OAUTH_SERVICE_ID, seed_credential_services

from .bundled import computer_use
from .catalog_repository import PluginCatalogRepository


@dataclass(frozen=True)
class SkillSeed:
    """A skill of a seeded plugin."""

    slug: str
    name: str
    description: str
    body: str
    position: int = 0


@dataclass(frozen=True)
class McpServerSeed:
    """An MCP server of a seeded plugin; every field is written."""

    slug: str
    name: str
    transport: str
    command: str = ""
    args: list[str] = field(default_factory=list)
    cwd: str = "/workspace"
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    auth_type: str = "none"
    oauth_requirement_key: str = ""
    resources: dict[str, Any] = field(default_factory=dict)
    tool_policy: dict[str, Any] = field(default_factory=dict)
    runtime_artifact: dict[str, Any] = field(default_factory=dict)
    startup_timeout_seconds: int = 60
    request_timeout_seconds: int = 600


@dataclass(frozen=True)
class RequirementSeed:
    """A credential requirement of a seeded plugin."""

    key: str
    credential_service_id: uuid.UUID
    description: str = ""
    required: bool = True


@dataclass(frozen=True)
class PluginSeed:
    """A global plugin with its skills, MCP servers and requirements."""

    id: uuid.UUID
    slug: str
    name: str
    description: str
    servers: tuple[McpServerSeed, ...]
    skills: tuple[SkillSeed, ...] = ()
    requirements: tuple[RequirementSeed, ...] = ()


#: The workspace desktop starts when the agent first calls one of the tools.
DESKTOP_ON_FIRST_TOOL = {"desktop": {"activation": "first_tool"}}

OPENCURIA_PLUGIN_ID = uuid.UUID("128eb61c-0bc6-4c64-8a1b-2c9dc4e440b6")

PLAYWRIGHT_PLUGIN_ID = uuid.UUID("b1a7c2e4-9f3d-4a5b-8c6d-7e8f9a0b1c2d")
PLAYWRIGHT_PLUGIN_SLUG = "playwright"
#: Headed Chromium on the shared workspace desktop so the browser is visible in
#: the desktop viewer. ``--headless`` must stay out: headed is the
#: playwright-mcp default. Display bindings are supplied by the runner, never
#: static environment.
PLAYWRIGHT_MCP_ARGS = [
    "-y",
    "@playwright/mcp@latest",
    "--isolated",
    "--no-sandbox",
    "--executable-path",
    "/usr/bin/google-chrome-stable",
    "--output-dir",
    "/workspace/.opencuria/playwright",
]
#: Windows guests drive Microsoft Edge; the Linux Chrome path and sandbox
#: flag do not apply there.
PLAYWRIGHT_MCP_WINDOWS_ARGS = [
    "-y",
    "@playwright/mcp@latest",
    "--isolated",
    "--browser",
    "msedge",
    "--output-dir",
    "/workspace/.opencuria/playwright",
]

NOTION_PLUGIN_ID = uuid.UUID("1d672e4d-0bf0-4db9-8e71-7d98a82b2b17")

BUILTIN_PLUGINS = (
    PluginSeed(
        id=OPENCURIA_PLUGIN_ID,
        slug="opencuria",
        name="OpenCuria",
        description=(
            "Lets the agent manage OpenCuria itself through its MCP server: "
            "workspaces, chats, plugins (skills and MCP servers, including ones "
            "it adds for itself) and scheduled tasks, and send Expo apps it "
            "builds to the user's OpenCuria mobile app. The agent acts as the "
            "workspace owner."
        ),
        servers=(
            McpServerSeed(
                slug="mcp",
                name="OpenCuria MCP",
                transport="builtin",
                startup_timeout_seconds=30,
                request_timeout_seconds=180,
            ),
        ),
    ),
    PluginSeed(
        id=computer_use.PLUGIN_ID,
        slug=computer_use.PLUGIN_SLUG,
        name="Computer Use",
        description=(
            "Operate the workspace desktop with accessibility, screenshots and "
            "native input."
        ),
        servers=(
            McpServerSeed(
                slug=computer_use.SERVER_SLUG,
                name="Computer Use",
                transport="stdio",
                command="opencuria-cua",
                resources=DESKTOP_ON_FIRST_TOOL,
                tool_policy=computer_use.TOOL_POLICY,
                runtime_artifact={
                    "id": computer_use.ARTIFACT_ID,
                    "version": computer_use.VERSION,
                },
                startup_timeout_seconds=120,
                request_timeout_seconds=75,
            ),
        ),
    ),
)

CATALOG_PLUGINS = (
    PluginSeed(
        id=PLAYWRIGHT_PLUGIN_ID,
        slug=PLAYWRIGHT_PLUGIN_SLUG,
        name="Playwright",
        description=(
            "Global browser automation plugin backed by the Playwright MCP "
            "server (headed Chromium). Activate it explicitly per organization "
            "to use it in workspaces."
        ),
        skills=(
            SkillSeed(
                slug="playwright-basics",
                name="Playwright Basics",
                description=(
                    "Drive a browser with the Playwright MCP server: end-to-end "
                    "tests, web inspection, screenshots and form automation."
                ),
                body=(
                    "# Playwright Browser Automation\n"
                    "\n"
                    "Use the Playwright MCP server to drive a headed Chromium "
                    "browser for\n"
                    "browser automation and web inspection.\n"
                    "\n"
                    "- Prefer isolated browser contexts for reproducible runs.\n"
                    "- Take screenshots or snapshots to verify page state before "
                    "acting.\n"
                    "- Keep selectors stable (roles, labels, test ids) instead of "
                    "fragile XPaths.\n"
                    "- Store test artifacts under /workspace/.opencuria/playwright.\n"
                ),
            ),
        ),
        servers=(
            McpServerSeed(
                slug="playwright",
                name="Playwright",
                transport="stdio",
                command="npx",
                args=PLAYWRIGHT_MCP_ARGS,
                resources=DESKTOP_ON_FIRST_TOOL,
                # Shares the workspace input coordinator with Computer Use.
                tool_policy={"exclusive_input": True},
                startup_timeout_seconds=120,
                request_timeout_seconds=60,
            ),
        ),
    ),
    PluginSeed(
        id=NOTION_PLUGIN_ID,
        slug="notion",
        name="Notion",
        description=(
            "Connect Notion through its official MCP server. Activate "
            "explicitly per organization."
        ),
        requirements=(
            RequirementSeed(
                key="notion_oauth",
                credential_service_id=NOTION_OAUTH_SERVICE_ID,
                description="Authorize access to your Notion workspace.",
            ),
        ),
        servers=(
            McpServerSeed(
                slug="notion",
                name="Notion",
                transport="streamable_http",
                url="https://mcp.notion.com/mcp",
                auth_type="oauth",
                oauth_requirement_key="notion_oauth",
                startup_timeout_seconds=30,
                request_timeout_seconds=60,
            ),
        ),
    ),
)


def seed_plugins(using: str) -> None:
    """Rewrite the built-ins and create missing catalog plugins."""
    # Catalog requirements reference the credential catalog.
    seed_credential_services(using)
    for plugin in BUILTIN_PLUGINS:
        PluginCatalogRepository.write(plugin, using=using)
    for plugin in CATALOG_PLUGINS:
        PluginCatalogRepository.create_missing(plugin, using=using)


def seed(
    sender: AppConfig, *, using: str, apps: Apps = installed_apps, **kwargs: Any
) -> None:
    """``post_migrate`` receiver; ``flush`` sends no ``apps`` (global registry)."""
    if apps.all_models[sender.label]:  # Empty once migrated back to zero.
        seed_plugins(using)
