"""The logins a user fills by hand: the desktop viewer's menu and test-login lists.

The desktop menu offers the logins that fit the active tab of the shared
workspace browser: the app's test logins on a local origin (shown and
copied) and the workspace's website logins on their https origins (only
filled, never shown). The backend reads the tab's origin from the browser
and fills over DevTools while the user holds the desktop input, so agents
wait and observe nothing of the fill, as with "Take control".
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import structlog
from asgiref.sync import sync_to_async

from apps.credentials.domain import CredentialUse
from apps.credentials.enums import CredentialUsageResult
from apps.credentials.models import Credential
from apps.credentials.services.website_logins import WebsiteLoginSvc
from apps.harness.access.base import WorkspaceAccessor
from apps.harness.access.runner_accessor import create_harness_accessor
from apps.runners.services.composition import RunnerService, get_runner_service
from apps.runners.services.workspace_logins import WorkspaceLoginService
from common.workspace_sharing import WorkspaceAccess

from . import login as page_login
from .cdp import CdpConnection, CdpError
from .choices import (
    TabLogins,
    local_login_scope,
    local_login_values,
    website_scope,
    website_values,
)
from .local_login_files import TestLoginFinder, WorkspaceLogins
from .local_logins import TestLoginFile, is_local_origin

if TYPE_CHECKING:
    from apps.accounts.models import User

log = structlog.get_logger(__name__)

#: Fill statuses besides the usage results (``CredentialUsageResult``).
BROWSER_UNAVAILABLE = "browser_unavailable"
ORIGIN_CHANGED = "origin_changed"
LOGIN_NOT_FOUND = "login_not_found"
FAILED = "failed"


@dataclass(frozen=True)
class WebsiteLoginOption:
    """A website login the menu offers: never its password."""

    id: uuid.UUID
    name: str
    username: str


@dataclass(frozen=True)
class DesktopLogins:
    """What the desktop menu offers for the active tab."""

    #: Origin of the active tab; None without a browser or tab.
    origin: str | None
    #: The test-login files of the tab's app, reduced to its origin's logins.
    test_files: list[TestLoginFile]
    website_logins: list[WebsiteLoginOption]


@dataclass(frozen=True)
class DesktopFill:
    """The login a user fills into the active tab: a test or a website login."""

    viewer_client_id: uuid.UUID
    #: The tab origin the menu showed; a tab that changed since is not filled.
    origin: str
    test_login: str = ""
    credential_id: uuid.UUID | None = None


@dataclass(frozen=True)
class FillResult:
    """What filling did (never a value)."""

    status: str
    origin: str = ""
    filled: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Workspace:
    """A workspace the user may use, with its name and website logins."""

    id: uuid.UUID
    name: str
    website_logins: list[Credential]


class LoginMenuService:
    """Test logins and the desktop login menu for members who use a workspace."""

    def __init__(
        self,
        runners: Callable[[], RunnerService] = get_runner_service,
        finder: WorkspaceLogins | None = None,
        accessor: Callable[[RunnerService, str], Awaitable[WorkspaceAccessor]]
        | None = None,
    ) -> None:
        """Compose the menu over the runner services and the test-login finder."""
        self._runners = runners
        self.finder: WorkspaceLogins = finder or TestLoginFinder()
        self._accessor = accessor or create_harness_accessor

    async def _workspace(
        self, workspace_id: uuid.UUID, *, user: User, organization_id: uuid.UUID
    ) -> _Workspace:
        """Check that *user* may use the workspace; load its website logins."""
        await sync_to_async(self._runners().workspace_access.get_workspace_for_user)(
            workspace_id,
            user=user,
            organization_id=organization_id,
            access=WorkspaceAccess.USE,
        )
        found = await sync_to_async(WorkspaceLoginService().logins)(workspace_id)
        return _Workspace(workspace_id, found.workspace_name, found.logins)

    async def _shell(self, workspace_id: uuid.UUID) -> WorkspaceAccessor:
        return await self._accessor(self._runners(), str(workspace_id))

    async def workspace_test_logins(
        self, workspace_id: uuid.UUID, *, user: User, organization_id: uuid.UUID
    ) -> list[TestLoginFile]:
        """Return the workspace's test-login files (those that exist).

        Raises:
            WorkspaceNotFoundError: The user may not use the workspace.
            RunnerOfflineError: The workspace cannot be reached.
            RuntimeError: The lookup failed in the workspace.
        """
        await self._workspace(workspace_id, user=user, organization_id=organization_id)
        shell = await self._shell(workspace_id)
        files = await self.finder.everywhere(shell, workspace_id)
        return [file for file in files if file.present]

    async def desktop_logins(
        self, workspace_id: uuid.UUID, *, user: User, organization_id: uuid.UUID
    ) -> DesktopLogins:
        """Return the logins that fit the active tab of the workspace browser.

        Raises:
            WorkspaceNotFoundError: The user may not use the workspace.
            RunnerOfflineError: The workspace cannot be reached.
            RuntimeError: The test-login lookup failed in the workspace.
        """
        workspace = await self._workspace(
            workspace_id, user=user, organization_id=organization_id
        )
        shell = await self._shell(workspace_id)
        origin = await self._tab_origin(shell)
        if origin is None:
            return DesktopLogins(origin=None, test_files=[], website_logins=[])
        files = (
            await self.finder.for_origin(shell, workspace_id, origin)
            if is_local_origin(origin)
            else []
        )
        fitting = TabLogins.of(origin, workspace.website_logins, [])
        return DesktopLogins(
            origin=origin,
            test_files=[file for file in files if file.present],
            website_logins=[
                WebsiteLoginOption(c.id, c.name, c.username) for c in fitting.website
            ],
        )

    async def _tab_origin(self, shell: WorkspaceAccessor) -> str | None:
        try:
            cdp = await CdpConnection.open(shell)
        except CdpError:
            return None
        try:
            page = await page_login.active_page(cdp)
        except CdpError:
            return None
        finally:
            await cdp.aclose()
        return None if page is None else page.origin

    async def fill(
        self,
        workspace_id: uuid.UUID,
        request: DesktopFill,
        *,
        user: User,
        organization_id: uuid.UUID,
    ) -> FillResult:
        """Fill a login into the active tab while the user holds the input.

        Raises:
            WorkspaceNotFoundError: The user may not use the workspace.
            ConflictError: The desktop is closed or another user controls it.
            RuntimeError: The test-login lookup failed in the workspace.
        """
        workspace = await self._workspace(
            workspace_id, user=user, organization_id=organization_id
        )
        shell = await self._shell(workspace_id)
        async with self._runners().desktop_sessions.user_input(
            workspace_id,
            user=user,
            organization_id=organization_id,
            viewer_client_id=request.viewer_client_id,
        ):
            try:
                cdp = await CdpConnection.open(shell)
            except CdpError:
                return FillResult(BROWSER_UNAVAILABLE)
            try:
                return await self._fill_tab(cdp, shell, workspace, request, user)
            except page_login.LoginFillError:
                return FillResult(FAILED, request.origin)
            except CdpError as exc:
                log.info("login_menu_cdp_failed", error_type=type(exc).__name__)
                return FillResult(FAILED, request.origin)
            finally:
                await cdp.aclose()

    async def _fill_tab(
        self,
        cdp: CdpConnection,
        shell: WorkspaceAccessor,
        workspace: _Workspace,
        request: DesktopFill,
        user: User,
    ) -> FillResult:
        page = await page_login.active_page(cdp)
        if page is None:
            return FillResult(CredentialUsageResult.NO_LOGIN_FORM.value)
        if page.origin != request.origin:
            return FillResult(ORIGIN_CHANGED, page.origin)
        if request.credential_id is not None:
            return await self._fill_website(cdp, page, workspace, request, user)
        if not is_local_origin(page.origin):
            return FillResult(
                CredentialUsageResult.ORIGIN_NOT_ALLOWED.value, page.origin
            )
        files = await self.finder.for_origin(shell, workspace.id, page.origin)
        wanted = request.test_login.casefold()
        test = next(
            (
                login
                for file in files
                for login in file.logins
                if login.name.casefold() == wanted
            ),
            None,
        )
        if test is None:
            return FillResult(LOGIN_NOT_FOUND, page.origin)
        outcome = await page_login.fill_checked(
            cdp,
            page,
            local_login_scope(test, page.origin),
            local_login_values(test),
            and_submit=False,
        )
        return FillResult(str(outcome.status), outcome.origin, outcome.filled)

    @staticmethod
    async def _fill_website(
        cdp: CdpConnection,
        page: page_login.LoginPage,
        workspace: _Workspace,
        request: DesktopFill,
        user: User,
    ) -> FillResult:
        credential = next(
            (c for c in workspace.website_logins if c.id == request.credential_id),
            None,
        )
        if credential is None:
            return FillResult(LOGIN_NOT_FOUND, page.origin)
        outcome = await page_login.fill_checked(
            cdp,
            page,
            website_scope(credential),
            lambda: website_values(credential),
            and_submit=False,
        )
        await sync_to_async(WebsiteLoginSvc().record)(
            CredentialUse(
                credential_id=credential.id,
                user_id=user.id,
                workspace_id=workspace.id,
                workspace_name=workspace.name,
                chat_id=None,
                origin=page.origin[:2048],
                result=outcome.status,
            )
        )
        return FillResult(str(outcome.status), outcome.origin, outcome.filled)
