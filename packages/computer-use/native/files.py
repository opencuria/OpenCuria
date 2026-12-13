"""File chooser dialogs and file drops onto windows."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import select
import shutil
import tempfile
import time
import uuid
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import quote

from Xlib import X, Xatom, display, error, protocol

from common import (
    ACCEPT_NAMES,
    EDITABLE,
    FILE_DIALOG_TITLE,
    OPTION_ROLES,
    BoundWindow,
    Click,
    DriverError,
    Ref,
    Request,
    is_list,
)
from desktop import Desktop

if TYPE_CHECKING:
    from Xlib.protocol.rq import Event

XDND_ATOMS = (
    "XdndAware", "XdndProxy", "XdndSelection", "XdndEnter", "XdndPosition",
    "XdndStatus", "XdndLeave", "XdndDrop", "XdndFinished", "XdndActionCopy",
    "TARGETS", "text/uri-list", "UTF8_STRING", "text/plain",
    "text/plain;charset=utf-8", "_OPENCURIA_TIME",
)  # fmt: skip
#: The formats a file drop offers its URI list in.
URI_FORMATS = ("text/uri-list", "UTF8_STRING", "text/plain", "text/plain;charset=utf-8")
#: How long a drag stays over its position until the target accepts the files.
OFFER_SECONDS = 3.0


class _Xdnd:
    """One XDND drag of a URI list from a hidden source window to a window.

    The exchange a file manager has with a drop target, on its own X
    connection (it runs in a worker thread).
    """

    def __init__(
        self, connection: display.Display, window: int, payload: bytes
    ) -> None:
        self.connection = connection
        self.payload = payload
        self.atoms = {name: connection.intern_atom(name) for name in XDND_ATOMS}
        self.target = connection.create_resource_object("window", window)
        aware = self.target.get_full_property(
            self.atoms["XdndAware"], X.AnyPropertyType
        )
        if not aware or not len(aware.value):
            raise DriverError(
                "UNSUPPORTED_ACTION", "This window does not accept dropped files"
            )
        self.version = min(5, int(aware.value[0]))
        proxy = self.target.get_full_property(self.atoms["XdndProxy"], Xatom.WINDOW)
        self.receiver = (
            connection.create_resource_object("window", int(proxy.value[0]))
            if proxy and len(proxy.value) else self.target
        )  # fmt: skip
        self.source = connection.screen().root.create_window(
            -10, -10, 1, 1, 0, 0, window_class=X.InputOnly,
            event_mask=X.PropertyChangeMask,
        )  # fmt: skip
        self.accepted: bool | None = None
        self.finished: bool | None = None

    def _wait(self, seconds: float) -> None:
        """Wait until the X server sends something, at most *seconds*."""
        select.select([self.connection.fileno()], [], [], max(0.0, seconds))

    def stamp(self) -> int:
        """Return a server timestamp for the selection (from a property change)."""
        self.source.change_property(
            self.atoms["_OPENCURIA_TIME"], Xatom.STRING, 8, b"t"
        )
        self.connection.flush()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if self.connection.pending_events():
                event = self.connection.next_event()
                if event.type == X.PropertyNotify:
                    return event.time
            else:
                self._wait(deadline - time.monotonic())
        return X.CurrentTime

    def message(self, kind: str, data: list[int]) -> None:
        """Send an XDND client message to the drop target."""
        self.receiver.send_event(
            protocol.event.ClientMessage(
                window=self.target,
                client_type=self.atoms[kind],
                data=(32, data + [0] * (5 - len(data))),
            ),
            event_mask=0,
        )
        self.connection.flush()

    def _serve(self, event: Event) -> None:
        """Answer the target's request for the dropped data or its formats."""
        prop = event.property or event.target
        if event.target == self.atoms["TARGETS"]:
            event.requestor.change_property(
                prop, Xatom.ATOM, 32,
                [self.atoms[name] for name in ("TARGETS", *URI_FORMATS[:3])],
            )  # fmt: skip
        elif event.target in {self.atoms[name] for name in URI_FORMATS}:
            event.requestor.change_property(prop, event.target, 8, self.payload)
        else:
            prop = X.NONE
        event.requestor.send_event(
            protocol.event.SelectionNotify(
                time=event.time, requestor=event.requestor,
                selection=event.selection, target=event.target, property=prop,
            ),
            event_mask=0,
        )  # fmt: skip
        self.connection.flush()

    def _handle(self, event: Event) -> None:
        if event.type == X.SelectionRequest:
            self._serve(event)
        elif event.type == X.ClientMessage and event.window.id == self.source.id:
            _, data = event.data
            if event.client_type == self.atoms["XdndStatus"]:
                self.accepted = bool(data[1] & 1)
            elif event.client_type == self.atoms["XdndFinished"]:
                self.finished = bool(data[1] & 1) if self.version >= 5 else True

    def pump(self, until: Callable[[], bool], seconds: float) -> None:
        """Handle the target's events until *until* holds or *seconds* pass."""
        end = time.monotonic() + seconds
        while not until() and time.monotonic() < end:
            if self.connection.pending_events():
                self._handle(self.connection.next_event())
            else:
                self._wait(end - time.monotonic())

    def offer(self, x: int, y: int, stamp: int, seconds: float = OFFER_SECONDS) -> bool:
        """Hold the drag over (x, y), one pixel to and fro, until the target accepts.

        The target answers every position at once, but a browser asks the page
        (its dragover handler) on the side, so it may refuse the first ones: a
        refusal is asked again after a short pause, for at most *seconds*.
        """
        deadline = time.monotonic() + seconds
        offset = 0
        while True:
            self.accepted = None
            position = ((x + offset) << 16) | (y & 0xFFFF)
            self.message(
                "XdndPosition",
                [self.source.id, 0, position, stamp, self.atoms["XdndActionCopy"]],
            )
            self.pump(lambda: self.accepted is not None, 2)
            if self.accepted or time.monotonic() >= deadline:
                return bool(self.accepted)
            offset = 1 - offset
            self.pump(lambda: False, 0.05)


class FileMixin(Desktop):
    """Choose files in open dialogs and drop files onto windows."""

    @staticmethod
    def _paths(values: object) -> list[str]:
        if isinstance(values, str):
            values = [values]
        if not is_list(values) or not values or len(values) > 500:
            raise DriverError("INVALID_ARGUMENT", "Pass one path or a list of paths")
        paths: list[str] = []
        missing: list[str] = []
        for value in values:
            if not isinstance(value, str) or not value:
                raise DriverError("INVALID_ARGUMENT", "Paths must be non-empty strings")
            path = os.path.abspath(os.path.expanduser(value))
            if not os.path.exists(path):
                missing.append(value)
            paths.append(path)
        if missing:
            raise DriverError("NOT_FOUND", "Missing files: " + ", ".join(missing[:10]))
        return paths

    @staticmethod
    def _stage(paths: list[str]) -> str:
        """Collect files from any folders in one fresh folder of symbolic links."""
        base = os.path.join(tempfile.gettempdir(), "opencuria-cua-files")
        os.makedirs(base, mode=0o700, exist_ok=True)
        for entry in os.scandir(base):
            with contextlib.suppress(OSError):
                if time.time() - entry.stat(follow_symlinks=False).st_mtime > 86400:
                    shutil.rmtree(entry.path, ignore_errors=True)
        names = [os.path.basename(path) for path in paths]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise DriverError(
                "INVALID_ARGUMENT",
                "Several files share a name: " + ", ".join(duplicates[:5]),
            )
        folder = os.path.join(base, uuid.uuid4().hex[:12])
        os.mkdir(folder, 0o700)
        for path, name in zip(paths, names):
            os.symlink(path, os.path.join(folder, name))
        return folder

    def _find_dialog(
        self, bound: BoundWindow, before: set[int] | None
    ) -> dict[str, Any] | None:
        owner = self._metadata(bound.window)
        best, best_score = None, 0
        for window in self._list_windows():
            if window["id"] == bound.window.id or (
                before is not None and window["id"] in before
            ):
                continue
            public = self._public_window(window)
            score = 0
            if window.get("transient_for") == bound.window.id:
                score += 4
            if owner.get("pid") and window.get("pid") == owner["pid"]:
                score += 2
            if public["window_type"] == "dialog" or public["modal"]:
                score += 2
            if FILE_DIALOG_TITLE.search(window.get("title", "")):
                score += 1
            if before is not None:
                score += 1
            if score > best_score:
                best, best_score = window, score
        return best if best_score >= 3 else None

    async def _trigger(
        self, bound: BoundWindow, args: dict[str, Any]
    ) -> set[int] | None:
        """Click what opens the dialog, if the request names it.

        Returns the windows that were open before (None without a trigger).
        """
        if (
            args.get("triggerElementId") is None
            and args.get("triggerCoordinates") is None
        ):
            return None
        before = {w["id"] for w in self._list_windows()}
        if args.get("triggerElementId") is not None:
            await self._click_element(
                bound, self._ref(bound, args["triggerElementId"]), {}
            )
        else:
            x, y = self._point(bound, {"coordinates": args["triggerCoordinates"]})
            await self._click(bound, Click(x, y))
        self._mark()
        return before

    async def _dialog(
        self, bound: BoundWindow, before: set[int] | None, deadline: float
    ) -> tuple[dict[str, Any], BoundWindow]:
        """Wait for the file dialog and its accessibility tree; bind it."""
        dialog = self._find_dialog(bound, before)
        while dialog is None:
            if time.monotonic() >= deadline:
                raise DriverError(
                    "NOT_FOUND", "No file dialog appeared for this window"
                )
            await asyncio.sleep(0.1)
            dialog = self._find_dialog(bound, before)
        target = self._bind(dialog["id"])
        await asyncio.sleep(0.3)
        while await self._root_for(target) is None:
            if time.monotonic() >= deadline:
                raise DriverError(
                    "UNSUPPORTED_ACTION",
                    "The file dialog exposes no accessibility tree",
                )
            await asyncio.sleep(0.2)
        return dialog, target

    async def _choose_files(
        self, bound: BoundWindow, args: dict[str, Any]
    ) -> dict[str, Any]:
        paths = self._paths(args.get("paths"))
        timeout = min(120.0, max(1.0, float(args.get("timeoutMs") or 15000) / 1000))
        before = await self._trigger(bound, args)
        deadline = time.monotonic() + timeout
        dialog, target = await self._dialog(bound, before, deadline)
        staged = None
        location = paths[0]
        if len(paths) > 1:
            staged = self._stage(paths)
            location = staged + "/"
        entry = await self._location_entry(target, deadline)
        await self._fill_location(target, entry, location)
        names = [os.path.basename(path) for path in paths]
        await self._focus(target, entry)
        await self._press(target, "Return")
        if staged is None:
            closed = await self._wait_closed(target, 3)
        else:
            await self._select_all_files(target, names, deadline)
            closed = False
        if not closed:
            await self._press_accept(target)
            closed = await self._wait_closed(target, 4)
        if not closed:
            notice = await self._dialog_text(target)
            raise DriverError(
                "ACTION_FAILED",
                "The file dialog did not accept the selection"
                + (f": {notice}" if notice else ""),
            )
        self._mark()
        return {"files": paths, "dialog": dialog.get("title", ""), "staged": staged}

    async def _location_entry(self, target: BoundWindow, deadline: float) -> Ref:
        """Open the typed-location field (GTK Ctrl+L) or use the dialog's file name field."""
        for attempt in range(3):
            tree = await self._tree(target, {"fresh": True})
            fields = [
                node for node in tree["nodes"]
                if "editable" in node["states"] and "showing" in node["states"]
                and node["role"] in {"text", "entry"}
            ]  # fmt: skip
            focused = [node for node in fields if "focused" in node["states"]]
            named = [
                node
                for node in fields
                if re.search(
                    r"location|file ?name|name|pfad|dateiname|ort",
                    f"{node['name']} {node['context']}",
                    re.IGNORECASE,
                )
            ]
            choice = (focused or named or fields)[:1]
            if choice and (attempt > 0 or focused or named):
                return self._ref(target, choice[0]["id"])
            await self._press(target, "Control_L+l")
            self._mark()
            await self._settle(target)
            if time.monotonic() >= deadline:
                break
        raise DriverError(
            "NOT_FOUND", "The file dialog has no location or file name field"
        )

    async def _fill_location(self, target: BoundWindow, entry: Ref, text: str) -> None:
        """Set the path and remove inline completion that GTK appends."""
        bus = self._accessibility()
        editable = "EditableText" in self._info(entry)["interfaces"]
        actual = ""
        for _ in range(4):
            if editable:
                bus.call(
                    Request(
                        entry.bus,
                        entry.path,
                        EDITABLE,
                        "SetTextContents",
                        (text,),
                        "(s)",
                    )
                )
            else:
                await self._set_value(target, entry, text)
            await asyncio.sleep(0.35)
            actual = self._text(entry)
            if actual != text and actual.startswith(text) and editable:
                bus.call(
                    Request(
                        entry.bus,
                        entry.path,
                        EDITABLE,
                        "DeleteText",
                        (len(text), len(actual)),
                        "(ii)",
                    )
                )
                await asyncio.sleep(0.15)
                actual = self._text(entry)
            if actual == text:
                return
        raise DriverError(
            "ACTION_FAILED", f"The location field shows {actual!r} instead of the path"
        )

    async def _select_all_files(
        self, target: BoundWindow, names: list[str], deadline: float
    ) -> None:
        wanted = set(names)
        while True:
            await asyncio.sleep(0.25)
            tree = await self._tree(target, {"fresh": True})
            cells = [
                node for node in tree["nodes"]
                if node["name"] in wanted and node["role"] in OPTION_ROLES | {"text", "label", "icon"}
            ]  # fmt: skip
            if {node["name"] for node in cells} >= wanted:
                break
            if time.monotonic() >= deadline:
                raise DriverError(
                    "ACTION_FAILED", "The staged files did not appear in the dialog"
                )
        # Click the first file like a user (item-view objects can be transient),
        # then select the whole staged folder.
        first = self._lookup(target, cells[0]["id"])
        x, y = self._center(first, target)
        await self._click(target, Click(x, y))
        await asyncio.sleep(0.15)
        await self._press(target, "Control_L+a")
        await asyncio.sleep(0.2)
        tree = await self._tree(target, {"fresh": True})
        selected = {
            node["name"]
            for node in tree["nodes"]
            if node["name"] in wanted and "selected" in node["states"]
        }
        if selected and selected < wanted:
            raise DriverError("UNSUPPORTED_ACTION", "This dialog accepts only one file")

    async def _press_accept(self, target: BoundWindow) -> None:
        tree = await self._tree(target, {"fresh": True})
        buttons = [
            n
            for n in tree["nodes"]
            if n["role"] in {"push button", "button"}
            and ("enabled" in n["states"] or "sensitive" in n["states"])
        ]
        choice = [n for n in buttons if "is-default" in n["states"]] or [
            n for n in buttons if ACCEPT_NAMES.match(n["name"].replace("_", ""))
        ]
        if choice:
            await self._click_element(target, self._ref(target, choice[0]["id"]), {})
        else:
            await self._press(target, "Return")

    async def _wait_closed(self, target: BoundWindow, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            await asyncio.sleep(0.15)
            try:
                if target.window.get_attributes().map_state != X.IsViewable:
                    return True
            except error.XError:
                return True
        return False

    async def _dialog_text(self, target: BoundWindow) -> str:
        with contextlib.suppress(Exception):
            root = await self._root_for(target)
            if root:
                nodes, _ = self._walk(*root, 800)
                texts = [
                    n["name"]
                    for n in nodes
                    if n["role"] in {"label", "static", "text", "alert"} and n["name"]
                ]
                return "; ".join(texts[-3:])[:300]
        return ""

    def _drop_files(
        self, bound: BoundWindow, x: int, y: int, paths: list[str]
    ) -> dict[str, Any]:
        """Drop files with the XDND protocol, as a file manager would."""
        uris = ["file://" + quote(path) for path in paths]
        payload = ("\r\n".join(uris) + "\r\n").encode()
        connection = display.Display()
        try:
            drag = _Xdnd(connection, bound.window.id, payload)
            stamp = drag.stamp()
            drag.source.set_selection_owner(drag.atoms["XdndSelection"], stamp)
            connection.flush()
            source = drag.source.id
            drag.message(
                "XdndEnter", [source, drag.version << 24, drag.atoms["text/uri-list"]]
            )
            if not drag.offer(x, y, stamp):
                drag.message("XdndLeave", [source])
                raise DriverError(
                    "ACTION_FAILED",
                    "The drop target refused the files at this position",
                )
            drag.message("XdndDrop", [source, 0, stamp])
            drag.pump(lambda: drag.finished is not None, 6)
            drag.source.destroy()
            connection.flush()
            if drag.finished is None:
                raise DriverError(
                    "ACTION_FAILED", "The drop was not confirmed by the application"
                )
            if not drag.finished:
                raise DriverError(
                    "ACTION_FAILED", "The application rejected the dropped files"
                )
            return {"files": paths, "accepted": True}
        finally:
            connection.close()
