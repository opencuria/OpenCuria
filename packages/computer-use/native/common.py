"""Limits, AT-SPI names, role vocabulary and value types of the Linux driver."""

from __future__ import annotations

import asyncio
import contextvars
import functools
import re
import sys
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

import structlog

MAX_LINE = 1024 * 1024
MAX_INPUT_TEXT = 64 * 1024
# Queries must see far-down elements of long pages; printing is capped apart.
DEFAULT_MAX_NODES = 20000
HARD_MAX_NODES = 20000
MAX_DEPTH = 64
MAX_VALUE = 16000
MAX_CHILDREN = 3000
MIRROR_MAX_AGE = 90.0
BATCH = 1500
ACC = "org.a11y.atspi.Accessible"
ACTION = "org.a11y.atspi.Action"
COMPONENT = "org.a11y.atspi.Component"
TEXT = "org.a11y.atspi.Text"
EDITABLE = "org.a11y.atspi.EditableText"
VALUE = "org.a11y.atspi.Value"
SELECTION = "org.a11y.atspi.Selection"
PROPERTIES = "org.freedesktop.DBus.Properties"
REGISTRY = "org.a11y.atspi.Registry"
ROOT = "/org/a11y/atspi/accessible/root"
SCREEN = 0
WINDOW = 1
SCROLL_ANYWHERE = 6
LABELLED_BY = 2
OBJECT = "\ufffc"
STATES = {
    "active": 1, "armed": 2, "busy": 3, "checked": 4, "collapsed": 5,
    "defunct": 6, "editable": 7, "enabled": 8, "expandable": 9,
    "expanded": 10, "focusable": 11, "focused": 12, "modal": 16,
    "multi_line": 17, "multiselectable": 18, "pressed": 20, "selectable": 22,
    "selected": 23, "sensitive": 24, "showing": 25, "visible": 30,
    "manages_descendants": 31, "indeterminate": 32, "required": 33, "invalid": 36,
    "is_default": 39, "checkable": 41, "has_popup": 42, "read_only": 43,
}  # fmt: skip
STATE_NAMES = tuple((name.replace("_", "-"), bit) for name, bit in STATES.items())
STRUCTURE_EVENTS = {
    "ChildrenChanged", "LoadComplete", "Reload", "RowInserted", "RowDeleted",
    "RowReordered", "ModelChanged", "VisibleDataChanged",
}  # fmt: skip
CONTAINERS = {"panel", "filler", "section", "generic", "group", "unknown", "invalid"}
# GTK 4 names roles after ARIA; the rest of the desktop uses ATK's names.
GTK4_ROLES = {
    "checkbox": "check box", "radio": "radio button", "img": "image",
    "menu item checkbox": "check menu item", "menu item radio": "radio menu item",
    "text box": "text", "scrollbar": "scroll bar", "tab": "page tab",
    "tab list": "page tab list", "toolbar": "tool bar", "tooltip": "tool tip",
    "grid cell": "table cell", "tree grid": "tree table", "status": "status bar",
    "application": "frame",
}  # fmt: skip
TEXT_ROLES = {"text", "static", "label", "caption"}
STATIC_ROLES = TEXT_ROLES | {"paragraph", "heading", "separator", "notification"}
FIELD_ROLES = {
    "entry", "text", "password text", "spin button", "spin box", "combo box", "terminal",
    "document text", "editbar", "search box",
}  # fmt: skip
INTERACTIVE_ROLES = {
    "push button", "button", "toggle button", "check box", "radio button",
    "entry", "password text", "link", "menu item", "check menu item",
    "radio menu item", "combo box", "slider", "spin button", "scroll bar",
    "page tab", "tree item", "list item", "menu", "switch", "spin box",
}  # fmt: skip
CONTEXT_ROLES = {
    "push button", "button", "toggle button", "check box", "radio button",
    "entry", "password text", "text", "spin button", "spin box", "combo box", "slider",
    "link", "switch", "menu item", "check menu item", "radio menu item",
    "image", "icon",
}  # fmt: skip
DEFAULT_VERBS = {
    "press", "click", "activate", "select", "jump", "open", "check", "uncheck",
    "toggle", "expand or contract", "switch",
}  # fmt: skip
OPTION_ROLES = {
    "menu item", "check menu item", "radio menu item", "list item", "option",
    "tree item", "table cell", "page tab",
}  # fmt: skip
CELL_ROLES = {"table cell", "cell", "grid cell"}
# Inline formatting of web text: shown through their content only.
INLINE_ROLES = {
    "superscript", "subscript", "emphasis", "strong", "mark", "content deletion",
    "content insertion", "code", "time", "abbreviation", "description value",
}  # fmt: skip
SCROLLING_ROLES = {
    "scroll pane", "table", "tree table", "tree", "list", "list box", "viewport",
    "document web", "document frame", "layered pane", "grid",
}  # fmt: skip
FOLDING_ROLES = {"menu", "combo box", "menu button"}
REGION_ROLES = {
    "table", "tree table", "tree", "list", "list box", "form", "dialog", "alert",
    "menu", "menu bar", "tool bar", "page tab list", "grid", "landmark",
    "document web", "document frame", "panel", "scroll pane",
}  # fmt: skip
TOGGLE_ROLES = {
    "check box",
    "radio button",
    "switch",
    "toggle button",
    "check menu item",
}
ROW_ROLES = {"table row", "row"}
TABLE_ROLES = {"table", "tree table", "grid"}
HEADER_ROLES = {"column header", "table column header"}
GENERIC_ACTIONS = {"", "dodefault", "clickancestor", "click ancestor"}
IGNORED_ACTIONS = GENERIC_ACTIONS | {"showcontextmenu", "scrolltovisible"}
CLICK_ACTIONS = (
    "click", "press", "jump", "open", "toggle", "check", "uncheck", "select",
    "activate", "expand or contract", "expand", "collapse", "switch",
)  # fmt: skip
ACCEPT_NAMES = re.compile(
    r"^(_?open|_?select|upload|choose|ok|_?öffnen|auswählen|hochladen|wählen|"
    r"ouvrir|abrir|apri|openen|insert|attach)$",
    re.IGNORECASE,
)
FILE_DIALOG_TITLE = re.compile(
    r"open|upload|file|select|choose|datei|öffnen|hochladen|auswählen|ouvrir|abrir",
    re.IGNORECASE,
)

structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=sys.stderr))
log = structlog.get_logger(__name__)


class DriverError(Exception):
    """A bounded, actionable desktop error."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


async def in_thread(function: Callable[..., Any], *args: Any) -> Any:
    """Run a blocking call in the default executor with the caller's context.

    ``asyncio.to_thread`` does the same from Python 3.9 on; guests may run 3.8.
    """
    loop = asyncio.get_running_loop()
    call = functools.partial(contextvars.copy_context().run, function, *args)
    return await loop.run_in_executor(None, call)


def without_prefix(text: str, prefix: str) -> str:
    """``text.removeprefix(prefix)``, which needs Python 3.9."""
    return text[len(prefix) :] if prefix and text.startswith(prefix) else text


def without_suffix(text: str, suffix: str) -> str:
    """``text.removesuffix(suffix)``, which needs Python 3.9."""
    return text[: -len(suffix)] if suffix and text.endswith(suffix) else text


def _clean(value: Any, *, multiline: bool = False) -> str:
    """Drop embedded-object placeholders and redundant whitespace."""
    if not value:
        return ""
    text = str(value).replace(OBJECT, " ")
    if multiline:
        return text.strip()  # all Unicode whitespace, e.g. no-break spaces
    return " ".join(text.split())


def _short(value: str, limit: int = 300) -> str:
    if len(value) <= limit:
        return value
    return f"{value[:limit]}… ({len(value)} chars)"


def _number(value: Any) -> str:
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value)


@dataclass
class Ref:
    """The AT-SPI identity of an element that was shown to the agent."""

    bus: str
    path: str
    role: str
    name: str


@dataclass
class BoundWindow:
    """A window identity, its AT-SPI root and its coordinate mapping."""

    window: Any
    identity: str = field(default_factory=lambda: uuid.uuid4().hex)
    root: tuple[str, str] | None = None
    ids: dict[tuple[str, str], int] = field(default_factory=dict)
    refs: dict[int, Ref] = field(default_factory=dict)
    ax_observed: bool = False
    # Window pixel = origin + screenshot coordinate * scale.
    transform: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
    mirror: dict[str, Any] | None = None
    cache: dict[str, Any] | None = None
    real_input: bool | None = None


def _states(value: Any) -> int:
    if isinstance(value, Exception) or not value:
        return 0
    words = value[0]
    return int(words[0]) | (int(words[1]) << 32 if len(words) > 1 else 0)


def _has(states: int, name: str) -> bool:
    return bool(states & (1 << STATES[name]))


def _role(name: Any) -> str:
    """One name per role across toolkits."""
    text = str(name or "") or "unknown"
    return GTK4_ROLES.get(text, text)


def _ok(value: Any) -> bool:
    return value is not None and not isinstance(value, Exception)
