"""Fill a login into the shared browser's active tab over DevTools.

Origins come from the browser (frame tree, form action), never from the
agent or the user's client. Field detection and filling run in an isolated
JavaScript world, so page scripts cannot observe the detector; values are
set through the native setter with input and change events so frameworks
like React see them. :func:`fill_checked` fills a website login or a test
login only where its origins allow.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from apps.credentials.enums import CredentialUsageResult

from .cdp import CdpConnection, CdpError, CdpObject

#: The kinds of login fields, in fill order.
FieldKind = Literal["username", "password", "totp"]
_FIELD_KINDS: tuple[FieldKind, ...] = ("username", "password", "totp")
#: Seconds a tab may take to tell whether it is the visible one.
_PROBE_SECONDS = 3.0
_WORLD = "opencuria-login"

#: The login kit (``login_kit.js``): finds a page's login fields and sets
#: their values like typing. The preview bridge embeds the same kit.
LOGIN_KIT = Path(__file__).with_name("login_kit.js").read_text(encoding="utf-8")

# Runs in the isolated world of one frame; keeps the found elements and the
# kit on the world's own window (invisible to the page) and reports only
# their kinds.
_DETECT = f"""
(() => {{
  const kit = {LOGIN_KIT.strip()};
  const fields = kit.find(document);
  window.__opencuriaLogin = fields;
  window.__opencuriaLoginKit = kit;
  return {{
    fields: Object.keys(fields).filter((kind) => fields[kind]),
    action: kit.action(fields, document),
  }};
}})()
"""

_FRAME_SOURCES = r"""
Array.from(document.querySelectorAll("iframe, frame"), (frame) => {
  try { return new URL(frame.src, location.href).origin; } catch { return "null"; }
})
"""

_FILL = r"""
function (kind, value) {
  const el = window.__opencuriaLogin && window.__opencuriaLogin[kind];
  if (!el || !el.isConnected) return false;
  window.__opencuriaLoginKit.set(el, value);
  return true;
}
"""

# Submits like a user: the form's submit button, else Enter in the field.
_SUBMIT = r"""
function () {
  const fields = window.__opencuriaLogin || {};
  const el = fields.totp || fields.password || fields.username;
  if (!el) return "none";
  el.focus();
  const form = el.form;
  if (!form) return "enter";
  const button = form.querySelector(
    "button[type=submit], input[type=submit], button:not([type])");
  if (button && !button.disabled) { button.click(); return "clicked"; }
  if (form.requestSubmit) { form.requestSubmit(); return "submitted"; }
  return "enter";
}
"""


class LoginFillError(RuntimeError):
    """Filling failed; the message never contains a value."""


@dataclass(frozen=True)
class LoginPage:
    """The active tab as the browser reports it, with the login frame found."""

    session_id: str
    #: Origin of the tab's top-level document.
    origin: str
    #: Origins of the tab's child frames, including out-of-process ones
    #: (named by their ``src``; used to explain a refusal, never to fill).
    frame_origins: tuple[str, ...]


@dataclass(frozen=True)
class LoginForm:
    """Fillable login fields in one frame, and where its form submits to."""

    context_id: int
    action_origin: str | None
    fields: tuple[FieldKind, ...]


async def active_page(cdp: CdpConnection) -> LoginPage | None:
    """Attach to the active tab: the visible, preferably focused page target."""
    targets = await cdp.call("Target.getTargets")
    infos = [
        cast("CdpObject", info)
        for info in targets.get("targetInfos", [])
        if isinstance(info, dict) and cast("CdpObject", info).get("type") == "page"
    ]
    best: tuple[int, str] | None = None
    for info in infos:
        probed = await _probe(cdp, str(info["targetId"]))
        if probed is not None and (best is None or probed[0] > best[0]):
            best = probed
    if best is None:
        return None
    tree = await cdp.call("Page.getFrameTree", session_id=best[1])
    root = cast("CdpObject", tree["frameTree"])
    frame = cast("CdpObject", root["frame"])
    # Frames of another site run out of process and are missing from the tree.
    sources = await cdp.call(
        "Runtime.evaluate",
        {"expression": _FRAME_SOURCES, "returnByValue": True},
        session_id=best[1],
    )
    embedded = cast(
        "list[str]", cast("CdpObject", sources["result"]).get("value") or []
    )
    return LoginPage(
        session_id=best[1],
        origin=_origin(frame),
        frame_origins=tuple(dict.fromkeys([*_child_origins(root), *embedded])),
    )


async def _probe(cdp: CdpConnection, target_id: str) -> tuple[int, str] | None:
    """Rank a tab by visibility and focus; None for one that does not answer.

    Tabs being closed or discarded never answer and must not stall a login.
    """
    try:
        async with asyncio.timeout(_PROBE_SECONDS):
            attached = await cdp.call(
                "Target.attachToTarget", {"targetId": target_id, "flatten": True}
            )
            session_id = str(attached["sessionId"])
            state = await cdp.call(
                "Runtime.evaluate",
                {
                    "expression": "[document.visibilityState, document.hasFocus()]",
                    "returnByValue": True,
                },
                session_id=session_id,
            )
    except (CdpError, TimeoutError):
        return None
    visibility, focused = cast(
        "list[Any]", cast("CdpObject", state["result"]).get("value") or ["", 0]
    )
    return (visibility == "visible") * 2 + bool(focused), session_id


def _origin(frame: CdpObject) -> str:
    """Return the frame's security origin; opaque origins read as ``null``."""
    origin = str(frame.get("securityOrigin") or "")
    return origin if origin.startswith(("https://", "http://")) else "null"


def _child_origins(node: CdpObject) -> list[str]:
    children = cast("list[CdpObject]", node.get("childFrames") or [])
    origins: list[str] = []
    for child in children:
        origins.append(_origin(cast("CdpObject", child["frame"])))
        origins.extend(_child_origins(child))
    return origins


async def _frames(cdp: CdpConnection, session_id: str) -> list[tuple[str, str]]:
    """Return (frame id, origin) of every frame of the page, top first."""
    tree = await cdp.call("Page.getFrameTree", session_id=session_id)
    found: list[tuple[str, str]] = []

    def walk(node: CdpObject) -> None:
        frame = cast("CdpObject", node["frame"])
        found.append((str(frame["id"]), _origin(frame)))
        for child in cast("list[CdpObject]", node.get("childFrames") or []):
            walk(child)

    walk(cast("CdpObject", tree["frameTree"]))
    return found


async def find_login_form(
    cdp: CdpConnection, page: LoginPage, allowed: set[str]
) -> LoginForm | None:
    """Find login fields in the first allowed frame that has any.

    Frames of other origins are never inspected or filled.
    """
    for frame_id, origin in await _frames(cdp, page.session_id):
        if origin not in allowed:
            continue
        try:
            world = await cdp.call(
                "Page.createIsolatedWorld",
                {"frameId": frame_id, "worldName": _WORLD},
                session_id=page.session_id,
            )
        except CdpError:
            continue  # An out-of-process frame: not reachable from this page.
        context_id = int(world["executionContextId"])
        found = await cdp.call(
            "Runtime.evaluate",
            {"expression": _DETECT, "contextId": context_id, "returnByValue": True},
            session_id=page.session_id,
        )
        value = cast("CdpObject", cast("CdpObject", found["result"]).get("value") or {})
        found_kinds = cast("list[str]", value.get("fields") or [])
        fields: tuple[FieldKind, ...] = tuple(
            kind for kind in _FIELD_KINDS if kind in found_kinds
        )
        if fields:
            action = value.get("action")
            return LoginForm(
                context_id=context_id,
                action_origin=str(action) if isinstance(action, str) else None,
                fields=fields,
            )
    return None


async def fill(
    cdp: CdpConnection,
    page: LoginPage,
    form: LoginForm,
    values: Mapping[FieldKind, str],
) -> tuple[FieldKind, ...]:
    """Fill the form's fields that have a value; return the filled kinds.

    Raises:
        LoginFillError: The browser rejected a fill (no value in the message).
    """
    filled: list[FieldKind] = []
    for kind in form.fields:
        value = values.get(kind, "")
        if not value:
            continue
        try:
            result = await cdp.call(
                "Runtime.callFunctionOn",
                {
                    "functionDeclaration": _FILL,
                    "executionContextId": form.context_id,
                    "arguments": [{"value": kind}, {"value": value}],
                    "returnByValue": True,
                },
                session_id=page.session_id,
            )
        except CdpError:
            raise LoginFillError(f"The browser rejected the {kind} field") from None
        if cast("CdpObject", result.get("result") or {}).get("value") is True:
            filled.append(kind)
    return tuple(filled)


async def submit(cdp: CdpConnection, page: LoginPage, form: LoginForm) -> None:
    """Submit the filled form like a user would."""
    result = await cdp.call(
        "Runtime.callFunctionOn",
        {
            "functionDeclaration": _SUBMIT,
            "executionContextId": form.context_id,
            "returnByValue": True,
        },
        session_id=page.session_id,
    )
    if cast("CdpObject", result.get("result") or {}).get("value") != "enter":
        return
    for kind in ("keyDown", "char", "keyUp"):
        await cdp.call(
            "Input.dispatchKeyEvent",
            {
                "type": kind,
                "key": "Enter",
                "code": "Enter",
                "windowsVirtualKeyCode": 13,
                "nativeVirtualKeyCode": 13,
                **({"text": "\r"} if kind == "char" else {}),
            },
            session_id=page.session_id,
        )


@dataclass(frozen=True)
class FillScope:
    """Where a login may go: the page and frame origins, and form targets."""

    #: Origins the tab and the login frame must have.
    pages: frozenset[str]
    #: Whether the form may submit to an origin.
    action_allowed: Callable[[str], bool]


@dataclass(frozen=True)
class FillOutcome:
    """What filling did: a usage status, the origin it refers to, the fields."""

    status: CredentialUsageResult
    origin: str
    filled: tuple[FieldKind, ...] = ()


async def fill_checked(
    cdp: CdpConnection,
    page: LoginPage,
    scope: FillScope,
    values: Callable[[], Mapping[FieldKind, str]],
    *,
    and_submit: bool,
) -> FillOutcome:
    """Fill the login form of *page* when *scope* allows its origins.

    Refused (``origin_not_allowed``): a tab of another origin, a login form
    only in a frame of another origin, a form submitting elsewhere. *values*
    is called only once every check passed, so a stored login is decrypted
    only for a fill.

    Raises:
        LoginFillError: The browser rejected a fill.
        CdpError: The browser did not answer.
    """
    refused = CredentialUsageResult.ORIGIN_NOT_ALLOWED
    no_form = CredentialUsageResult.NO_LOGIN_FORM
    if page.origin not in scope.pages:
        return FillOutcome(refused, page.origin)
    form = await find_login_form(cdp, page, set(scope.pages))
    if form is None:
        foreign = any(frame not in scope.pages for frame in page.frame_origins)
        return FillOutcome(refused if foreign else no_form, page.origin)
    if form.action_origin is not None and not scope.action_allowed(form.action_origin):
        return FillOutcome(refused, form.action_origin)
    filled = await fill(cdp, page, form, dict(values()))
    if not filled:
        return FillOutcome(no_form, page.origin)
    if and_submit:
        await submit(cdp, page, form)
        return FillOutcome(CredentialUsageResult.SUBMITTED, page.origin, filled)
    return FillOutcome(CredentialUsageResult.FILLED, page.origin, filled)
