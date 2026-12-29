"""``browser_login``: fill a stored login into the shared workspace browser.

The backend reads the active tab's origin from the browser itself and picks
a login for it: a website login the user stored (decrypted only here and
filled only on its allowed https origins) or, on a local origin of the
workspace, a test login of the app (``.opencuria/test-logins.json``). It
fills the fields over DevTools. Results name statuses, origins and login
names only: the model never sees a user name, password or TOTP code.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

import structlog
from asgiref.sync import sync_to_async
from pydantic import BaseModel, ConfigDict, Field
from typing_extensions import override

from apps.credentials.domain import CredentialUse
from apps.credentials.enums import CredentialUsageResult
from apps.credentials.models import Credential
from apps.credentials.services.website_logins import WebsiteLoginSvc
from apps.harness.browser import login as page_login
from apps.harness.browser.cdp import CdpConnection, CdpError
from apps.harness.browser.choices import (
    TabLogins,
    local_login_scope,
    local_login_values,
    website_scope,
    website_values,
)
from apps.harness.browser.local_login_files import OriginLogins, TestLoginFinder
from apps.harness.browser.local_logins import (
    TEST_LOGINS_FILE,
    TestLogin,
    is_local_origin,
)
from apps.harness.computer_use.desktop import AgentDesktop, DesktopBusyError
from apps.runners.services.workspace_logins import WorkspaceLoginService

from .base import Tool, ToolContext, ToolError, ToolResult
from .desktop import observed_through

log = structlog.get_logger(__name__)
_NO_FORM = CredentialUsageResult.NO_LOGIN_FORM


class BrowserLoginArgs(BaseModel):
    """Which stored login to fill (optional) and whether to submit."""

    model_config = ConfigDict(extra="forbid")
    credential: str = Field(
        default="",
        max_length=255,
        description=(
            "Name of the login; leave empty to use the one stored for the "
            "active tab's origin."
        ),
    )
    submit: bool = Field(default=True, description="Submit the form after filling it.")


@dataclass(frozen=True)
class LoginRun:
    """Who runs the tool: the run's chat and the member who started it."""

    chat_id: str
    user_id: str


class BrowserLoginTool(Tool[BrowserLoginArgs]):
    """Sign in on the active tab of the shared workspace browser."""

    name = "browser_login"
    description = (
        "Sign in on the page open in the workspace browser (the one Playwright "
        "and Computer Use drive) with a login the user stored (or a test login "
        "on localhost), without seeing its values: fills user name, password "
        "and TOTP code of the login for the active tab's origin and submits. "
        "Open the login page first; for multi-step logins (e-mail, then "
        "password, then a code) call it once per step. Returns only a status. "
        "Never reveal or read back filled values (no evaluating or showing "
        "them). If no login is stored for the site, ask the user to take over "
        "the desktop."
    )
    args_schema = BrowserLoginArgs
    execution_tool = True

    def __init__(
        self,
        desktop: AgentDesktop,
        run: LoginRun,
        finder: OriginLogins | None = None,
    ) -> None:
        self.desktop = desktop
        self.run = run
        self.finder: OriginLogins = finder or TestLoginFinder()

    def title(self, args: BrowserLoginArgs) -> str:
        """Name the login (never its values) for the timeline."""
        name = getattr(args, "credential", "")
        return f"Sign in with {name}" if name else "Sign in"

    @override
    async def execute(
        self, args: BaseModel | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        """Fill the login under the run's exclusive desktop input."""
        validated = self.coerce_args(args)
        workspace_id = uuid.UUID(ctx.workspace_id)
        try:
            await self.desktop.wait_while_user_controls()
            async with self.desktop.operation(exclusive_input=True) as turn:
                answer = await self._login(validated, workspace_id, ctx)
        except DesktopBusyError as exc:
            raise ToolError(str(exc), tool=self.name) from exc
        return observed_through(answer.result(), turn)

    async def _login(
        self, args: BrowserLoginArgs, workspace_id: uuid.UUID, ctx: ToolContext
    ) -> _Answer:
        found = await sync_to_async(WorkspaceLoginService().logins)(workspace_id)
        try:
            cdp = await CdpConnection.open(ctx.accessor)
        except CdpError:
            return _Answer(
                "browser_unavailable",
                "The workspace browser is not open; open the login page first.",
            )
        try:
            page = await page_login.active_page(cdp)
            if page is None:
                return _Answer(_NO_FORM, "The browser has no open tab.")
            tests = await self._test_logins(ctx, workspace_id, page.origin)
            logins = _Logins(workspace_id, found.workspace_name, found.logins, tests)
            return await self._fill(cdp, page, args, logins)
        except page_login.LoginFillError as exc:
            return _Answer("failed", str(exc))
        except CdpError as exc:
            log.info("browser_login_cdp_failed", error_type=type(exc).__name__)
            return _Answer("failed", "The browser did not answer; try again.")
        finally:
            await cdp.aclose()

    async def _test_logins(
        self, ctx: ToolContext, workspace_id: uuid.UUID, origin: str
    ) -> list[TestLogin]:
        """Return the app's test logins for a local *origin* (none elsewhere)."""
        if not is_local_origin(origin):
            return []
        try:
            files = await self.finder.for_origin(ctx.accessor, workspace_id, origin)
        except RuntimeError as exc:
            log.info("browser_login_test_logins_failed", error_type=type(exc).__name__)
            return []
        return [login for file in files for login in file.logins]

    async def _fill(
        self,
        cdp: CdpConnection,
        page: page_login.LoginPage,
        args: BrowserLoginArgs,
        logins: _Logins,
    ) -> _Answer:
        chosen = logins.choose(args.credential, page.origin)
        if isinstance(chosen, _Answer):
            return chosen
        if isinstance(chosen, TestLogin):
            outcome = await page_login.fill_checked(
                cdp,
                page,
                local_login_scope(chosen, page.origin),
                local_login_values(chosen),
                and_submit=args.submit,
            )
            return _Answer.of(outcome, chosen.name)
        outcome = await page_login.fill_checked(
            cdp,
            page,
            website_scope(chosen),
            lambda: website_values(chosen),
            and_submit=args.submit,
        )
        await sync_to_async(WebsiteLoginSvc().record)(
            CredentialUse(
                credential_id=chosen.id,
                user_id=int(self.run.user_id) if self.run.user_id.isdigit() else None,
                workspace_id=logins.workspace_id,
                workspace_name=logins.workspace_name,
                chat_id=uuid.UUID(self.run.chat_id) if self.run.chat_id else None,
                origin=page.origin[:2048],
                result=outcome.status,
            )
        )
        return _Answer.of(outcome, chosen.name)


@dataclass(frozen=True)
class _Logins:
    """The workspace, its usable website logins and the app's test logins."""

    workspace_id: uuid.UUID
    workspace_name: str
    credentials: list[Credential]
    tests: list[TestLogin]

    def choose(self, name: str, origin: str) -> Credential | TestLogin | _Answer:
        """Pick the named login, or the only one for *origin*."""
        fitting = TabLogins.of(origin, self.credentials, self.tests)
        if name:
            wanted = name.casefold()
            named = [c for c in self.credentials if c.name.casefold() == wanted]
            if named:
                return named[0]
            tests = [t for t in fitting.test if t.name.casefold() == wanted]
            if tests:
                return tests[0]
            return _Answer(
                "credential_not_found",
                "No login of that name is enabled for this workspace or site.",
                credentials=[
                    *(c.name for c in self.credentials),
                    *(t.name for t in fitting.test),
                ],
            )
        choices: list[Credential | TestLogin] = [*fitting.website, *fitting.test]
        if len(choices) == 1:
            return choices[0]
        if choices:
            return _Answer(
                "choose_credential",
                "Several logins fit this site; call again with one of these names.",
                origin=origin,
                credentials=fitting.names,
            )
        return _Answer(
            "no_credential",
            (
                f"No test login is stored for this local app ({TEST_LOGINS_FILE} "
                "in its repository) and no website login fits it."
                if is_local_origin(origin)
                else "No website login is enabled for this site; ask the user "
                "to take over the desktop."
            ),
            origin=origin,
        )


@dataclass(frozen=True)
class _Answer:
    """What ``browser_login`` tells the model: never a value."""

    status: str
    message: str = ""
    origin: str = ""
    credential: str = ""
    filled: tuple[str, ...] = ()
    credentials: list[str] | None = None

    @classmethod
    def of(cls, outcome: page_login.FillOutcome, name: str) -> _Answer:
        """Report a fill; the login is named only when something was filled."""
        filled = outcome.status in (
            CredentialUsageResult.FILLED,
            CredentialUsageResult.SUBMITTED,
        )
        return cls(
            str(outcome.status),
            origin=outcome.origin,
            credential=name if filled else "",
            filled=outcome.filled,
        )

    def result(self) -> ToolResult:
        body: dict[str, Any] = {"status": self.status}
        for key in ("message", "origin", "credential"):
            if value := getattr(self, key):
                body[key] = value
        if self.filled:
            body["filled"] = list(self.filled)
        if self.credentials is not None:
            body["credentials"] = self.credentials
        return ToolResult(output=json.dumps(body), metadata=body)
