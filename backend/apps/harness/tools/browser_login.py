"""``browser_login``: fill a stored website login into the shared workspace browser.

The backend decrypts the login only here, reads the active tab's origin
from the browser itself, checks it against the login's allowed origins and
fills the fields over DevTools. Results name statuses, origins and login
names only: the model never sees a user name, password or TOTP code.
"""

from __future__ import annotations

import json
import time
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
from apps.harness.computer_use.desktop import AgentDesktop, DesktopBusyError
from apps.runners.services.workspace_logins import WorkspaceLoginService

from .base import Tool, ToolContext, ToolError, ToolResult
from .desktop import observed_through

log = structlog.get_logger(__name__)
_REFUSED = CredentialUsageResult.ORIGIN_NOT_ALLOWED
_NO_FORM = CredentialUsageResult.NO_LOGIN_FORM


class BrowserLoginArgs(BaseModel):
    """Which stored login to fill (optional) and whether to submit."""

    model_config = ConfigDict(extra="forbid")
    credential: str = Field(
        default="",
        max_length=255,
        description=(
            "Name of the website login; leave empty to use the one stored for "
            "the active tab's origin."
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
        "and Computer Use drive) with a website login the user stored, without "
        "seeing its values: fills user name, password and TOTP code of the "
        "login for the active tab's origin and submits. Open the login page "
        "first; for multi-step logins (e-mail first, then password, then a "
        "code) call it once per step. Returns only a status. Never reveal or "
        "read back filled values (no evaluating field values, no showing the "
        "password). If no login is stored for the site, ask the user to take "
        "over the desktop."
    )
    args_schema = BrowserLoginArgs
    execution_tool = True

    def __init__(self, desktop: AgentDesktop, run: LoginRun) -> None:
        self.desktop = desktop
        self.run = run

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
            return await self._fill(
                cdp,
                page,
                args,
                _Logins(workspace_id, found.workspace_name, found.logins),
            )
        except page_login.LoginFillError as exc:
            return _Answer("failed", str(exc))
        except CdpError as exc:
            log.info("browser_login_cdp_failed", error_type=type(exc).__name__)
            return _Answer("failed", "The browser did not answer; try again.")
        finally:
            await cdp.aclose()

    async def _fill(
        self,
        cdp: CdpConnection,
        page: page_login.LoginPage,
        args: BrowserLoginArgs,
        logins: _Logins,
    ) -> _Answer:
        origin = page.origin
        chosen = logins.choose(args.credential, origin)
        if not isinstance(chosen, Credential):
            return chosen
        allowed = set(chosen.allowed_origins)
        if not origin.startswith("https://") or origin not in allowed:
            return await self._record(
                logins, chosen, origin, _Answer(_REFUSED, origin=origin)
            )
        form = await page_login.find_login_form(cdp, page, allowed)
        if form is None:
            status = (
                _REFUSED
                if any(frame not in allowed for frame in page.frame_origins)
                else _NO_FORM
            )
            return await self._record(
                logins, chosen, origin, _Answer(status, origin=origin)
            )
        if form.action_origin is not None and form.action_origin not in allowed:
            return await self._record(
                logins,
                chosen,
                origin,
                _Answer(_REFUSED, origin=form.action_origin),
            )
        unlocked = WebsiteLoginSvc.unlock(chosen, at=time.time())
        filled = await page_login.fill(
            cdp,
            page,
            form,
            {
                "username": unlocked.username,
                "password": unlocked.password,
                "totp": unlocked.totp_code,
            },
        )
        if not filled:
            return await self._record(
                logins, chosen, origin, _Answer(_NO_FORM, origin=origin)
            )
        if args.submit:
            await page_login.submit(cdp, page, form)
        status = (
            CredentialUsageResult.SUBMITTED
            if args.submit
            else CredentialUsageResult.FILLED
        )
        return await self._record(
            logins,
            chosen,
            origin,
            _Answer(status, origin=origin, credential=chosen.name, filled=filled),
        )

    async def _record(
        self, logins: _Logins, credential: Credential, origin: str, answer: _Answer
    ) -> _Answer:
        """Log the use of *credential* (never its values) and return *answer*."""
        await sync_to_async(WebsiteLoginSvc().record)(
            CredentialUse(
                credential_id=credential.id,
                user_id=int(self.run.user_id) if self.run.user_id.isdigit() else None,
                workspace_id=logins.workspace_id,
                workspace_name=logins.workspace_name,
                chat_id=uuid.UUID(self.run.chat_id) if self.run.chat_id else None,
                origin=origin[:2048],
                result=CredentialUsageResult(answer.status),
            )
        )
        return answer


@dataclass(frozen=True)
class _Logins:
    """The workspace and its usable website logins."""

    workspace_id: uuid.UUID
    workspace_name: str
    credentials: list[Credential]

    def choose(self, name: str, origin: str) -> Credential | _Answer:
        """Pick the named login, or the only one for *origin*."""
        if name:
            named = [
                c for c in self.credentials if c.name.casefold() == name.casefold()
            ]
            if not named:
                return _Answer(
                    "credential_not_found",
                    "No website login of that name is enabled for this workspace.",
                    credentials=[c.name for c in self.credentials],
                )
            return named[0]
        matching = [c for c in self.credentials if origin in c.allowed_origins]
        if len(matching) == 1:
            return matching[0]
        if matching:
            return _Answer(
                "choose_credential",
                "Several logins fit this site; call again with one of these names.",
                origin=origin,
                credentials=[c.name for c in matching],
            )
        return _Answer(
            "no_credential",
            "No website login is enabled for this site; ask the user to take "
            "over the desktop.",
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
