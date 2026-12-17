"""Find the organizations a call of the public server acts in.

Clients outside OpenCuria act for a user in all of their organizations. A
call acts in the organization its ``organization`` argument names; else in
the organization of the object its reference arguments name
(``Tenancy.refs``): IDs are unique, names are searched in every
organization. List tools without either cover every organization, and other
tools need ``organization`` only when the user belongs to several. All
functions are synchronous; call them from ``sync_to_async`` blocks.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import TypeVar

from apps.harness.sessions.conversations import ConversationService
from apps.runners.services.composition import get_runner_service
from common.exceptions import NotFoundError

from . import resolve
from .context import OrganizationRole, Principal
from .errors import ToolError
from .registry import ToolArgs, ToolSpec

T = TypeVar("T")

#: An organization and one of its objects.
Placed = tuple[OrganizationRole, T]


@dataclass(frozen=True)
class Targets:
    """The organizations one call acts in.

    ``spread`` calls cover every organization of the user because the call
    names none (list tools merge, others answer per organization).
    """

    organizations: tuple[OrganizationRole, ...]
    spread: bool = False


_ORGANIZATION = resolve.Match[OrganizationRole](
    kind="organization",
    list_tool="opencuria_context",
    id_of=lambda organization: organization.organization_id,
    names_of=lambda organization: [organization.name, organization.slug],
)


def organization(principal: Principal, ref: str) -> OrganizationRole:
    """Resolve one of the user's organizations by ID, slug or name."""
    return resolve.pick(principal.organizations, ref, _ORGANIZATION)


def _placed(match: resolve.Match[T]) -> resolve.Match[Placed[T]]:
    """Match objects of every organization, labeled with their organization."""
    return resolve.Match[Placed[T]](
        kind=match.kind,
        list_tool=match.list_tool,
        id_of=lambda pair: match.id_of(pair[1]),
        names_of=lambda pair: match.names_of(pair[1]),
        where=lambda pair: pair[0].name,
    )


def _locate_listed(
    listed: resolve.Listed[T], principal: Principal, ref: str
) -> OrganizationRole:
    """Return the organization of the object *ref* names (ID or name).

    Raises:
        ToolError: When nothing matches (listing similar names in every
            organization), or matches lie in several organizations.
    """
    pairs = [
        (organization, item)
        for organization in principal.organizations
        for item in listed.candidates(principal.context(organization))
    ]
    match = _placed(listed.match)
    matches = match.matching(pairs, str(ref).strip())
    found = list(dict.fromkeys(organization for organization, _item in matches))
    if len(found) > 1:
        shown = ", ".join(match.label(pair) for pair in matches[:10])
        raise ToolError(
            f"{len(matches)} {match.kind}s match '{ref}' in several organizations: "
            f"{shown}. Pass organization (ID, slug or name) to choose one."
        )
    if found:
        return found[0]
    return resolve.pick(pairs, ref, match)[0]  # raises the "not found" error


def _locate_chat(principal: Principal, ref: str) -> OrganizationRole:
    """Return the organization of the chat's workspace."""
    session_id = resolve.chat_id(ref)
    try:
        session = ConversationService().get_session(session_id)
    except NotFoundError:
        raise resolve.chat_not_found(session_id) from None
    workspace = get_runner_service().runner_lifecycle.get_workspace_or_none(
        session.workspace_id
    )
    owner = None if workspace is None else workspace.organization_id
    for candidate in principal.organizations:
        if candidate.organization_id == owner:
            return candidate
    raise resolve.chat_not_found(session_id)


#: How each reference argument (``Tenancy.refs``) finds its organization.
LOCATORS: dict[str, Callable[[Principal, str], OrganizationRole]] = {
    "workspace": partial(_locate_listed, resolve.WORKSPACES),
    "plugin": partial(_locate_listed, resolve.PLUGINS),
    "scheduled_task": partial(_locate_listed, resolve.SCHEDULED_TASKS),
    "chat_id": _locate_chat,
}


def _only(principal: Principal, spec: ToolSpec) -> OrganizationRole:
    """Return the user's one organization, for calls that name none."""
    organizations = principal.organizations
    if len(organizations) == 1:
        return organizations[0]
    if not organizations:
        raise ToolError(
            "The user belongs to no organization yet; they create one in "
            "OpenCuria first."
        )
    names = ", ".join(f"'{item.name}'" for item in organizations)
    raise ToolError(
        f"The user belongs to several organizations ({names}); pass organization "
        f"(ID, slug or name) to choose where {spec.name} acts."
    )


def targets(
    principal: Principal, spec: ToolSpec, args: ToolArgs, chosen: str | None
) -> Targets:
    """Return the organizations a call of *spec* acts in.

    *chosen* is the call's ``organization`` argument, if any.
    """
    if chosen is not None:
        return Targets((organization(principal, chosen),))
    tenancy = spec.tenancy
    for name in tenancy.refs:
        ref = args.get(name)
        if not ref:
            continue
        if len(principal.organizations) == 1:
            # The handler reports unknown references with its own message.
            return Targets(principal.organizations)
        return Targets((LOCATORS[name](principal, str(ref)),))
    if tenancy.merge is not None or tenancy.grouped:
        return Targets(principal.organizations, spread=True)
    return Targets((_only(principal, spec),))
