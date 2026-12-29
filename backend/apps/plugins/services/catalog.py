"""Core plugins and catalog integrations, seeded after every ``migrate``.

- Core plugins (Computer Use, Apps) are capabilities every workspace has
  unless its organization opts out. They are defined here.
- Catalog integrations are curated by OpenCuria and released by organization
  admins. OpenCuria Control is defined here; the others come from the MCP
  Registry and from Git repositories: :data:`CATALOG` names each registry
  entry and its pinned version plus what the registry does not know (the
  vendor's skills at a pinned commit, a setup script, the category);
  a vendor's hosted server that is not in the registry is described here
  in the registry's ``server.json`` form instead (``in_registry=False``);
  :data:`~apps.plugins.services.catalog_skills.SKILL_PLUGINS` are made of
  skills only. ``bundled/catalog.lock.json`` (written by ``manage.py
  sync_mcp_catalog``) holds the entries, icons and vendored skill files.

Seeding rewrites every shipped definition from the code and lock file. It
keeps only the staff switches of catalog plugins (``enabled``,
``published``) and never releases a catalog plugin for an organization.
Catalog integrations whose remote signs in with OAuth get a global MCP OAuth
credential service for that URL.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from functools import cache

import structlog
from django.apps import AppConfig
from django.apps import apps as installed_apps
from django.apps.registry import Apps
from django.utils.text import slugify

from apps.credentials.services.catalog import (
    ensure_mcp_oauth_service,
    seed_credential_services,
)
from apps.plugins.bundled import ICONS_DIR, computer_use, control
from apps.plugins.bundled import apps as bundled_apps
from apps.plugins.models import JsonObject, PluginOrigin
from apps.plugins.repositories.catalog import (
    IconSeed,
    McpServerSeed,
    PluginCatalogRepository,
    PluginSeed,
    RequirementSeed,
    SkillSeed,
)
from apps.plugins.services.catalog_lock import (
    CatalogLockError,
    LockedServer,
    LockedSkillSource,
    read_catalog_lock,
)
from apps.plugins.services.catalog_skills import (
    SENTRY_SKILLS,
    SKILL_PLUGINS,
    CatalogSetup,
    GitSkills,
    SkillsPlugin,
    vendored_skills,
)
from apps.plugins.services.icons import SVG, icon_from_bytes
from apps.plugins.services.registry_servers import (
    RegistryEntryError,
    TransportChoice,
    choose_transport,
    parse_server,
)
from apps.plugins.services.runtime_snapshot import McpServerGuestOverride
from common.guest_os import WINDOWS
from common.workspace_browser import CDP_PORT

log = structlog.get_logger(__name__)

#: The workspace desktop starts when the agent first calls one of the tools.
DESKTOP_ON_FIRST_TOOL: JsonObject = {"desktop": {"activation": "first_tool"}}
#: Namespace of the ids of catalog plugins without a fixed id.
CATALOG_NAMESPACE = uuid.UUID("d6e6f1b2-3c1a-4f5e-9a7b-2f4c8e1d0a93")


@dataclass(frozen=True)
class CatalogEntry:
    """An allowlisted MCP Registry server and what the registry does not know.

    Everything else (description, links, transport, icon) comes from the
    registry entry of the pinned version. A vendor's hosted server that is
    not in the registry (``in_registry=False``) is named in the registry's
    reverse-DNS form of the vendor's domain; its ``server.json`` comes from
    :meth:`server_document` (title, description, ``remote_url`` and
    ``website_url``) and ``version`` is the revision of that document.
    """

    registry_name: str
    version: str
    #: Display name when the registry entry has no title.
    title: str = ""
    #: Replaces a description that does not say what the integration does.
    description: str = ""
    #: Fixed id of an integration seeded before the registry (keeps releases).
    plugin_id: uuid.UUID | None = None
    #: Bundled icon file (in ``bundled/icons``) overriding the fallback chain.
    icon: str = ""
    #: Simple Icons slug when it differs from the title.
    simple_icon: str = ""
    #: The remote to use when the entry offers several (the only one when
    #: the server is not in the registry).
    remote_url: str = ""
    #: False for a vendor's hosted server the MCP Registry does not list.
    in_registry: bool = True
    #: The vendor's page about the server (only when not in the registry).
    website_url: str = ""
    #: Arguments appended to the package command (Linux guests).
    args: tuple[str, ...] = ()
    #: Arguments appended on Windows guests instead of ``args``.
    windows_args: tuple[str, ...] | None = None
    resources: JsonObject = field(default_factory=JsonObject)
    tool_policy: JsonObject = field(default_factory=JsonObject)
    skills: tuple[SkillSeed, ...] = ()
    #: The vendor's skills, vendored from Git at a pinned commit.
    skills_from: tuple[GitSkills, ...] = ()
    setup: CatalogSetup | None = None
    #: Section of the plugin lists.
    category: str = ""
    startup_timeout_seconds: int = 60
    request_timeout_seconds: int = 600

    @property
    def id(self) -> uuid.UUID:
        """The plugin id: fixed, or derived from the registry name."""
        return self.plugin_id or uuid.uuid5(CATALOG_NAMESPACE, self.registry_name)

    def server_document(self) -> JsonObject:
        """Return the ``server.json`` of a server that is not in the registry.

        Raises:
            CatalogLockError: For a registry entry (its document is fetched).
        """
        if self.in_registry:
            raise CatalogLockError(f"{self.registry_name} comes from the registry")
        return {
            "name": self.registry_name,
            "title": self.title,
            "description": self.description,
            "version": self.version,
            "websiteUrl": self.website_url,
            "remotes": [{"type": "streamable-http", "url": self.remote_url}],
        }


PLAYWRIGHT_PLUGIN_ID = uuid.UUID("b1a7c2e4-9f3d-4a5b-8c6d-7e8f9a0b1c2d")
NOTION_PLUGIN_ID = uuid.UUID("1d672e4d-0bf0-4db9-8e71-7d98a82b2b17")
_PLAYWRIGHT_OUTPUT = ("--output-dir", "/workspace/.opencuria/playwright")

#: The MCP Registry servers offered as integrations, pinned to one version.
CATALOG = (
    CatalogEntry(
        "com.notion/mcp",
        "1.2.0",
        title="Notion",
        plugin_id=NOTION_PLUGIN_ID,
        remote_url="https://mcp.notion.com/mcp",
        category="productivity",
        startup_timeout_seconds=30,
        request_timeout_seconds=60,
    ),
    CatalogEntry(
        "io.github.microsoft/playwright-mcp",
        "0.0.86",
        title="Playwright",
        description=(
            "Drive the workspace browser on the desktop: end-to-end tests, "
            "web inspection, screenshots and forms."
        ),
        plugin_id=PLAYWRIGHT_PLUGIN_ID,
        # Linux guests attach to the workspace's shared Chrome (started on
        # demand, see ``shared_browser``), so the user, Computer Use and
        # Playwright share one visible browser and its logins; detaching
        # leaves it open. Display bindings come from the runner.
        args=("--cdp-endpoint", f"http://127.0.0.1:{CDP_PORT}", *_PLAYWRIGHT_OUTPUT),
        # Windows guests drive an isolated Microsoft Edge.
        windows_args=("--isolated", "--browser", "msedge", *_PLAYWRIGHT_OUTPUT),
        resources=DESKTOP_ON_FIRST_TOOL,
        # Shares the workspace input coordinator with Computer Use.
        tool_policy={"exclusive_input": True, "shared_browser": True},
        category="testing",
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
                    "The Playwright MCP server drives the workspace browser the "
                    "user sees on\n"
                    "the desktop; it keeps its logins across chats.\n"
                    "\n"
                    "- Sign in with browser_login when a website login is "
                    "stored; never type\n"
                    "  or read back passwords.\n"
                    "- For isolated, reproducible end-to-end runs use the "
                    "Playwright test\n"
                    "  runner (npx playwright test), which starts its own "
                    "browser.\n"
                    "- Take screenshots or snapshots to verify page state before "
                    "acting.\n"
                    "- Keep selectors stable (roles, labels, test ids) instead of "
                    "fragile XPaths.\n"
                    "- Store test artifacts under /workspace/.opencuria/playwright.\n"
                ),
            ),
        ),
        startup_timeout_seconds=120,
        request_timeout_seconds=60,
    ),
    CatalogEntry(
        "app.linear/linear",
        "1.0.2",
        remote_url="https://mcp.linear.app/mcp",
        category="productivity",
        startup_timeout_seconds=30,
        request_timeout_seconds=60,
    ),
    CatalogEntry(
        "io.github.getsentry/sentry-mcp",
        "4.8.0",
        remote_url="https://mcp.sentry.dev/mcp",
        skills_from=(SENTRY_SKILLS,),
        category="monitoring",
        startup_timeout_seconds=30,
        request_timeout_seconds=60,
    ),
    # Higgsfield hosts its server only (https://higgsfield.ai/mcp). Its
    # skills (higgsfield-ai/skills) drive the higgsfield CLI with a second,
    # loopback browser login instead of these tools, so none ship here.
    CatalogEntry(
        "ai.higgsfield/mcp",
        "1.0.0",
        title="Higgsfield",
        description=(
            "Generate and edit images and videos with 30+ AI models, "
            "paid with your Higgsfield credits."
        ),
        remote_url="https://mcp.higgsfield.ai/mcp",
        in_registry=False,
        website_url="https://higgsfield.ai/mcp",
        category="design",
        startup_timeout_seconds=30,
    ),
)

#: Core capabilities: on in every workspace unless the organization opts out.
CORE_PLUGINS = (
    PluginSeed(
        id=computer_use.PLUGIN_ID,
        slug=computer_use.PLUGIN_SLUG,
        name="Computer Use",
        description=(
            "Operate the workspace desktop with accessibility, screenshots and "
            "native input."
        ),
        origin=PluginOrigin.CORE.value,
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
    PluginSeed(
        id=bundled_apps.PLUGIN_ID,
        slug=bundled_apps.PLUGIN_SLUG,
        name="Apps",
        description=(
            "Send Expo apps the agent builds to the user's OpenCuria mobile app."
        ),
        origin=PluginOrigin.CORE.value,
        servers=(
            McpServerSeed(
                slug=bundled_apps.SERVER_SLUG,
                name="Apps",
                transport="builtin",
                tool_policy={"exposed_tools": list(bundled_apps.TOOLS)},
                startup_timeout_seconds=30,
                request_timeout_seconds=180,
            ),
        ),
    ),
)

_CONTROL_ICON = "opencuria.svg"


def _control_seed() -> PluginSeed:
    """OpenCuria Control: a powerful catalog integration admins release."""
    return PluginSeed(
        id=control.PLUGIN_ID,
        slug=control.PLUGIN_SLUG,
        name="OpenCuria Control",
        description=(
            "Lets the agent manage OpenCuria itself: workspaces, chats, plugins "
            "(skills and MCP servers, including ones it adds for itself) and "
            "scheduled tasks. The agent acts as the member who started the run."
        ),
        icon=_bundled_icon(_CONTROL_ICON),
        category="development",
        servers=(
            McpServerSeed(
                slug=control.SERVER_SLUG,
                name="OpenCuria MCP",
                transport="builtin",
                # Apps is its own (core) plugin; an opt-out must hold.
                tool_policy={"hidden_tools": list(bundled_apps.TOOLS)},
                startup_timeout_seconds=30,
                request_timeout_seconds=180,
            ),
        ),
    )


def _bundled_icon(file: str) -> IconSeed | None:
    """Return a sanitized icon checked into ``bundled/icons``."""
    try:
        data = (ICONS_DIR / file).read_bytes()
    except OSError:
        log.warning("plugin_bundled_icon_missing", file=file)
        return None
    content_type = SVG if file.endswith(".svg") else "image/png"
    icon = icon_from_bytes(data, content_type, source="bundled")
    return IconSeed(sha256=icon.sha256, content_type=icon.content_type, data=icon.data)


def catalog_slug(entry: CatalogEntry, title: str) -> str:
    """Return the plugin slug of a catalog entry (from its display title)."""
    return slugify(title) or slugify(entry.registry_name.replace("/", "-"))


@dataclass(frozen=True)
class ResolvedEntry:
    """A catalog entry with its locked registry data and chosen transport."""

    entry: CatalogEntry
    locked: LockedServer
    title: str
    slug: str
    choice: TransportChoice

    @property
    def description(self) -> str:
        """The override, else the registry description."""
        return self.entry.description or parse_server(self.locked.server).description


def resolve_entry(entry: CatalogEntry, locked: LockedServer) -> ResolvedEntry:
    """Match a lock entry to its allowlist entry and choose how it runs.

    Raises:
        CatalogLockError: When the lock holds another version or document,
            or the entry needs values the user would have to give.
    """
    if locked.version != entry.version:
        raise CatalogLockError(
            f"{entry.registry_name} is locked at {locked.version}, "
            f"not {entry.version}; run sync_mcp_catalog"
        )
    if not entry.in_registry and locked.server != entry.server_document():
        raise CatalogLockError(
            f"{entry.registry_name} changed since it was locked; run sync_mcp_catalog"
        )
    try:
        server = parse_server(locked.server)
        choice = choose_transport(server, remote_url=entry.remote_url)
    except RegistryEntryError as exc:
        raise CatalogLockError(str(exc)) from None
    if choice.secrets():
        names = ", ".join(item.name for item in choice.secrets())
        raise CatalogLockError(
            f"{entry.registry_name} needs values the catalog cannot ship: {names}"
        )
    title = entry.title or server.display_title
    return ResolvedEntry(entry, locked, title, catalog_slug(entry, title), choice)


def _catalog_seed(
    resolved: ResolvedEntry,
    *,
    using: str,
    skills: dict[str, LockedSkillSource] | None = None,
) -> PluginSeed:
    entry, choice, title, slug = (
        resolved.entry,
        resolved.choice,
        resolved.title,
        resolved.slug,
    )
    server = parse_server(resolved.locked.server)
    requirements: tuple[RequirementSeed, ...] = ()
    auth_type, requirement_key = "none", ""
    if resolved.locked.auth == "oauth" and choice.transport != "stdio":
        auth_type, requirement_key = "oauth", f"{slug.replace('-', '_')}_oauth"
        requirements = (
            RequirementSeed(
                key=requirement_key,
                credential_service_id=ensure_mcp_oauth_service(
                    title=title, slug=slug, oauth_server_url=choice.url, using=using
                ),
                description=f"Authorize access to your {title} account.",
            ),
        )
    literal = choice.literal_inputs()
    icon = resolved.locked.icon
    setup = entry.setup or CatalogSetup()
    return PluginSeed(
        id=entry.id,
        slug=slug,
        name=title,
        description=resolved.description,
        # Plugins name only registry entries as their source.
        registry_name=entry.registry_name if entry.in_registry else "",
        registry_version=entry.version if entry.in_registry else "",
        website_url=server.website_url,
        repository_url=server.repository_url,
        icon=(
            IconSeed(
                sha256=icon.sha256, content_type=icon.content_type, data=icon.read()
            )
            if icon is not None
            else None
        ),
        skills=(
            *entry.skills,
            *vendored_skills(
                entry.skills_from, skills or {}, first_position=len(entry.skills)
            ),
        ),
        requirements=requirements,
        category=entry.category,
        setup_script_linux=setup.linux,
        setup_script_windows=setup.windows,
        setup_timeout_seconds=setup.timeout_seconds,
        servers=(
            McpServerSeed(
                slug=slug,
                name=title,
                transport=choice.transport,
                command=choice.command,
                args=[*choice.args, *entry.args],
                env=literal if choice.transport == "stdio" else {},
                url=choice.url,
                headers=literal if choice.transport != "stdio" else {},
                auth_type=auth_type,
                oauth_requirement_key=requirement_key,
                resources=dict(entry.resources),
                tool_policy=dict(entry.tool_policy),
                startup_timeout_seconds=entry.startup_timeout_seconds,
                request_timeout_seconds=entry.request_timeout_seconds,
            ),
        ),
    )


def _resolved_catalog() -> list[ResolvedEntry]:
    """Return the allowlist with its lock entries; broken ones are logged, skipped."""
    try:
        lock = read_catalog_lock().servers
    except CatalogLockError:
        log.exception("plugin_catalog_lock_unreadable", secret_safe=True)
        return []
    resolved: list[ResolvedEntry] = []
    for entry in CATALOG:
        locked = lock.get(entry.registry_name)
        try:
            if locked is None:
                raise CatalogLockError(f"{entry.registry_name} is not in the lock")
            resolved.append(resolve_entry(entry, locked))
        except CatalogLockError:
            log.exception("plugin_catalog_entry_skipped", secret_safe=True)
    return resolved


@cache
def guest_overrides() -> dict[tuple[str, str], dict[str, McpServerGuestOverride]]:
    """Guest OS deviations of shipped MCP servers, by (plugin, server) slug."""
    overrides: dict[tuple[str, str], dict[str, McpServerGuestOverride]] = {
        (computer_use.PLUGIN_SLUG, computer_use.SERVER_SLUG): {
            WINDOWS: McpServerGuestOverride(
                unavailable="Computer Use is not available for Windows workspaces"
            )
        }
    }
    for resolved in _resolved_catalog():
        windows = resolved.entry.windows_args
        if windows is not None:
            overrides[(resolved.slug, resolved.slug)] = {
                WINDOWS: McpServerGuestOverride(args=(*resolved.choice.args, *windows))
            }
    return overrides


def seed_plugins(using: str) -> None:
    """Rewrite the core plugins and the catalog from the code and lock file."""
    # OAuth requirements reference the credential catalog.
    seed_credential_services(using)
    for plugin in CORE_PLUGINS:
        PluginCatalogRepository.write(plugin, using=using)
    PluginCatalogRepository.write(_control_seed(), using=using)
    try:
        skills = read_catalog_lock().skills
    except CatalogLockError:
        log.exception("plugin_catalog_lock_unreadable", secret_safe=True)
        skills = {}
    for resolved in _resolved_catalog():
        try:
            seed = _catalog_seed(resolved, using=using, skills=skills)
        except CatalogLockError:
            log.exception("plugin_catalog_entry_skipped", secret_safe=True)
            continue
        PluginCatalogRepository.write(seed, using=using)
    for plugin in SKILL_PLUGINS:
        try:
            seed = skills_plugin_seed(plugin, skills)
        except CatalogLockError:
            log.exception("plugin_catalog_entry_skipped", secret_safe=True)
            continue
        PluginCatalogRepository.write(seed, using=using)


def skills_plugin_seed(
    plugin: SkillsPlugin, skills: dict[str, LockedSkillSource]
) -> PluginSeed:
    """Return the seed of a skills-only catalog plugin.

    Raises:
        CatalogLockError: When its skills are not vendored as locked.
    """
    setup = plugin.setup or CatalogSetup()
    return PluginSeed(
        id=plugin.id,
        slug=plugin.slug,
        name=plugin.title,
        description=plugin.description,
        servers=(),
        skills=vendored_skills(plugin.skills, skills),
        icon=_bundled_icon(plugin.icon) if plugin.icon else None,
        website_url=plugin.website_url,
        repository_url=plugin.repository_url,
        category=plugin.category,
        setup_script_linux=setup.linux,
        setup_script_windows=setup.windows,
        setup_timeout_seconds=setup.timeout_seconds,
    )


def seed(
    sender: AppConfig, *, using: str, apps: Apps = installed_apps, **_signal: object
) -> None:
    """``post_migrate`` receiver; ``flush`` sends no ``apps`` (global registry)."""
    if apps.all_models[sender.label]:  # Empty once migrated back to zero.
        seed_plugins(using)
