"""Fill a website login into the shared browser's active tab over DevTools.

Origins come from the browser (frame tree, form action), never from the
agent. Field detection and filling run in an isolated JavaScript world, so
page scripts cannot observe the detector; values are set through the native
setter with input and change events so frameworks like React see them.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Literal, cast

from .cdp import CdpConnection, CdpError, CdpObject

#: The kinds of login fields, in fill order.
FieldKind = Literal["username", "password", "totp"]
_FIELD_KINDS: tuple[FieldKind, ...] = ("username", "password", "totp")
#: Seconds a tab may take to tell whether it is the visible one.
_PROBE_SECONDS = 3.0
_WORLD = "opencuria-login"

# Runs in the isolated world of one frame; keeps the found elements on the
# world's own window (invisible to the page) and reports only their kinds.
_DETECT = r"""
(() => {
  const visible = (el) => {
    if (!el || el.disabled || el.readOnly) return false;
    const box = el.getBoundingClientRect();
    if (box.width < 2 || box.height < 2) return false;
    const style = getComputedStyle(el);
    return style.visibility !== "hidden" && style.display !== "none";
  };
  const describe = (el) => [el.name, el.id, el.getAttribute("aria-label"),
    el.placeholder].join(" ").toLowerCase();
  const auto = (el) => (el.getAttribute("autocomplete") || "").toLowerCase();
  const inputs = Array.from(document.querySelectorAll("input")).filter(visible);
  const isTotp = (el) => auto(el).includes("one-time-code") || (
    el.type !== "password" &&
    /(^|[^a-z])(otp|totp|2fa|mfa|one.?time|verification.?code|auth.?code|security.?code|two.?factor)([^a-z]|$)/
      .test(describe(el)));
  const passwords = inputs.filter((el) => el.type === "password" && !isTotp(el));
  const password = passwords.find((el) => auto(el) !== "new-password") || passwords[0];
  const totp = inputs.find(isTotp);
  const texts = inputs.filter((el) =>
    ["text", "email", "tel", ""].includes(el.type) && !isTotp(el));
  const pick = (list) =>
    list.find((el) => /(^|\s)(username|email)(\s|$)/.test(auto(el))) ||
    list.find((el) => el.type === "email") ||
    list.find((el) => /user|login|e-?mail|account|identifier/.test(describe(el)));
  let username;
  if (password) {
    const before = texts.filter((el) => el.form === password.form &&
      (el.compareDocumentPosition(password) & Node.DOCUMENT_POSITION_FOLLOWING));
    username = pick(before) || before[before.length - 1];
  } else if (!totp) {
    username = pick(texts);
  }
  const fields = { username, password, totp };
  window.__opencuriaLogin = fields;
  const target = password || totp || username;
  const form = target && target.form;
  let action = null;
  if (form) {
    const submitter = form.querySelector(
      "button[type=submit], input[type=submit], button:not([type])");
    action = (submitter && submitter.formAction) || form.action || location.href;
  }
  return {
    fields: Object.keys(fields).filter((kind) => fields[kind]),
    action: action === null ? null : new URL(action, location.href).origin,
  };
})()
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
  el.focus();
  const setter = Object.getOwnPropertyDescriptor(
    HTMLInputElement.prototype, "value").set;
  setter.call(el, value);
  el.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
  el.dispatchEvent(new Event("change", { bubbles: true }));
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
    cdp: CdpConnection, page: LoginPage, form: LoginForm, values: dict[FieldKind, str]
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
