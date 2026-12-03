"""Server-side runtime resolution for effective workspace plugins.

Builds the immutable :class:`WorkspacePluginSnapshot` (effective plugins
only) and renders ``{{credential.KEY}}`` placeholders from the
workspace-attached credentials (personal or org — both already validated
at attach time).

Secrets are decrypted here and never leave the backend process towards
the API: rendered env/headers go only to the workspace-local MCP
transport. No secret values are logged or persisted.
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TypeGuard

import structlog
from cryptography.fernet import InvalidToken

from apps.credentials.domain import WorkspaceScope
from apps.credentials.models import Credential
from apps.credentials.oauth.tokens import oauth_credential_status
from apps.credentials.services.credentials import CredentialSvc
from apps.plugins.bundled import computer_use
from apps.plugins.models import (
    Plugin,
    PluginCredentialRequirement,
    PluginMcpServer,
)
from apps.plugins.repositories.plugins import (
    OrgPluginActivationRepository,
    PluginCredentialRequirementRepository,
    PluginMcpServerRepository,
    PluginRepository,
    PluginSkillRepository,
    WorkspacePluginActivationRepository,
)
from apps.plugins.services.catalog import (
    PLAYWRIGHT_MCP_WINDOWS_ARGS,
    PLAYWRIGHT_PLUGIN_SLUG,
)
from apps.plugins.services.credential_links import usable_credential
from apps.plugins.services.runtime_snapshot import (
    DesktopResourceSnapshot,
    EffectivePluginSnapshot,
    McpServerGuestOverride,
    PluginMcpServerSnapshot,
    PluginRequirementSnapshot,
    PluginResourcesSnapshot,
    PluginSkillSnapshot,
    PreparedPluginRuntime,
    WorkspacePluginSnapshot,
)
from apps.plugins.services.serialization import LoadedComponents
from apps.plugins.services.validation import PLACEHOLDER_RE, placeholder_keys
from common.exceptions import ConflictError
from common.guest_os import WINDOWS
from common.utils import decrypt_value

logger = structlog.get_logger(__name__)


#: Guest OS deviations of seeded global MCP servers, by (plugin, server) slug.
GLOBAL_SERVER_GUEST_OVERRIDES: dict[
    tuple[str, str], dict[str, McpServerGuestOverride]
] = {
    (PLAYWRIGHT_PLUGIN_SLUG, "playwright"): {
        WINDOWS: McpServerGuestOverride(args=tuple(PLAYWRIGHT_MCP_WINDOWS_ARGS))
    },
    (computer_use.PLUGIN_SLUG, computer_use.SERVER_SLUG): {
        WINDOWS: McpServerGuestOverride(
            unavailable="Computer Use is not available for Windows workspaces"
        )
    },
}


class PluginCredentialConfigError(ValueError):
    """Raised when effective plugin credentials are misconfigured.

    Subclasses :class:`ValueError` so the harness run fails with a clear
    ``error`` finish reason through the existing failure path.
    """


def _verify_workspace_org(workspace: object, org_id: uuid.UUID) -> WorkspaceScope:
    """Return the workspace scope, failing closed on an organization mismatch.

    The workspace org is ``workspace.runner.organization_id`` (the backend
    source of truth, loaded by the caller via the repository). A missing
    relation or a mismatch means the caller mixed tenants: refuse instead of
    leaking cross-org plugins or credentials.
    """
    scope = WorkspaceScope.of(workspace)
    if (
        scope is None
        or scope.organization_id is None
        or str(scope.organization_id) != str(org_id)
    ):
        raise PluginCredentialConfigError(
            "Workspace organization mismatch; refusing plugin resolution."
        )
    return scope


def _guest_overrides(
    plugin: Plugin, server: PluginMcpServer
) -> dict[str, McpServerGuestOverride]:
    """Return the guest OS deviations of a seeded built-in MCP server."""
    if plugin.scope != "builtin":
        return {}
    return dict(GLOBAL_SERVER_GUEST_OVERRIDES.get((plugin.slug, server.slug), {}))


def _effective_plugins(scope: WorkspaceScope, org_id: uuid.UUID) -> list[Plugin]:
    """Return the workspace-activated plugins that are effective for its owner."""
    owner_id = scope.owner_id
    visible = [
        plugin
        for plugin in PluginRepository.list_visible(
            scope.organization_id or org_id, owner_id
        )
        if plugin.owner_id is not None or (plugin.enabled and plugin.published)
    ]
    if not visible:
        return []
    org_enabled = OrgPluginActivationRepository.enabled_plugin_ids(org_id)
    ws_enabled = WorkspacePluginActivationRepository.enabled_plugin_ids(scope.id)
    return [
        p
        for p in visible
        if p.id in ws_enabled
        and (p.id in org_enabled or (owner_id and p.owner_id == owner_id))
    ]


def _load_components(
    plugin_ids: list[uuid.UUID],
) -> defaultdict[uuid.UUID, LoadedComponents]:
    """Load skills, servers and requirements once per kind, by plugin."""
    loaded: defaultdict[uuid.UUID, LoadedComponents] = defaultdict(LoadedComponents)
    if not plugin_ids:
        return loaded
    for skill in PluginSkillRepository.list_for_plugins(plugin_ids):
        loaded[skill.plugin_id].skills.append(skill)
    for server in PluginMcpServerRepository.list_for_plugins(plugin_ids):
        loaded[server.plugin_id].mcps.append(server)
    for requirement in PluginCredentialRequirementRepository.list_for_plugins(
        plugin_ids
    ):
        loaded[requirement.plugin_id].reqs.append(requirement)
    return loaded


@dataclass(frozen=True)
class _Credentials:
    """A plugin's usable linked credentials and the marker of their state.

    Servers restart mid-run when the credentials they render change.
    """

    linked: dict[uuid.UUID, Credential]
    service_by_key: dict[str, uuid.UUID]
    marker: str


def _plugin_credentials(
    requirements: list[PluginCredentialRequirement],
    *,
    owner_id: int | None,
    org_id: uuid.UUID,
) -> _Credentials:
    linked: dict[uuid.UUID, Credential] = {}
    for req in requirements:
        if req.credential is not None and usable_credential(
            req.credential,
            service_id=req.credential_service_id,
            owner_id=owner_id,
            org_id=org_id,
        ):
            linked[req.id] = req.credential
    marker = ",".join(
        sorted(
            f"{req.key}:{linked[req.id].id}:{linked[req.id].updated_at}"
            for req in requirements
            if req.id in linked
        )
    )
    return _Credentials(
        linked=linked,
        service_by_key={req.key: req.credential_service_id for req in requirements},
        marker=marker,
    )


def _resources(server: PluginMcpServer) -> PluginResourcesSnapshot:
    desktop = server.resources.get("desktop")
    if desktop is None:
        return PluginResourcesSnapshot(desktop=None)
    activation = desktop.get("activation") if isinstance(desktop, dict) else None
    # Validation stores one of the two policies; anything else starts with
    # the server, the default.
    return PluginResourcesSnapshot(
        desktop=DesktopResourceSnapshot(
            activation="first_tool" if activation == "first_tool" else "server_start"
        )
    )


def _server_snapshot(
    plugin: Plugin, server: PluginMcpServer, credentials: _Credentials
) -> PluginMcpServerSnapshot:
    return PluginMcpServerSnapshot(
        id=server.id,
        name=server.name,
        slug=server.slug,
        transport=server.transport,
        command=server.command or "",
        args=tuple(server.args or []),
        cwd=server.cwd or "/workspace",
        resources=_resources(server),
        env=dict(server.env or {}),
        url=server.url or "",
        headers=dict(server.headers or {}),
        auth_type=server.auth_type,
        oauth_requirement_key=server.oauth_requirement_key,
        oauth_service_id=credentials.service_by_key.get(server.oauth_requirement_key),
        startup_timeout_seconds=server.startup_timeout_seconds,
        request_timeout_seconds=server.request_timeout_seconds,
        tool_policy=dict(server.tool_policy or {}),
        runtime_artifact=dict(server.runtime_artifact or {}),
        guest_overrides=_guest_overrides(plugin, server),
        updated_at=(
            f"{server.updated_at.isoformat() if server.updated_at else ''}"
            f"|{credentials.marker}"
        ),
    )


def _requirement_snapshot(
    req: PluginCredentialRequirement, credentials: _Credentials
) -> PluginRequirementSnapshot:
    linked = credentials.linked.get(req.id)
    return PluginRequirementSnapshot(
        id=req.id,
        key=req.key,
        required=bool(req.required),
        description=req.description or "",
        service_id=req.credential_service_id,
        service_slug=req.credential_service.slug,
        credential_type=req.credential_service.credential_type,
        credential_id=linked.id if linked is not None else None,
    )


def _plugin_snapshot(
    plugin: Plugin, components: LoadedComponents, credentials: _Credentials
) -> EffectivePluginSnapshot:
    return EffectivePluginSnapshot(
        id=plugin.id,
        name=plugin.name,
        slug=plugin.slug,
        description=plugin.description or "",
        organization_id=plugin.organization_id,
        is_global=plugin.scope == "builtin",
        skills=tuple(
            PluginSkillSnapshot(
                id=skill.id,
                name=skill.name,
                slug=skill.slug,
                body=skill.body,
                position=skill.position,
                description=skill.description,
            )
            for skill in components.skills
        ),
        mcp_servers=tuple(
            _server_snapshot(plugin, server, credentials) for server in components.mcps
        ),
        requirements=tuple(
            _requirement_snapshot(req, credentials) for req in components.reqs
        ),
        scope=plugin.scope,
        updated_at=plugin.updated_at.isoformat() if plugin.updated_at else "",
    )


def build_workspace_plugin_snapshot(
    *, workspace: object, org_id: uuid.UUID
) -> WorkspacePluginSnapshot:
    """Return the immutable snapshot of effective plugins for *workspace*.

    Effective = workspace-activated AND either a personal plugin of the
    workspace owner, or a built-in/organization plugin of *org_id* that is
    ``enabled`` + ``published`` AND org-activated. Skills/servers/
    requirements are ordered deterministically (by name / position / key).
    Components are loaded once per kind, not per plugin.
    """
    scope = _verify_workspace_org(workspace, org_id)
    effective = _effective_plugins(scope, org_id)
    loaded = _load_components([plugin.id for plugin in effective])
    snapshots = [
        _plugin_snapshot(
            plugin,
            loaded[plugin.id],
            _plugin_credentials(
                loaded[plugin.id].reqs,
                owner_id=scope.owner_id,
                org_id=org_id,
            ),
        )
        for plugin in effective
    ]
    return WorkspacePluginSnapshot(
        workspace_id=scope.id, organization_id=org_id, plugins=tuple(snapshots)
    )


def _workspace_credentials_by_service(
    scope: WorkspaceScope, *, org_id: uuid.UUID
) -> dict[uuid.UUID, Credential]:
    """Map attached ``service_id -> Credential`` (fail-closed ownership).

    Only credentials owned by ``workspace.created_by`` (personal) or by
    the workspace org (org) with a service visible in this org count.
    Directly attached foreign rows (DB corruption / cross-org M2M leak)
    are ignored, so they surface as missing-required gaps.
    """
    attached = CredentialSvc().list_workspace_credentials(
        scope.id, include_internal=True
    )
    if any(row.service.credential_type == "provider_secret" for row in attached):
        raise ConflictError("Internal provider secrets cannot be used by plugins")
    by_service: dict[uuid.UUID, Credential] = {}
    owner_id = scope.owner_id
    for credential in attached:
        if usable_credential(
            credential,
            service_id=credential.service_id,
            owner_id=owner_id,
            org_id=org_id,
        ):
            by_service.setdefault(credential.service_id, credential)
    return by_service


CredentialFor = Callable[[PluginRequirementSnapshot], Credential | None]


def credential_resolver(
    snapshot: WorkspacePluginSnapshot, *, workspace: object
) -> CredentialFor:
    """Return the lookup of the credential each requirement runs on.

    The credential the plugin names itself wins; otherwise the credential
    of the service attached to the workspace. Both are re-checked here
    with the same ownership rule (fail closed).
    """
    scope = _verify_workspace_org(workspace, snapshot.organization_id)
    org_id = snapshot.organization_id
    owner_id = scope.owner_id
    attached = _workspace_credentials_by_service(scope, org_id=org_id)
    linked_ids = [
        requirement.credential_id
        for plugin in snapshot.plugins
        for requirement in plugin.requirements
        if requirement.credential_id is not None
    ]
    linked = (
        {cred.id: cred for cred in CredentialSvc().list_by_ids(linked_ids)}
        if linked_ids
        else {}
    )

    def credential_for(requirement: PluginRequirementSnapshot) -> Credential | None:
        own = (
            linked.get(requirement.credential_id)
            if requirement.credential_id is not None
            else None
        )
        for candidate in (own, attached.get(requirement.service_id)):
            if usable_credential(
                candidate,
                service_id=requirement.service_id,
                owner_id=owner_id,
                org_id=org_id,
            ):
                return candidate
        return None

    return credential_for


def resolve_plugin_plaintexts(
    plugin: EffectivePluginSnapshot,
    credential_for: CredentialFor,
) -> dict[str, str]:
    """Decrypt requirement key -> plaintext for one effective plugin.

    Raises :class:`PluginCredentialConfigError` when a *required*
    requirement has neither its own nor an attached credential.
    """
    by_key: dict[str, str] = {}
    req_by_key = {req.key: req for req in plugin.requirements}
    for key, req in req_by_key.items():
        credential = credential_for(req)
        if credential is None or credential.service.credential_type == "mcp_oauth":
            if req.required:
                raise PluginCredentialConfigError(
                    f"Plugin '{plugin.slug}' is missing required credential "
                    f"'{key}' (service '{req.service_slug}'); set it in the plugin "
                    "or attach one to the workspace before running."
                )
            continue
        try:
            plaintext = decrypt_value(credential.encrypted_value)
        except (InvalidToken, ValueError):
            raise PluginCredentialConfigError(
                f"Plugin '{plugin.slug}' credential '{key}' cannot be decrypted."
            ) from None
        by_key[key] = plaintext
    return by_key


def render_mapping(
    mapping: dict[str, str],
    plaintexts: dict[str, str],
    requirement_keys: set[str],
    *,
    plugin_slug: str,
    field: str,
) -> dict[str, str]:
    """Render ``{{credential.KEY}}`` placeholders in one mapping.

    Literals are preserved. Unknown keys and referenced-but-missing
    credentials (required or optional) raise
    :class:`PluginCredentialConfigError`. Unreferenced mappings are
    still validated (unknown keys raise) but never injected by the
    caller.
    """
    rendered: dict[str, str] = {}
    for name, raw in mapping.items():
        keys = placeholder_keys(raw)
        for key in keys:
            if key not in requirement_keys:
                raise PluginCredentialConfigError(
                    f"Plugin '{plugin_slug}' {field} entry '{name}' references "
                    f"unknown credential '{key}'."
                )
            if key not in plaintexts:
                raise PluginCredentialConfigError(
                    f"Plugin '{plugin_slug}' {field} entry '{name}' references "
                    f"credential '{key}' which is not attached to the workspace."
                )

        def _replace(match: re.Match[str]) -> str:
            return plaintexts[match.group(1)]

        rendered[name] = PLACEHOLDER_RE.sub(_replace, raw)
    return rendered


def render_server_config(
    plugin: EffectivePluginSnapshot,
    server: PluginMcpServerSnapshot,
    plaintexts: dict[str, str],
) -> tuple[dict[str, str], dict[str, str]]:
    """Render ``(env, headers)`` for one server; validates both mappings.

    The transport layer injects only the mapping it uses (stdio -> env,
    HTTP/SSE -> headers); the unused mapping is still validated so typos
    and missing credentials fail closed at run start.
    """
    oauth_keys = {
        req.key for req in plugin.requirements if req.credential_type == "mcp_oauth"
    }
    if any(
        key in oauth_keys
        for mapping in (server.env or {}, server.headers or {})
        for value in mapping.values()
        for key in placeholder_keys(value)
    ):
        raise PluginCredentialConfigError(
            f"Plugin '{plugin.slug}' OAuth requirements cannot be used as placeholders."
        )
    requirement_keys = {req.key for req in plugin.requirements}
    rendered_env = render_mapping(
        dict(server.env or {}),
        plaintexts,
        requirement_keys,
        plugin_slug=plugin.slug,
        field="env",
    )
    rendered_headers = render_mapping(
        dict(server.headers or {}),
        plaintexts,
        requirement_keys,
        plugin_slug=plugin.slug,
        field="headers",
    )
    return rendered_env, rendered_headers


def _connected_oauth(credential: Credential | None, url: str) -> TypeGuard[Credential]:
    """Whether *credential* is a connected MCP OAuth grant for *url*."""
    if credential is None or credential.service.credential_type != "mcp_oauth":
        return False
    return (
        credential.oauth_server_url == url
        and credential.service.oauth_server_url == url
        and oauth_credential_status(credential).connected
    )


def resolve_runtime_oauth_credentials(
    snapshot: WorkspacePluginSnapshot,
    *,
    workspace: object,
    credential_for: CredentialFor | None = None,
) -> dict[uuid.UUID, uuid.UUID]:
    """Resolve only matching OAuth credential row IDs; no token refresh here."""
    credential_for = credential_for or credential_resolver(
        snapshot, workspace=workspace
    )
    resolved: dict[uuid.UUID, uuid.UUID] = {}
    for plugin in snapshot.plugins:
        plugin_oauth_requirements = {
            requirement.key: requirement
            for requirement in plugin.requirements
            if requirement.credential_type == "mcp_oauth" and requirement.required
        }
        connected_keys: set[str] = set()
        for server in plugin.mcp_servers:
            if server.auth_type != "oauth":
                continue
            requirement = next(
                (
                    item
                    for item in plugin.requirements
                    if item.key == server.oauth_requirement_key
                ),
                None,
            )
            credential = credential_for(requirement) if requirement else None
            if _connected_oauth(credential, server.url):
                resolved[server.id] = credential.id
                connected_keys.add(server.oauth_requirement_key)
        for key, requirement in plugin_oauth_requirements.items():
            if key not in connected_keys:
                raise PluginCredentialConfigError(
                    f"Plugin '{plugin.slug}' requires connected OAuth credential "
                    f"'{key}' (service '{requirement.service_slug}'); connect or "
                    "reconnect it before running."
                )
    return resolved


def resolve_runtime_credentials(
    snapshot: WorkspacePluginSnapshot,
    *,
    workspace: object,
    credential_for: CredentialFor | None = None,
) -> dict[uuid.UUID, dict[str, str]]:
    """Decrypt credentials for all effective plugins.

    Returns ``plugin_id -> {requirement key: plaintext}``. Raises
    :class:`PluginCredentialConfigError` on the first gap so the run
    fails before any provider call. Credentials for non-effective or
    foreign services are ignored.
    """
    credential_for = credential_for or credential_resolver(
        snapshot, workspace=workspace
    )

    def ordinary(requirement: PluginRequirementSnapshot) -> Credential | None:
        credential = credential_for(requirement)
        if credential is None or credential.service.credential_type == "mcp_oauth":
            return None
        return credential

    resolved: dict[uuid.UUID, dict[str, str]] = {}
    for plugin in snapshot.plugins:
        # OAuth tokens are scoped and injected by the MCP transport only;
        # never decrypt them into plugin placeholder maps.
        oauth_keys = {
            server.oauth_requirement_key
            for server in plugin.mcp_servers
            if server.auth_type == "oauth"
        }
        ordinary_requirements = tuple(
            req
            for req in plugin.requirements
            if req.key not in oauth_keys and req.credential_type != "mcp_oauth"
        )
        resolved[plugin.id] = resolve_plugin_plaintexts(
            replace(plugin, requirements=ordinary_requirements), ordinary
        )
    logger.info(
        "plugin_runtime_credentials_resolved",
        workspace_id=str(snapshot.workspace_id),
        plugins=len(snapshot.plugins),
    )
    return resolved


def prepare_workspace_runtime(
    *, workspace: object, org_id: uuid.UUID
) -> PreparedPluginRuntime:
    """Build the effective snapshot and resolve its credentials exactly once.

    Credential gaps raise :class:`PluginCredentialConfigError` here, before
    any provider call. Always returns a :class:`PreparedPluginRuntime`
    (possibly empty), so MCP setup reuses the snapshot and decrypted
    requirement map without another ORM/decrypt round.
    """
    snapshot = build_workspace_plugin_snapshot(workspace=workspace, org_id=org_id)
    if not snapshot.plugins:
        return PreparedPluginRuntime(snapshot=snapshot)
    credential_for = credential_resolver(snapshot, workspace=workspace)
    return PreparedPluginRuntime(
        snapshot=snapshot,
        plaintexts=resolve_runtime_credentials(
            snapshot, workspace=workspace, credential_for=credential_for
        ),
        oauth_credentials=resolve_runtime_oauth_credentials(
            snapshot, workspace=workspace, credential_for=credential_for
        ),
    )


def workspace_plugin_fingerprint(*, workspace_id: uuid.UUID) -> str:
    """Cheap change marker for a workspace's selected plugins and their content.

    Running agents compare it between steps to pick up plugins that were
    enabled, disabled or edited mid-run without rebuilding the snapshot.
    """
    return WorkspacePluginActivationRepository.selection_fingerprint(workspace_id)
