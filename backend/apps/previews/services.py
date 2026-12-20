"""Open web previews and log browsers into them.

The web app opens a persistent process's preview for the workspace owner and
the members it is shared with (previews are the lowest sharing level) and
fetches entry URLs: ``<preview>/__opencuria/auth?ticket=…`` with a single-use
ticket (``common.tickets.PREVIEW_TICKETS``). The ingress redeems it for a
cookie of that preview host only and checks the cookie, its login session,
the origin and the user's access on every later request: signing out ends
the preview's login too.
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import quote

from asgiref.sync import sync_to_async

from apps.accounts.services.sessions import LoginSessionService
from apps.harness.access.base import WorkspaceAccessor
from apps.harness.access.runner_accessor import create_harness_accessor
from apps.harness.browser.local_login_files import OriginLogins, TestLoginFinder
from apps.harness.browser.local_logins import TestLoginFile, preview_origin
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
    parse_label,
    preview_settings,
)
from apps.runners.services.composition import get_runner_service
from apps.runners.services.previews import PreviewTarget
from common.exceptions import ConflictError, NotFoundError
from common.tickets import PREVIEW_TICKETS, EntryGrant
from common.workspace_sharing import WorkspaceAccess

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
class PreviewTestLogins:
    """The test logins of the local origin a preview page stands for."""

    origin: str
    files: list[TestLoginFile]


@dataclass(frozen=True)
class PreviewEntry:
    """A single-use URL that logs the browser into a preview."""

    url: str
    expires_in: int


class PreviewService:
    """Previews for whoever may open them: opening, entry and login."""

    def __init__(
        self,
        runners: Callable[[], RunnerService] = get_runner_service,
        configuration: Callable[[], PreviewSettings] = preview_settings,
        finder: OriginLogins | None = None,
        accessor: Callable[[RunnerService, str], Awaitable[WorkspaceAccessor]]
        | None = None,
    ) -> None:
        """Compose the service over the runner services."""
        self._runners = runners
        self.configuration = configuration
        self.finder: OriginLogins = finder or TestLoginFinder()
        self._accessor = accessor or create_harness_accessor

    async def open(
        self,
        workspace_id: uuid.UUID,
        process: str,
        *,
        user: User,
        organization_id: uuid.UUID,
    ) -> OpenedPreview:
        """Give a persistent process its preview and return it.

        Raises:
            NotFoundError: Unknown, foreign or temporary process, or a
                workspace not shared with the user.
            ConflictError: Previews are off, or no preview port is free.
        """
        runners = self._runners()
        await sync_to_async(runners.workspace_access.get_workspace_for_user)(
            workspace_id,
            user=user,
            organization_id=organization_id,
            access=WorkspaceAccess.PREVIEWS,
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
        self, label: str, path: str, *, grant: EntryGrant, organization_id: uuid.UUID
    ) -> PreviewEntry:
        """Return a single-use URL that logs the user into the preview at *path*.

        *label* names the preview (its key) or one of its port views
        (``<key>-<port>``). The URL's origin comes from the preview, never
        from the caller. The login lasts as long as the grant's session.

        Raises:
            NotFoundError: For unknown previews and those the user may not open.
        """
        ref = parse_label(label)
        target = None if ref is None else self.find(ref)
        if target is None or not self.may_open(target, grant.user_id, organization_id):
            raise NotFoundError("Preview", label)
        url = self.entry_url(target, path, grant)
        if url is None:
            raise NotFoundError("Preview", label)
        return PreviewEntry(url=url, expires_in=PREVIEW_TICKETS.ticket_max_age)

    async def test_logins(
        self, label: str, port: int, *, user_id: int, organization_id: uuid.UUID
    ) -> PreviewTestLogins:
        """Return the test logins of workspace *port*, which a preview page shows.

        A preview page stands for ``http://localhost:<port>`` of the
        workspace (its process's port or one of its port views); the logins
        come from the repository of the process listening there. Only test
        logins: secret website logins never go into pages the agent wrote.

        Raises:
            NotFoundError: For unknown previews and those the user may not open.
            RunnerOfflineError: The workspace cannot be reached.
            RuntimeError: The lookup failed in the workspace.
        """
        ref = parse_label(label)
        target = None if ref is None else await sync_to_async(self.find)(ref)
        if target is None or not await sync_to_async(self.may_open)(
            target, user_id, organization_id
        ):
            raise NotFoundError("Preview", label)
        origin = preview_origin(port)
        shell = await self._accessor(self._runners(), str(target.workspace_id))
        files = await self.finder.for_origin(shell, target.workspace_id, origin)
        return PreviewTestLogins(
            origin=origin, files=[file for file in files if file.present]
        )

    def entry_url(
        self, target: PreviewTarget, path: str, grant: EntryGrant
    ) -> str | None:
        """Return the single-use login URL of *target* at *path* for *grant*.

        The caller has checked that the user may open the preview.
        """
        origin = self.configuration().origin(target.key, target.port, target.view)
        if origin is None:
            return None
        ticket = PREVIEW_TICKETS.issue_ticket(target.label, grant)
        query = (
            f"ticket={quote(ticket, safe='')}&path={quote(safe_path(path), safe='')}"
        )
        return f"{origin}{AUTH_PATH}?{query}"

    def view_of(self, target: PreviewTarget, view: int | None) -> PreviewTarget | None:
        """Return the port view *view* of the preview (None: its pages).

        None when this installation has no port views.
        """
        if view is not None and not self.configuration().port_views:
            return None
        return dataclasses.replace(target, view=view)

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
        """Whether *user_id*, an active member, may open the workspace's previews."""
        if organization_id is not None and organization_id != target.organization_id:
            return False
        return self._runners().workspace_access.has_active_access(
            user_id,
            target.workspace_id,
            organization_id=target.organization_id,
            access=WorkspaceAccess.PREVIEWS,
        )

    @staticmethod
    def redeem(target: PreviewTarget, ticket: str) -> EntryGrant | None:
        """Return the grant of a valid, unused ticket for *target*, else None.

        A ticket of a session that ended meanwhile is no longer valid.
        """
        return _live(PREVIEW_TICKETS.redeem_ticket(ticket, target.label))

    def login_cookie(self, target: PreviewTarget, grant: EntryGrant) -> str:
        """Return the ``Set-Cookie`` value that logs *grant* into *target*."""
        config = self.configuration()
        return cookie_header(
            config,
            cookie_name(config, target.port),
            PREVIEW_TICKETS.issue_cookie(target.label, grant),
            PREVIEW_TICKETS.cookie_max_age,
        )

    def cookie_grant(
        self, target: PreviewTarget, headers: Iterable[tuple[bytes, bytes]]
    ) -> EntryGrant | None:
        """Return the grant of the request's preview cookie, else None.

        None also when the cookie's session ended: signing out logs the
        browser out of every preview of that session.
        """
        value = read_cookie(headers, cookie_name(self.configuration(), target.port))
        if value is None:
            return None
        return _live(PREVIEW_TICKETS.read_cookie(value, target.label))


def _live(grant: EntryGrant | None) -> EntryGrant | None:
    """Return the grant while its session lasts, else None."""
    if grant is None or not LoginSessionService.grant_live(
        grant.session, grant.user_id
    ):
        return None
    return grant
