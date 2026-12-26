"""Resolve model-supplied references (ID or name) to the caller's objects.

Models refer to things the way users do, by name. Every resolver accepts an
ID or an exact (case-insensitive) name, is scoped to the caller's
organization and ownership (workspaces: also those shared with them), and
fails with a message that lists the closest matches and the tool that lists
all candidates. The :class:`Listed` kinds let callers search every
organization of a user. All functions are synchronous; call them from
``sync_to_async`` blocks.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from typing import Any, Generic, TypeVar

from apps.credentials.models import Credential
from apps.credentials.services.credentials import CredentialSvc
from apps.plugins.models import PluginSkill
from apps.plugins.schemas import PluginPayload
from apps.plugins.services.plugins import PluginService
from apps.plugins.services.skills import PluginSkillService
from apps.runners.services.composition import get_runner_service
from apps.runners.services.domains.workspace_access import workspace_access_of
from apps.runners.services.workspace_reads import WorkspaceReadService
from apps.scheduled_tasks.models import ScheduledTask
from apps.scheduled_tasks.services.tasks import ScheduledTaskService
from common.user_labels import owner_label
from common.workspace_sharing import WorkspaceAccess

from .context import ToolContext
from .errors import ToolError

T = TypeVar("T")

#: Workspace states that no longer exist for the user.
GONE_WORKSPACE_STATUSES = frozenset({"deleted", "removed"})


@dataclass(frozen=True)
class WorkspaceLabel:
    """A workspace as chats name it."""

    id: uuid.UUID
    name: str


@dataclass(frozen=True)
class VisibleWorkspace(WorkspaceLabel):
    """A workspace of the caller or shared with them, as the tools read it.

    Other apps never import the runners models, so :func:`list_workspaces`
    copies the columns the tools read from the runner service's record.
    """

    status: str
    active_operation: str | None
    agent_running: bool
    needs_intervention: bool
    last_activity_at: datetime | None
    created_at: datetime
    #: What the caller may do in it; each level includes the ones before.
    access: WorkspaceAccess
    #: How far its owner shares it with the organization's members.
    sharing: str
    #: The owner's display name (never an email).
    owner: str
    #: The runner record, for services that read it themselves.
    record: object = field(repr=False, compare=False)
    #: Runner presence and image name (``WorkspaceReadService.summary``).
    summary: Callable[[], dict[str, Any]] = field(repr=False, compare=False)


@dataclass(frozen=True)
class Match(Generic[T]):
    """How :func:`pick` identifies candidates of one kind: by ID and by names."""

    kind: str
    #: The tool that lists every candidate, named in "not found" errors.
    list_tool: str
    id_of: Callable[[T], object]
    names_of: Callable[[T], Iterable[str | None]]
    #: Where a candidate lives (its organization), named in error messages.
    where: Callable[[T], str] | None = None

    def matching(self, candidates: list[T], needle: str) -> list[T]:
        """Return the candidates whose ID, or else an exact name, is *needle*."""
        wanted_id = parse_uuid(needle)
        if wanted_id is not None:
            return [
                item for item in candidates if str(self.id_of(item)) == str(wanted_id)
            ]
        folded = needle.casefold()
        return [item for item in candidates if folded in self._folded_names(item)]

    def similar(self, candidates: list[T], needle: str) -> list[T]:
        """Return the candidates with a name containing *needle*."""
        folded = needle.casefold()
        return [
            item
            for item in candidates
            if any(folded in name for name in self._folded_names(item))
        ]

    def label(self, item: T) -> str:
        """Return ``'name' (id)`` (and where it lives) for error messages."""
        name = next((str(n) for n in self.names_of(item) if n), "")
        label = f"'{name}' ({self.id_of(item)})"
        return label if self.where is None else f"{label} in '{self.where(item)}'"

    def _folded_names(self, item: T) -> list[str]:
        return [str(name).casefold() for name in self.names_of(item) if name]


@dataclass(frozen=True)
class Listed(Generic[T]):
    """A kind of object the caller names, and how to list it in one organization."""

    match: Match[T]
    candidates: Callable[[ToolContext], list[T]]


def parse_uuid(value: str) -> uuid.UUID | None:
    """Return *value* as UUID, or ``None`` when it is not one."""
    try:
        return uuid.UUID(str(value).strip())
    except (TypeError, ValueError):
        return None


def chat_id(ref: str) -> uuid.UUID:
    """Return a chat reference as chat ID; chats have IDs only.

    Raises:
        ToolError: When *ref* is no UUID.
    """
    session_id = parse_uuid(ref)
    if session_id is None:
        raise ToolError(
            f"'{ref}' is not a chat ID. Chat IDs are UUIDs; find them with chat_list."
        )
    return session_id


def chat_not_found(session_id: uuid.UUID) -> ToolError:
    """Return the error for a chat the caller cannot reach (or that is gone)."""
    return ToolError(f"Chat {session_id} not found. Find chats with chat_list.")


def pick(items: Iterable[T], ref: str, match: Match[T]) -> T:
    """Return the single item whose ID or name matches *ref*.

    Raises:
        ToolError: When nothing or more than one item matches.
    """
    kind = match.kind
    candidates = list(items)
    needle = str(ref or "").strip()
    if not needle:
        raise ToolError(f"A {kind} reference is required (ID or name).")
    matches = match.matching(candidates, needle)
    if len(matches) == 1:
        return matches[0]
    if matches:
        listed = ", ".join(match.label(item) for item in matches[:10])
        raise ToolError(
            f"{len(matches)} {kind}s match '{needle}': {listed}. "
            f"Pass the {kind} ID instead."
        )
    similar = match.similar(candidates, needle)
    shown = similar or candidates
    if not shown:
        raise ToolError(f"No {kind} '{needle}' found; there are no {kind}s yet.")
    listed = ", ".join(match.label(item) for item in shown[:8])
    prefix = "Did you mean" if similar else "Available"
    raise ToolError(
        f"No {kind} '{needle}' found. {prefix}: {listed}. "
        f"Call {match.list_tool} to see all {kind}s."
    )


# ---------------------------------------------------------------------------
# Domain resolvers
# ---------------------------------------------------------------------------

_WORKSPACE = Match[VisibleWorkspace](
    kind="workspace",
    list_tool="workspace_list",
    id_of=lambda w: w.id,
    names_of=lambda w: [w.name],
)
_SKILL = Match[PluginSkill](
    kind="skill",
    list_tool="plugin_list",
    id_of=lambda s: s.id,
    names_of=lambda s: [s.name, s.slug],
)
_PLUGIN = Match[PluginPayload](
    kind="plugin",
    list_tool="plugin_list",
    id_of=lambda p: p["id"],
    names_of=lambda p: [p["name"], p["slug"]],
)
_CREDENTIAL = Match[Credential](
    kind="credential",
    list_tool="workspace_options",
    id_of=lambda c: c.id,
    names_of=lambda c: [c.name],
)
_SCHEDULED_TASK = Match[ScheduledTask](
    kind="scheduled task",
    list_tool="scheduled_task_list",
    id_of=lambda t: t.id,
    names_of=lambda t: [t.name],
)


#: How tool errors name an access level.
_ACCESS_NAMES = {
    WorkspaceAccess.PREVIEWS: "previews",
    WorkspaceAccess.USE: "use (chats, Git, desktop, terminal and files)",
    WorkspaceAccess.MANAGE: "management (start, stop, edit and delete)",
    WorkspaceAccess.OWNER: "its owner",
}


def list_workspaces(ctx: ToolContext) -> list[VisibleWorkspace]:
    """Return the caller's existing workspaces and those shared with them.

    Newest first, in the organization.
    """
    reads = WorkspaceReadService()
    return [
        VisibleWorkspace(
            id=workspace.id,
            name=workspace.name,
            status=str(workspace.status),
            active_operation=workspace.active_operation or None,
            agent_running=bool(getattr(workspace, "has_active_harness_session", False)),
            needs_intervention=workspace.intervention_required,
            last_activity_at=workspace.last_activity_at,
            created_at=workspace.created_at,
            access=access,
            sharing=workspace.sharing,
            owner=owner_label(workspace.created_by),
            record=workspace,
            summary=partial(reads.summary, workspace),
        )
        for workspace in get_runner_service().runner_lifecycle.list_workspaces(
            organization_id=ctx.organization_id, visible_to=ctx.user
        )
        if str(workspace.status) not in GONE_WORKSPACE_STATUSES
        and (access := workspace_access_of(workspace, ctx.user.id)) is not None
    ]


def workspace(
    ctx: ToolContext, ref: str, *, access: WorkspaceAccess
) -> VisibleWorkspace:
    """Resolve a workspace the caller may reach with *access* by ID or name.

    Raises:
        ToolError: When no workspace matches, or its owner shares it with the
            caller for less than *access*.
    """
    found = pick(list_workspaces(ctx), ref, _WORKSPACE)
    if not found.access.allows(access):
        raise ToolError(
            f"Workspace '{found.name}' belongs to {found.owner}, who shares it "
            f"with you for {_ACCESS_NAMES[found.access]} only; this needs "
            f"{_ACCESS_NAMES[access]}."
        )
    return found


def list_skills(ctx: ToolContext) -> list[PluginSkill]:
    """Return the plugin skills the caller can select (plugin loaded)."""
    return PluginSkillService().list_usable(
        user_id=ctx.user.id, organization_id=ctx.organization_id
    )


def skill_ids(ctx: ToolContext, refs: list[str] | None) -> list[str]:
    """Resolve skill references (ID or name) to ID strings, preserving order."""
    if not refs:
        return []
    usable = list_skills(ctx)
    resolved: list[str] = []
    for ref in refs:
        found = str(pick(usable, ref, _SKILL).id)
        if found not in resolved:
            resolved.append(found)
    return resolved


def skill_names(ctx: ToolContext, ids: Iterable[object] | None) -> dict[str, str]:
    """Map stored skill IDs to names, in order; skills deleted since are skipped."""
    wanted = [str(value) for value in ids or []]
    if not wanted:
        return {}
    by_id = {str(s.id): s.name for s in list_skills(ctx)}
    return {value: by_id[value] for value in wanted if value in by_id}


def _visible_plugins(ctx: ToolContext) -> list[PluginPayload]:
    """Return the plugins the caller sees (members: personal and released)."""
    return PluginService().list_visible(
        org_id=ctx.organization_id, user=ctx.user, admin=ctx.is_admin
    )


def plugin(ctx: ToolContext, ref: str) -> PluginPayload:
    """Resolve a visible plugin by ID, slug or name (serialized dict).

    Members only resolve their personal plugins and plugins released for
    the organization.
    """
    return pick(_visible_plugins(ctx), ref, _PLUGIN)


def plugin_ids(ctx: ToolContext, refs: list[str]) -> list[uuid.UUID]:
    """Resolve plugin references to IDs, preserving order."""
    visible = _visible_plugins(ctx)
    resolved: list[uuid.UUID] = []
    for ref in refs:
        found = pick(visible, ref, _PLUGIN)["id"]
        if found not in resolved:
            resolved.append(found)
    return resolved


def list_credentials(ctx: ToolContext) -> list[Credential]:
    """Return attachable credentials, excluding control-plane secrets."""
    return [
        credential
        for credential in CredentialSvc().list_credentials(
            ctx.user, ctx.organization_id
        )
        if credential.service.credential_type != "provider_secret"
    ]


def credential(ctx: ToolContext, ref: str) -> Credential:
    """Resolve an attachable credential by ID or name."""
    return pick(list_credentials(ctx), ref, _CREDENTIAL)


def credential_ids(ctx: ToolContext, refs: list[str]) -> list[uuid.UUID]:
    """Resolve credential references (ID or name) to IDs, preserving order."""
    available = list_credentials(ctx)
    resolved: list[uuid.UUID] = []
    for ref in refs:
        found = pick(available, ref, _CREDENTIAL).id
        if found not in resolved:
            resolved.append(found)
    return resolved


def _scheduled_tasks(ctx: ToolContext) -> list[ScheduledTask]:
    return ScheduledTaskService().list(
        organization_id=ctx.organization_id, owner_id=ctx.user.id
    )


def scheduled_task(ctx: ToolContext, ref: str) -> ScheduledTask:
    """Resolve one of the caller's scheduled tasks by ID or name."""
    return pick(_scheduled_tasks(ctx), ref, _SCHEDULED_TASK)


#: Objects whose ID or name tells the organization a call acts in.
WORKSPACES = Listed(_WORKSPACE, list_workspaces)
PLUGINS = Listed(_PLUGIN, _visible_plugins)
SCHEDULED_TASKS = Listed(_SCHEDULED_TASK, _scheduled_tasks)
