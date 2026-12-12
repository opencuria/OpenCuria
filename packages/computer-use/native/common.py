"""Limits, AT-SPI names, role vocabulary and value types of the Linux driver."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import re
import sys
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, NamedTuple, TypeVar

import structlog

if TYPE_CHECKING:
    from typing_extensions import TypeGuard
    from Xlib.xobject.drawable import Window

T = TypeVar("T")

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


async def in_thread(function: Callable[..., T], *args: object) -> T:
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


def clean_text(value: object, *, multiline: bool = False) -> str:
    """Drop embedded-object placeholders and redundant whitespace."""
    if not value:
        return ""
    text = str(value).replace(OBJECT, " ")
    if multiline:
        return text.strip()  # all Unicode whitespace, e.g. no-break spaces
    return " ".join(text.split())


def shorten(value: str, limit: int = 300) -> str:
    """Cut long text and say how long it was."""
    if len(value) <= limit:
        return value
    return f"{value[:limit]}… ({len(value)} chars)"


def format_number(value: object) -> str:
    """Print a number compactly (``2.5``, ``3``); other values as they are."""
    if isinstance(value, (int, float, str, bytes)):
        with contextlib.suppress(ValueError):
            return f"{float(value):g}"
    return str(value)


MOUSE_BUTTONS = {"left": 1, "middle": 2, "right": 3, "l": 1, "m": 2, "r": 3}


def click_options(args: dict[str, Any]) -> tuple[int, int]:
    """Return the mouse button and click count a click request asks for."""
    button = MOUSE_BUTTONS.get(args.get("mouseButton", "left"))
    count = args.get("clickCount", 1)
    if button is None or not isinstance(count, int) or not 1 <= count <= 100:
        raise DriverError("INVALID_ARGUMENT", "Unsupported mouse button or click count")
    return button, count


class Request(NamedTuple):
    """One AT-SPI method call: the object, its interface, the method, arguments."""

    bus: str
    path: str
    interface: str
    method: str
    args: object = None
    signature: str | None = None


@dataclass(frozen=True)
class Click:
    """A pointer click at a screen position, with held keys and repetitions."""

    x: int
    y: int
    button: int = 1
    count: int = 1
    duration_ms: int = 0
    key: str | None = None


@dataclass(frozen=True)
class Pointer:
    """One pointer event at a screen position (``motion``, ``press``, ``release``).

    *target* is the window that receives synthetic events (the bound window
    when None); *real* sends real (XTEST) input instead.
    """

    x: int
    y: int
    kind: str
    button: int = 0
    state: int = 0
    target: Window | None = None
    real: bool = False


@dataclass
class Ref:
    """The AT-SPI identity of an element that was shown to the agent."""

    bus: str
    path: str
    role: str
    name: str


def _no_ids() -> dict[tuple[str, str], int]:
    return {}


def _no_refs() -> dict[int, Ref]:
    return {}


@dataclass
class BoundWindow:
    """A window identity, its AT-SPI root and its coordinate mapping."""

    window: Window
    identity: str = field(default_factory=lambda: uuid.uuid4().hex)
    root: tuple[str, str] | None = None
    ids: dict[tuple[str, str], int] = field(default_factory=_no_ids)
    refs: dict[int, Ref] = field(default_factory=_no_refs)
    ax_observed: bool = False
    # Window pixel = origin + screenshot coordinate * scale.
    transform: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
    mirror: dict[str, Any] | None = None
    cache: dict[str, Any] | None = None
    real_input: bool | None = None


def is_list(value: object) -> TypeGuard[list[Any]]:
    """Tell whether a JSON value is an array (the caller checks its items)."""
    return isinstance(value, list)


def state_bits(value: tuple[Any, ...] | Exception | None) -> int:
    """Return the state set of a GetState reply (two 32-bit words); none for a failure."""
    if isinstance(value, Exception) or not value:
        return 0
    words = value[0]
    return int(words[0]) | (int(words[1]) << 32 if len(words) > 1 else 0)


def has_state(states: int, name: str) -> bool:
    """Whether a state set contains the AT-SPI state *name*."""
    return bool(states & (1 << STATES[name]))


def role_name(name: object) -> str:
    """One name per role across toolkits."""
    text = str(name or "") or "unknown"
    return GTK4_ROLES.get(text, text)


def answered(value: object) -> bool:
    """Whether a batched request got a reply (no error, no timeout)."""
    return value is not None and not isinstance(value, Exception)
