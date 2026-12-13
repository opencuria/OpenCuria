"""The Linux desktop driver: session setup and request dispatch."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import math
import os
import re
import shlex
import subprocess
import tempfile
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from gi.repository import Gio, GLib
from Xlib import X, display

from actions import ActionMixin
from atspi import AtspiBus
from common import (
    MAX_INPUT_TEXT,
    BoundWindow,
    Click,
    DriverError,
    Pointer,
    click_options,
    has_state,
    in_thread,
    log,
)
from context import ContextMixin
from elements import ElementMixin
from files import FileMixin
from input_events import InputMixin
from observation import ObservationMixin
from popups import PopupMixin
from presentation import PresentationMixin
from tree import TreeMixin
from windows import WindowMixin

#: Processes of desktop sessions whose environment launched apps get.
SESSIONS = (
    b"xfce4-session", b"gnome-session", b"startplasma", b"lxsession",
    b"mate-session", b"cinnamon-session", b"lxqt-session",
)  # fmt: skip
SCROLL_BUTTONS = {
    "up": 4, "down": 5, "left": 6, "right": 7, "u": 4, "d": 5, "l": 6, "r": 7,
}  # fmt: skip

if TYPE_CHECKING:
    from typing import Awaitable, Callable, Dict

    from typing_extensions import TypeAlias

    #: An operation on the bound window that answers with data.
    Operation: TypeAlias = Callable[
        [BoundWindow, Dict[str, Any]], Awaitable[Dict[str, Any]]
    ]
    #: Input to the bound window.
    Action: TypeAlias = Callable[[BoundWindow, Dict[str, Any]], Awaitable[None]]
    #: An operation on the desktop's windows and apps, by its name.
    Inventory: TypeAlias = Callable[[str, Dict[str, Any]], Awaitable[Dict[str, Any]]]


def _session_environment(process: Path, display_name: str) -> dict[bytes, bytes] | None:
    """Return the environment of a desktop session process on *display_name*."""
    command = (process / "cmdline").read_bytes().split(b"\0")[0]
    if not any(name in command for name in SESSIONS):
        return None
    environment = dict(
        item.split(b"=", 1)
        for item in (process / "environ").read_bytes().split(b"\0")
        if b"=" in item
    )
    if environment.get(b"DISPLAY", b"").decode() != display_name:
        return None
    return environment


class LinuxDriver(
    WindowMixin,
    TreeMixin,
    ContextMixin,
    PresentationMixin,
    ElementMixin,
    ActionMixin,
    PopupMixin,
    ObservationMixin,
    InputMixin,
    FileMixin,
):
    """Execute desktop operations while retaining window and element identity."""

    def __init__(self) -> None:
        # Desktop apps use the session bus of the display's desktop session,
        # which can differ from the bus the runner started this process with.
        # Join it so launched apps and the accessibility bridge match.
        self.session_environment = self._discover_session_bus()
        self.connection = display.Display()
        self.root = self.connection.screen().root
        self.windows: dict[int, BoundWindow] = {}
        self.lock_fd: int | None = None
        self.execution_id = ""
        self.action_at = 0.0
        self.dirty = False
        self.touched: set[tuple[str, str]] = set()
        self.touch_focus = False
        self.toolkits: dict[str, str] = {}
        self.viewport: tuple[int, int, int, int] | None = None
        self.coord_types: dict[str, int] = {}
        self.extent_bound: BoundWindow | None = None
        self.next_element = 1
        self.generation = int(os.environ.get("OPENCURIA_CUA_GENERATION", "0"))
        self.max_dimension = min(
            7680, max(320, int(os.environ.get("OPENCURIA_CUA_MAX_DIMENSION", "2400")))
        )
        self.atspi: AtspiBus | None = None
        try:
            self._enable_accessibility()
            self.atspi = AtspiBus(self._atspi_addresses())
        except Exception as exc:  # noqa: BLE001 -- X11 remains usable without AT-SPI
            log.warning(
                "computer_use_accessibility_unavailable", error_type=type(exc).__name__
            )

    @staticmethod
    def _enable_accessibility() -> None:
        """Activate the display's bridge, including already-running sessions."""
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            for name in ("IsEnabled", "ScreenReaderEnabled"):
                bus.call_sync(
                    "org.a11y.Bus",
                    "/org/a11y/bus",
                    "org.freedesktop.DBus.Properties",
                    "Set",
                    GLib.Variant(
                        "(ssv)",
                        ("org.a11y.Status", name, GLib.Variant("b", value=True)),
                    ),
                    None,
                    Gio.DBusCallFlags.NONE,
                    1000,
                    None,
                )
        except Exception as exc:  # noqa: BLE001 -- X11 remains usable without a bridge
            log.warning(
                "computer_use_accessibility_activation_failed",
                error_type=type(exc).__name__,
            )

    def _atspi_addresses(self) -> list[str]:
        """Where applications look for the accessibility bus, in libatspi order.

        AT_SPI_BUS_ADDRESS, the display's AT_SPI_BUS root property, the session.
        """
        addresses: list[str] = []
        if os.environ.get("AT_SPI_BUS_ADDRESS"):
            addresses.append(os.environ["AT_SPI_BUS_ADDRESS"])
        with contextlib.suppress(Exception):
            value = self._text_property(self.root, "AT_SPI_BUS")
            if value and value.strip("\0 "):
                addresses.append(value.strip("\0 "))
        return addresses

    @staticmethod
    def _discover_session_bus() -> dict[str, str]:
        """Join the session bus of this display's desktop session, if any.

        Returns that session's environment for launching apps.
        """
        current_display = os.environ.get("DISPLAY", "")
        for process in Path("/proc").iterdir():
            if not process.name.isdigit():
                continue
            try:
                environment = _session_environment(process, current_display)
                address = (environment or {}).get(b"DBUS_SESSION_BUS_ADDRESS", b"")
                address_text = address.decode()
            except (OSError, ValueError, UnicodeDecodeError):
                continue
            if environment is not None and address_text:
                os.environ["DBUS_SESSION_BUS_ADDRESS"] = address_text
                return {
                    key.decode(errors="replace"): value.decode(errors="replace")
                    for key, value in environment.items()
                }
        return {}

    def _launch_environment(self) -> dict[str, str] | None:
        """Apps start like ones the user opens from the desktop.

        With the session's environment (home, language, XDG settings), on this
        display.
        """
        session = getattr(self, "session_environment", None)
        if not session:
            return None
        environment = dict(session)
        for key in ("DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS"):
            if os.environ.get(key):
                environment[key] = os.environ[key]
        environment.pop("NO_AT_BRIDGE", None)
        return environment

    async def dispatch(self, op: str, args: dict[str, Any]) -> dict[str, Any]:
        """Execute one validated operation and return plain JSON data."""
        if op == "begin":
            return self._begin(args)
        if op == "end":
            self.end()
            return {}
        if not self.execution_id:
            raise DriverError(
                "EXECUTION_ENDED", "Native operation requires an active execution"
            )
        inventory = self._inventory_operations().get(op)
        if inventory is not None:
            return await inventory(op, args)
        bound = self._bound(args)
        operation = self._window_operations().get(op)
        if operation is not None:
            return await operation(bound, args)
        action = self._input_operations().get(op)
        if action is None:
            raise DriverError(
                "UNKNOWN_OPERATION", "Unsupported native desktop operation"
            )
        await action(bound, args)
        # Input without an element (keys, coordinates) changes what has focus.
        self._mark(focus=args.get("elementId") is None)
        return {}

    def _inventory_operations(self) -> dict[str, Inventory]:
        """Operations on the desktop's windows and apps (no bound window)."""
        return {
            "launch_app": self._launch_app,
            "windows": self._inventory,
            "apps": self._inventory,
            "inventory": self._inventory,
            "bind": self._bind_window,
        }

    def _window_operations(self) -> dict[str, Operation]:
        """Operations on the bound window that answer with data."""
        return {
            "state": self._state,
            "bounds": self._bounds,
            "activate": self._activate_window,
            "set_value": self._set_value_operation,
            "type_characters": self._type_characters_operation,
            "choose_files": self._choose_files_operation,
            "drop_files": self._drop_files_operation,
        }

    def _input_operations(self) -> dict[str, Action]:
        """Input to the bound window, answered with nothing."""
        return {
            "press_key": self._press_key,
            "click": self._click_operation,
            "hover": self._hover,
            "focus": self._focus_operation,
            "secondary": self._secondary,
            "type_text": self._type_text,
            "select_text": self._select_text_operation,
            "scroll": self._scroll,
            "scroll_into_view": self._scroll_into_view,
            "drag": self._drag,
        }

    def _begin(self, args: dict[str, Any]) -> dict[str, Any]:
        """Own the desktop for one execution and start listening for events."""
        if self.execution_id:
            raise DriverError("BUSY", "A native execution is already active")
        name = os.environ.get("DISPLAY", "none").replace("/", "_").replace(":", "_")
        descriptor = os.open(
            os.path.join(
                tempfile.gettempdir(), f"opencuria-cua-{os.getuid()}-{name}.lock"
            ),
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
        )
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(descriptor)
            raise DriverError(
                "DESKTOP_BUSY", "Another automation owns this desktop"
            ) from exc
        self.lock_fd = descriptor
        self.execution_id = str(args.get("executionId") or "")
        if self.atspi is not None and not self.atspi.listening:
            for bound in self.windows.values():
                bound.cache = None
                bound.mirror = None
            try:
                self.atspi.listen()
            except Exception as exc:  # noqa: BLE001 -- settle uses a fixed wait
                log.warning(
                    "computer_use_events_unavailable", error_type=type(exc).__name__
                )
        return {}

    async def _launch_app(self, _op: str, args: dict[str, Any]) -> dict[str, Any]:
        name = args.get("app")
        if not isinstance(name, str) or not name:
            raise DriverError("INVALID_ARGUMENT", "An app inventory ID is required")
        app = (
            Gio.DesktopAppInfo.new_from_filename(name)
            if name.startswith("/")
            else Gio.DesktopAppInfo.new(name)
        )
        if app is None:
            raise DriverError("APP_UNAVAILABLE", f"Application {name} is unavailable")
        await self._launch(app)
        self._mark()
        return {}

    async def _inventory(self, op: str, _args: dict[str, Any]) -> dict[str, Any]:
        await self._settle(None)
        screen = self.root.get_geometry()
        # Leave out tooltips and the window manager's off-screen helpers.
        windows = [
            public
            for public in map(self._public_window, self._list_windows())
            if public["window_type"] not in {"tooltip", "dnd"}
            and public["width"] > 2
            and public["height"] > 2
            and public["x"] < screen.width
            and public["y"] < screen.height
            and public["x"] + public["width"] > 0
            and public["y"] + public["height"] > 0
        ]
        if op == "windows":
            return {"items": windows}
        apps = self._apps(windows)
        return {"items": apps} if op == "apps" else {"apps": apps, "browsers": []}

    async def _bind_window(self, _op: str, args: dict[str, Any]) -> dict[str, Any]:
        identifier = args.get("windowId")
        if not isinstance(identifier, int) or identifier not in {
            w["id"] for w in self._list_windows()
        }:
            raise DriverError(
                "WINDOW_CLOSED", "Window is not present in the current inventory"
            )
        return {"identity": self._bind(identifier).identity}

    async def _state(self, bound: BoundWindow, args: dict[str, Any]) -> dict[str, Any]:
        await self._settle(bound)
        result: dict[str, Any] = {}
        if args.get("text"):
            result.update(await self._tree(bound, args))
        if args.get("image"):
            region = args.get("region")
            if isinstance(region, int) and not isinstance(region, bool):
                args = {
                    **args,
                    "region": self._to_window(
                        bound, self._extents(self._lookup(bound, region), bound)
                    ),
                }
            result.update(self._capture(bound, args))
        return result

    async def _bounds(self, bound: BoundWindow, args: dict[str, Any]) -> dict[str, Any]:
        # Bounds serve coordinate input: bring the element into view first.
        ref = self._lookup(bound, args.get("elementId"))
        with contextlib.suppress(DriverError):
            await self._visible_center(bound, ref)
        return self._to_screenshot(bound, self._extents(ref, bound))

    async def _activate_window(
        self, bound: BoundWindow, _args: dict[str, Any]
    ) -> dict[str, Any]:
        self._request_activation(bound.window)
        bound.window.set_input_focus(X.RevertToParent, X.CurrentTime)
        self.connection.sync()
        await asyncio.sleep(0.15)
        self._require_focus(bound)
        self._mark()
        return {}

    async def _set_value_operation(
        self, bound: BoundWindow, args: dict[str, Any]
    ) -> dict[str, Any]:
        result = await self._set_value(
            bound, self._ref(bound, args.get("elementId")), args.get("value")
        )
        self._mark()
        return result

    async def _type_characters_operation(
        self, bound: BoundWindow, args: dict[str, Any]
    ) -> dict[str, Any]:
        text = args.get("text")
        if not isinstance(text, str) or len(text.encode()) > MAX_INPUT_TEXT:
            raise DriverError("INVALID_ARGUMENT", "Printable text is required")
        sent = await self._type_characters(bound, text)
        self._mark()
        return {"charactersSent": sent}

    async def _choose_files_operation(
        self, bound: BoundWindow, args: dict[str, Any]
    ) -> dict[str, Any]:
        result = await self._choose_files(bound, args)
        self._mark()
        return result

    async def _drop_files_operation(
        self, bound: BoundWindow, args: dict[str, Any]
    ) -> dict[str, Any]:
        paths = self._paths(args.get("paths"))
        if args.get("elementId") is not None:
            x, y = await self._visible_center(
                bound, self._ref(bound, args["elementId"])
            )
        else:
            x, y = self._point(bound, args)
        result = await in_thread(self._drop_files, bound, x, y, paths)
        self._mark()
        return result

    async def _press_key(self, bound: BoundWindow, args: dict[str, Any]) -> None:
        repeat = args.get("repeat", 1)
        if not isinstance(repeat, int) or not 1 <= repeat <= 100:
            raise DriverError("INVALID_ARGUMENT", "repeat must be between 1 and 100")
        for _ in range(repeat):
            await self._press(bound, args.get("key", ""), args.get("durationMs", 25))

    async def _click_operation(self, bound: BoundWindow, args: dict[str, Any]) -> None:
        if args.get("elementId") is not None:
            await self._click_element(bound, self._ref(bound, args["elementId"]), args)
            return
        x, y = self._point(bound, args)
        button, count = click_options(args)
        await self._click(
            bound,
            Click(x, y, button, count, args.get("durationMs", 0), args.get("key")),
        )

    async def _hover(self, bound: BoundWindow, args: dict[str, Any]) -> None:
        if args.get("elementId") is not None:
            x, y = await self._visible_point(bound, self._ref(bound, args["elementId"]))
        else:
            x, y = self._point(bound, args)
        target = self._pointer_target(bound, x, y)
        await self._activate(bound)
        self._send_pointer(bound, Pointer(x, y, "motion", target=target))

    async def _focus_operation(self, bound: BoundWindow, args: dict[str, Any]) -> None:
        await self._focus(bound, self._ref(bound, args.get("elementId")))

    async def _secondary(self, bound: BoundWindow, args: dict[str, Any]) -> None:
        ref = self._ref(bound, args.get("elementId"))
        wanted = str(args.get("action", "")).casefold()
        actions = self._info(ref)["actions"]
        lowered = [action.casefold() for action in actions]
        if wanted not in lowered:
            raise DriverError(
                "UNSUPPORTED_ACTION",
                f"Element {args.get('elementId')} has no action {args.get('action')!r}; available: "
                + (", ".join(a for a in actions if a) or "none"),
            )
        if not self._do_action(ref, lowered.index(wanted)):
            raise DriverError("ACTION_FAILED", "Accessibility action was rejected")

    async def _type_text(self, bound: BoundWindow, args: dict[str, Any]) -> None:
        text = args.get("text")
        if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_INPUT_TEXT:
            raise DriverError(
                "INVALID_ARGUMENT", "Text must be a string of at most 64 KiB"
            )
        if args.get("elementId") is None:
            await self._paste_text(bound, text)
            return
        ref = self._ref(bound, args["elementId"])
        info = self._info(ref)
        if "EditableText" in info["interfaces"] and "Text" in info["interfaces"]:
            self._insert(ref, text)
            return
        if not has_state(info["states"], "editable"):
            raise DriverError("UNSUPPORTED_ACTION", "Selected element is not editable")
        # Chromium exposes editable web fields without EditableText.
        await self._focus(bound, ref)
        await self._paste_text(bound, text)

    async def _select_text_operation(
        self, bound: BoundWindow, args: dict[str, Any]
    ) -> None:
        await self._select_text(bound, self._ref(bound, args.get("elementId")), args)

    async def _scroll(self, bound: BoundWindow, args: dict[str, Any]) -> None:
        if args.get("elementId") is not None:
            # Scroll inside the visible part of the element: the center of
            # a long document or list usually lies outside the window.
            x, y = await self._visible_point(bound, self._ref(bound, args["elementId"]))
        else:
            x, y = self._point(bound, args)
        button = SCROLL_BUTTONS.get(args.get("direction", ""))
        pixels = args.get("pixels", 300)
        if (
            button is None
            or not isinstance(pixels, (int, float))
            or isinstance(pixels, bool)
            or not math.isfinite(pixels)
            or not 1 <= pixels <= 100000
        ):
            raise DriverError(
                "INVALID_ARGUMENT",
                "Scroll requires a direction and 1..100000 pixels",
            )
        for _ in range(min(1000, max(1, int(pixels // 40)))):
            await self._click(bound, Click(x, y, button))

    async def _scroll_into_view(self, bound: BoundWindow, args: dict[str, Any]) -> None:
        ref = self._ref(bound, args.get("elementId"))
        if await self._bring_into_view(bound, ref) is None:
            raise DriverError(
                "ACTION_FAILED", "The application could not scroll to the element"
            )

    async def _drag_point(
        self, bound: BoundWindow, args: dict[str, Any], key: str
    ) -> tuple[int, int]:
        """Where a drag starts (*key* "from") or ends ("to")."""
        if args.get(f"{key}ElementId") is not None:
            return await self._visible_center(
                bound, self._ref(bound, args[f"{key}ElementId"])
            )
        return self._point(bound, args, key)

    def _drag_start(self, bound: BoundWindow, args: dict[str, Any]) -> tuple[int, int]:
        """Return the source element's center again.

        Showing the target may have scrolled the source away.
        """
        source = self._ref(bound, args["fromElementId"])
        x, y, width, height = self._extents(source, bound)
        wx, wy, ww, wh = self._geometry(bound.window)
        start = (x + width // 2, y + height // 2)
        if not (wx <= start[0] < wx + ww and wy <= start[1] < wy + wh):
            raise DriverError(
                "ACTION_FAILED",
                "The drag source and target are not visible together; "
                "enlarge the window or scroll so that both show",
            )
        return start

    async def _drag(self, bound: BoundWindow, args: dict[str, Any]) -> None:
        start = await self._drag_point(bound, args, "from")
        end = await self._drag_point(bound, args, "to")
        if args.get("fromElementId") is not None:
            start = self._drag_start(bound, args)
        # Native drag and drop (GTK, Qt) grabs the pointer and follows the
        # real one; web pages take synthetic events.
        root = bound.root
        toolkit = self._toolkit(root[0]) if root and self.atspi else ""
        real = any(name in toolkit for name in ("gtk", "gail", "qt"))
        await self._activate(bound, real=real)
        try:
            self._send_pointer(bound, Pointer(*start, "motion", real=real))
            self._send_pointer(bound, Pointer(*start, "press", 1, real=real))
            await asyncio.sleep(0.1 if real else 0)
            for step in range(1, 21):
                self._send_pointer(
                    bound,
                    Pointer(
                        round(start[0] + (end[0] - start[0]) * step / 20),
                        round(start[1] + (end[1] - start[1]) * step / 20),
                        "motion",
                        state=X.Button1Mask,
                        real=real,
                    ),
                )
                await asyncio.sleep(0.03 if real else 0.01)
            if real:
                # Let the drop target take the position before the drop.
                await asyncio.sleep(0.3)
                self._send_pointer(bound, Pointer(*end, "motion", real=True))
                await asyncio.sleep(0.1)
        finally:
            self._send_pointer(
                bound, Pointer(*end, "release", 1, X.Button1Mask, real=real)
            )

    @staticmethod
    def _spawn(
        arguments: list[str], environment: dict[str, str] | None, log_file: IO[bytes]
    ) -> subprocess.Popen[bytes]:
        """Start an app detached: asyncio would kill it when this driver exits."""
        return subprocess.Popen(  # noqa: S603 -- the argv of an installed desktop entry, no shell
            arguments,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=log_file,
            start_new_session=True,
            close_fds=True,
        )

    @staticmethod
    async def _exit_code(
        process: subprocess.Popen[bytes], seconds: float
    ) -> int | None:
        """Return the process's exit code, or None while it runs after *seconds*."""
        try:
            return await in_thread(process.wait, seconds)
        except subprocess.TimeoutExpired:
            return None

    async def _launch(self, app: Gio.DesktopAppInfo) -> None:
        """Start a desktop entry and report an immediate failure with its reason."""
        command = re.sub(r"%[fFuUdDnNickvm]", "", app.get_commandline() or "").strip()
        if not command or app.get_boolean("DBusActivatable"):
            app.launch([], None)
            return
        arguments = shlex.split(command)
        for attempt in range(2):
            with tempfile.TemporaryFile() as log_file:
                process = await in_thread(
                    self._spawn, arguments, self._launch_environment(), log_file
                )
                code = await self._exit_code(process, 2.5)
                if code is None or code == 0:
                    # Still running (the window will appear), or handed over to
                    # an already running instance.
                    return
                log_file.seek(0)
                errors = log_file.read()[-4000:].decode("utf-8", errors="replace")
            if attempt == 0 and os.geteuid() == 0 and "--no-sandbox" in errors:
                # Chromium-based apps refuse to run as root without this flag;
                # the workspace VM is the isolation boundary.
                arguments.append("--no-sandbox")
                continue
            reason = " ".join(
                line.strip() for line in errors.splitlines()[-3:] if line.strip()
            )
            raise DriverError(
                "APP_FAILED",
                f"{app.get_name()} exited with code {code} right after starting"
                + (f": {reason[:400]}" if reason else ""),
            )

    async def pump_events(self) -> None:
        """Drain accessibility events between requests so caches stay accurate."""
        while True:
            await asyncio.sleep(0.25)
            if self.atspi is not None and self.atspi.listening:
                with contextlib.suppress(Exception):
                    self.atspi.pump()
