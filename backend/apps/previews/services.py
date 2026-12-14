"""Open web previews and log browsers into them.

The web app opens a persistent process's preview for its owner and fetches
entry URLs: ``<preview>/__opencuria/auth?ticket=…`` with a single-use ticket
(``common.tickets.PREVIEW_TICKETS``). The ingress redeems it for a cookie of
that preview host only and checks the cookie, the origin and the owner on
every later request.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import quote

from asgiref.sync import sync_to_async

from apps.previews.policy import (
    AUTH_PATH,
    cookie_header,
    cookie_name,
    read_cookie,
    safe_path,
)
from apps.runners.domain.previews import (
    PreviewRef,
    PreviewSettings,
    preview_settings,
)
from apps.runners.services.composition import get_runner_service
from apps.runners.services.previews import PreviewTarget
from common.exceptions import ConflictError, NotFoundError
from common.tickets import PREVIEW_TICKETS

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.runners.services.composition import RunnerService


@dataclass(frozen=True)
class OpenedPreview:
    """A process's preview as the web app shows it."""

    key: str
    url: str
    workspace_id: uuid.UUID
    process_id: uuid.UUID
    process_name: str


@dataclass(frozen=True)
class PreviewEntry:
    """A single-use URL that logs the browser into a preview."""

    url: str
    expires_in: int


class PreviewService:
    """Previews for their workspace's owner: opening, entry and login."""

    def __init__(
        self,
        runners: Callable[[], RunnerService] = get_runner_service,
        configuration: Callable[[], PreviewSettings] = preview_settings,
    ) -> None:
        """Compose the service over the runner services."""
        self._runners = runners
        self.configuration = configuration

    async def open(
        self,
        workspace_id: uuid.UUID,
        process: str,
        *,
        user: User,
        organization_id: uuid.UUID,
    ) -> OpenedPreview:
        """Give the owner's persistent process its preview and return it.

        Raises:
            NotFoundError: Unknown, foreign or temporary process.
            ConflictError: Previews are off, or no preview port is free.
        """
        runners = self._runners()
        await sync_to_async(runners.workspace_access.get_workspace_for_user)(
            workspace_id, user=user, organization_id=organization_id
        )
        if not self.configuration().enabled:
            raise ConflictError("Web previews are not set up on this server.")
        found = await sync_to_async(runners.previews.open)(workspace_id, process)
        if found is None:
            raise NotFoundError("Process", process)
        url = runners.previews.url(found)
        if url is None or not found.preview_key:
            raise ConflictError(
                "Every preview port is taken by a running app: stop one first."
            )
        return OpenedPreview(
            key=found.preview_key,
            url=url,
            workspace_id=workspace_id,
            process_id=found.id,
            process_name=found.name,
        )

    def entry(
        self, key: str, path: str, *, user_id: int, organization_id: uuid.UUID
    ) -> PreviewEntry:
        """Return a single-use URL that logs the owner into the preview at *path*.

        The URL's origin comes from the preview, never from the caller.

        Raises:
            NotFoundError: For unknown previews and previews of others.
        """
        target = self.find(PreviewRef(key=key))
        if target is None or not self.may_open(target, user_id, organization_id):
            raise NotFoundError("Preview", key)
        origin = self.configuration().origin(target.key, target.port)
        if origin is None:
            raise NotFoundError("Preview", key)
        ticket = PREVIEW_TICKETS.issue_ticket(target.key, user_id)
        query = (
            f"ticket={quote(ticket, safe='')}&path={quote(safe_path(path), safe='')}"
        )
        return PreviewEntry(
            url=f"{origin}{AUTH_PATH}?{query}",
            expires_in=PREVIEW_TICKETS.ticket_max_age,
        )

    def find(self, ref: PreviewRef) -> PreviewTarget | None:
        """Return the preview a key or port names, else None."""
        return self._runners().previews.find(ref)

    def certificate_allowed(self, name: str) -> bool:
        """Whether the proxy may get a TLS certificate for host *name*.

        Previews get theirs on their first visit (on-demand TLS); only hosts
        of existing previews qualify, so made-up names never make the server
        request certificates.
        """
        ref = self.configuration().match_name(name)
        return ref is not None and self.find(ref) is not None

    def may_open(
        self, target: PreviewTarget, user_id: int, organization_id: uuid.UUID | None
    ) -> bool:
        """Whether *user_id* owns the preview's workspace as an active member."""
        if organization_id is not None and organization_id != target.organization_id:
            return False
        return (
            target.owner_id == user_id
            and self._runners().workspace_access.is_active_workspace_owner(
                user_id, target.workspace_id, organization_id=target.organization_id
            )
        )

    @staticmethod
    def redeem(target: PreviewTarget, ticket: str) -> int | None:
        """Return the user of a valid, unused ticket for *target*, else None."""
        return PREVIEW_TICKETS.redeem_ticket(ticket, target.key)

    def login_cookie(self, target: PreviewTarget, user_id: int) -> str:
        """Return the ``Set-Cookie`` value that logs *user_id* into *target*."""
        config = self.configuration()
        return cookie_header(
            config,
            cookie_name(config, target.port),
            PREVIEW_TICKETS.issue_cookie(target.key, user_id),
            PREVIEW_TICKETS.cookie_max_age,
        )

    def cookie_user(
        self, target: PreviewTarget, headers: Iterable[tuple[bytes, bytes]]
    ) -> int | None:
        """Return the user of the request's preview cookie, else None."""
        value = read_cookie(headers, cookie_name(self.configuration(), target.port))
        return None if value is None else PREVIEW_TICKETS.read_cookie(value, target.key)
