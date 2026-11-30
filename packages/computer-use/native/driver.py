"""The Linux desktop driver: session setup and request dispatch."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import math
import os
import re
import time
from typing import Any

from Xlib import X, display, protocol

from actions import ActionMixin
from atspi import AtspiBus
from common import ACTION, MAX_INPUT_TEXT, BoundWindow, DriverError, _has, log
from context import ContextMixin
from elements import ElementMixin
from files import FileMixin
from input_events import InputMixin
from observation import ObservationMixin
from popups import PopupMixin
from presentation import PresentationMixin
from tree import TreeMixin
from windows import WindowMixin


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
        except Exception as exc:  # noqa: BLE001 - X11 remains usable without AT-SPI
            log.warning(
                "computer_use_accessibility_unavailable", error_type=type(exc).__name__
            )

    @staticmethod
    def _enable_accessibility() -> None:
        """Activate the display's bridge, including already-running sessions."""
        from gi.repository import Gio, GLib

        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            for name in ("IsEnabled", "ScreenReaderEnabled"):
                bus.call_sync(
                    "org.a11y.Bus",
                    "/org/a11y/bus",
                    "org.freedesktop.DBus.Properties",
                    "Set",
                    GLib.Variant(
                        "(ssv)", ("org.a11y.Status", name, GLib.Variant("b", True))
                    ),
                    None,
                    Gio.DBusCallFlags.NONE,
                    1000,
                    None,
                )
        except Exception as exc:  # noqa: BLE001 - X11 remains usable without a bridge
            log.warning(
                "computer_use_accessibility_activation_failed",
                error_type=type(exc).__name__,
            )

    def _atspi_addresses(self) -> list[str]:
        """Where applications look for the accessibility bus, in libatspi order:
        AT_SPI_BUS_ADDRESS, the display's AT_SPI_BUS root property, the session."""
        addresses = []
        if os.environ.get("AT_SPI_BUS_ADDRESS"):
            addresses.append(os.environ["AT_SPI_BUS_ADDRESS"])
        with contextlib.suppress(Exception):
            value = self._property(self.root, "AT_SPI_BUS")
            if isinstance(value, bytes):
                value = value.decode("utf-8", errors="replace")
            if isinstance(value, str) and value.strip("\0 "):
                addresses.append(value.strip("\0 "))
        return addresses

    @staticmethod
    def _discover_session_bus() -> dict[str, str]:
        """Join the session bus of this display's desktop session, if any, and
        return that session's environment for launching apps."""
        from pathlib import Path

        current_display = os.environ.get("DISPLAY", "")
        sessions = (
            b"xfce4-session", b"gnome-session", b"startplasma", b"lxsession",
            b"mate-session", b"cinnamon-session", b"lxqt-session",
        )  # fmt: skip
        for process in Path("/proc").iterdir():
            if not process.name.isdigit():
                continue
            try:
                command = (process / "cmdline").read_bytes().split(b"\0")[0]
                if not any(name in command for name in sessions):
                    continue
                environment = dict(
                    item.split(b"=", 1)
                    for item in (process / "environ").read_bytes().split(b"\0")
                    if b"=" in item
                )
                if environment.get(b"DISPLAY", b"").decode() != current_display:
                    continue
                address = environment.get(b"DBUS_SESSION_BUS_ADDRESS", b"").decode()
                if address:
                    os.environ["DBUS_SESSION_BUS_ADDRESS"] = address
                    return {
                        key.decode(errors="replace"): value.decode(errors="replace")
                        for key, value in environment.items()
                    }
            except (OSError, ValueError, UnicodeDecodeError):
                continue
        return {}

    def _launch_environment(self) -> dict[str, str] | None:
        """Apps start like ones the user opens from the desktop: with the
        session's environment (home, language, XDG settings), on this display."""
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
            if self.execution_id:
                raise DriverError("BUSY", "A native execution is already active")
            name = os.environ.get("DISPLAY", "none").replace("/", "_").replace(":", "_")
            descriptor = os.open(
                f"/tmp/opencuria-cua-{os.getuid()}-{name}.lock",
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
                except Exception as exc:  # noqa: BLE001 - settle falls back to a fixed wait
                    log.warning(
                        "computer_use_events_unavailable", error_type=type(exc).__name__
                    )
            return {}
        if op == "end":
            self.end()
            return {}
        if not self.execution_id:
            raise DriverError(
                "EXECUTION_ENDED", "Native operation requires an active execution"
            )
        if op == "launch_app":
            from gi.repository import Gio

            name = args.get("app")
            if not isinstance(name, str) or not name:
                raise DriverError("INVALID_ARGUMENT", "An app inventory ID is required")
            app = (
                Gio.DesktopAppInfo.new_from_filename(name)
                if name.startswith("/")
                else Gio.DesktopAppInfo.new(name)
            )
            if app is None:
                raise DriverError(
                    "APP_UNAVAILABLE", f"Application {name} is unavailable"
                )
            await self._launch(app)
            self._mark()
            return {}
        if op in {"windows", "apps", "inventory"}:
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
        if op == "bind":
            identifier = args.get("windowId")
            if identifier not in {w["id"] for w in self._list_windows()}:
                raise DriverError(
                    "WINDOW_CLOSED", "Window is not present in the current inventory"
                )
            return {"identity": self._bind(identifier).identity}
        bound = self._bound(args)
        if op == "state":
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
        if op == "bounds":
            # Bounds serve coordinate input: bring the element into view first.
            ref = self._lookup(bound, args.get("elementId"))
            with contextlib.suppress(DriverError):
                await self._visible_center(bound, ref)
            return self._to_screenshot(bound, self._extents(ref, bound))
        if op == "activate":
            bound.window.configure(stack_mode=X.Above)
            self.root.send_event(
                protocol.event.ClientMessage(
                    window=bound.window,
                    client_type=self.connection.intern_atom("_NET_ACTIVE_WINDOW"),
                    data=(32, [2, X.CurrentTime, 0, 0, 0]),
                ),
                event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask,
            )
            bound.window.set_input_focus(X.RevertToParent, X.CurrentTime)
            self.connection.sync()
            await asyncio.sleep(0.15)
            self._require_focus(bound)
            self._mark()
            return {}
        if op == "press_key":
            repeat = args.get("repeat", 1)
            if not isinstance(repeat, int) or not 1 <= repeat <= 100:
                raise DriverError(
                    "INVALID_ARGUMENT", "repeat must be between 1 and 100"
                )
            for _ in range(repeat):
                await self._press(
                    bound, args.get("key", ""), args.get("durationMs", 25)
                )
        elif op == "click":
            if args.get("elementId") is not None:
                await self._click_element(
                    bound, self._ref(bound, args["elementId"]), args
                )
            else:
                x, y = self._point(bound, args)
                button = {
                    "left": 1,
                    "middle": 2,
                    "right": 3,
                    "l": 1,
                    "m": 2,
                    "r": 3,
                }.get(args.get("mouseButton", "left"))
                count = args.get("clickCount", 1)
                if (
                    button is None
                    or not isinstance(count, int)
                    or not 1 <= count <= 100
                ):
                    raise DriverError(
                        "INVALID_ARGUMENT", "Unsupported mouse button or click count"
                    )
                await self._click(
                    bound,
                    x,
                    y,
                    button,
                    count,
                    args.get("durationMs", 0),
                    args.get("key"),
                )
        elif op == "hover":
            if args.get("elementId") is not None:
                x, y = await self._visible_point(
                    bound, self._ref(bound, args["elementId"])
                )
            else:
                x, y = self._point(bound, args)
            target = self._pointer_target(bound, x, y)
            self._send_pointer(bound, x, y, "motion", target=target)
        elif op == "focus":
            await self._focus(bound, self._ref(bound, args.get("elementId")))
        elif op == "secondary":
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
            if not self.atspi.call(
                ref.bus, ref.path, ACTION, "DoAction", (lowered.index(wanted),), "(i)"
            )[0]:
                raise DriverError("ACTION_FAILED", "Accessibility action was rejected")
        elif op == "type_text":
            text = args.get("text")
            if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_INPUT_TEXT:
                raise DriverError(
                    "INVALID_ARGUMENT", "Text must be a string of at most 64 KiB"
                )
            if args.get("elementId") is not None:
                ref = self._ref(bound, args["elementId"])
                info = self._info(ref)
                if (
                    "EditableText" not in info["interfaces"]
                    or "Text" not in info["interfaces"]
                ):
                    if not _has(info["states"], "editable"):
                        raise DriverError(
                            "UNSUPPORTED_ACTION", "Selected element is not editable"
                        )
                    # Chromium exposes editable web fields without EditableText.
                    ref = await self._focus(bound, ref)
                    await self._paste_text(bound, text)
                else:
                    self._insert(ref, text)
            else:
                await self._paste_text(bound, text)
        elif op == "set_value":
            result = await self._set_value(
                bound, self._ref(bound, args.get("elementId")), args.get("value")
            )
            self._mark()
            return result
        elif op == "select_text":
            await self._select_text(
                bound, self._ref(bound, args.get("elementId")), args
            )
        elif op == "type_characters":
            text = args.get("text")
            if not isinstance(text, str) or len(text.encode()) > MAX_INPUT_TEXT:
                raise DriverError("INVALID_ARGUMENT", "Printable text is required")
            sent = await self._type_characters(bound, text)
            self._mark()
            return {"charactersSent": sent}
        elif op == "scroll":
            if args.get("elementId") is not None:
                # Scroll inside the visible part of the element: the center of
                # a long document or list usually lies outside the window.
                x, y = await self._visible_point(
                    bound, self._ref(bound, args["elementId"])
                )
            else:
                x, y = self._point(bound, args)
            button = {
                "up": 4,
                "down": 5,
                "left": 6,
                "right": 7,
                "u": 4,
                "d": 5,
                "l": 6,
                "r": 7,
            }.get(args.get("direction"))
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
                await self._click(bound, x, y, button)
        elif op == "scroll_into_view":
            ref = self._ref(bound, args.get("elementId"))
            if await self._bring_into_view(bound, ref) is None:
                raise DriverError(
                    "ACTION_FAILED", "The application could not scroll to the element"
                )
        elif op == "drag":
            points = []
            for key in ("from", "to"):
                if args.get(f"{key}ElementId") is not None:
                    points.append(
                        await self._visible_center(
                            bound, self._ref(bound, args[f"{key}ElementId"])
                        )
                    )
                else:
                    points.append(self._point(bound, args, key))
            start, end = points
            if args.get("fromElementId") is not None:
                # Showing the target may have scrolled the source away.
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
            # Native drag and drop (GTK, Qt) grabs the pointer and follows the
            # real one; web pages take synthetic events.
            root = bound.root
            toolkit = self._toolkit(root[0]) if root and self.atspi else ""
            real = any(name in toolkit for name in ("gtk", "gail", "qt"))
            try:
                self._send_pointer(bound, *start, "motion", real=real)
                self._send_pointer(bound, *start, "press", 1, real=real)
                await asyncio.sleep(0.1 if real else 0)
                for step in range(1, 21):
                    self._send_pointer(
                        bound,
                        round(start[0] + (end[0] - start[0]) * step / 20),
                        round(start[1] + (end[1] - start[1]) * step / 20),
                        "motion",
                        state=X.Button1Mask,
                        real=real,
                    )
                    await asyncio.sleep(0.03 if real else 0.01)
                if real:
                    # Let the drop target take the position before the drop.
                    await asyncio.sleep(0.3)
                    self._send_pointer(bound, *end, "motion", real=True)
                    await asyncio.sleep(0.1)
            finally:
                self._send_pointer(bound, *end, "release", 1, X.Button1Mask, real=real)
        elif op == "choose_files":
            result = await self._choose_files(bound, args)
            self._mark()
            return result
        elif op == "drop_files":
            paths = self._paths(args.get("paths"))
            if args.get("elementId") is not None:
                x, y = await self._visible_center(
                    bound, self._ref(bound, args["elementId"])
                )
            else:
                x, y = self._point(bound, args)
            result = await asyncio.to_thread(self._drop_files, bound, x, y, paths)
            self._mark()
            return result
        else:
            raise DriverError(
                "UNKNOWN_OPERATION", "Unsupported native desktop operation"
            )
        # Input without an element (keys, coordinates) changes what has focus.
        self._mark(focus=args.get("elementId") is None)
        return {}

    async def _launch(self, app: Any) -> None:
        """Start a desktop entry and report an immediate failure with its reason."""
        import shlex
        import subprocess
        import tempfile

        command = re.sub(r"%[fFuUdDnNickvm]", "", app.get_commandline() or "").strip()
        if not command or app.get_boolean("DBusActivatable"):
            app.launch([], None)
            return
        arguments = shlex.split(command)
        for attempt in range(2):
            log_file = tempfile.TemporaryFile()
            # A detached Popen: asyncio would kill the app when this driver exits.
            process = subprocess.Popen(
                arguments,
                env=self._launch_environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=log_file,
                start_new_session=True,
                close_fds=True,
            )
            deadline = time.monotonic() + 2.5
            while process.poll() is None and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            code = process.poll()
            if code is None:
                return  # still running: the window will appear
            log_file.seek(0)
            errors = log_file.read()[-4000:].decode("utf-8", errors="replace")
            if code == 0:
                return  # handed over to an already running instance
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
