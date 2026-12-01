"""File chooser dialogs and file drops onto windows."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import time
import uuid
from typing import Any
from urllib.parse import quote

from Xlib import X, Xatom, display, error, protocol

from common import (
    ACCEPT_NAMES,
    EDITABLE,
    FILE_DIALOG_TITLE,
    OPTION_ROLES,
    BoundWindow,
    DriverError,
    Ref,
)


class FileMixin:
    """Choose files in open dialogs and drop files onto windows."""

    @staticmethod
    def _paths(values: Any) -> list[str]:
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, list) or not values or len(values) > 500:
            raise DriverError("INVALID_ARGUMENT", "Pass one path or a list of paths")
        paths = []
        missing = []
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
        base = "/tmp/opencuria-cua-files"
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

    async def _choose_files(
        self, bound: BoundWindow, args: dict[str, Any]
    ) -> dict[str, Any]:
        paths = self._paths(args.get("paths"))
        timeout = min(120.0, max(1.0, float(args.get("timeoutMs") or 15000) / 1000))
        before = None
        if (
            args.get("triggerElementId") is not None
            or args.get("triggerCoordinates") is not None
        ):
            before = {w["id"] for w in self._list_windows()}
            if args.get("triggerElementId") is not None:
                await self._click_element(
                    bound, self._ref(bound, args["triggerElementId"]), {}
                )
            else:
                x, y = self._point(bound, {"coordinates": args["triggerCoordinates"]})
                await self._click(bound, x, y, 1)
            self._mark()
        deadline = time.monotonic() + timeout
        dialog = None
        while dialog is None:
            dialog = self._find_dialog(bound, before)
            if dialog is None:
                if time.monotonic() >= deadline:
                    raise DriverError(
                        "NOT_FOUND", "No file dialog appeared for this window"
                    )
                await asyncio.sleep(0.1)
        target = self._bind(dialog["id"])
        await asyncio.sleep(0.3)
        root = None
        while root is None:
            root = self._root_for(target)
            if root is None:
                if time.monotonic() >= deadline:
                    raise DriverError(
                        "UNSUPPORTED_ACTION",
                        "The file dialog exposes no accessibility tree",
                    )
                await asyncio.sleep(0.2)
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
            notice = self._dialog_text(target)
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
                    re.I,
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
        bus = self.atspi
        assert bus is not None
        info = self._info(entry)
        for _ in range(4):
            if "EditableText" in info["interfaces"]:
                bus.call(
                    entry.bus, entry.path, EDITABLE, "SetTextContents", (text,), "(s)"
                )
            else:
                await self._set_value(target, entry, text)
            await asyncio.sleep(0.35)
            actual = self._text(entry)
            if (
                actual != text
                and actual.startswith(text)
                and "EditableText" in info["interfaces"]
            ):
                bus.call(
                    entry.bus,
                    entry.path,
                    EDITABLE,
                    "DeleteText",
                    (len(text), len(actual)),
                    "(ii)",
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
        await self._click(target, x, y, 1)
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

    def _dialog_text(self, target: BoundWindow) -> str:
        with contextlib.suppress(Exception):
            root = self._root_for(target)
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
            root = connection.screen().root
            atom = connection.intern_atom
            names = (
                "XdndAware", "XdndProxy", "XdndSelection", "XdndEnter", "XdndPosition",
                "XdndStatus", "XdndLeave", "XdndDrop", "XdndFinished", "XdndActionCopy",
                "TARGETS", "text/uri-list", "UTF8_STRING", "text/plain",
                "text/plain;charset=utf-8", "_OPENCURIA_TIME",
            )  # fmt: skip
            atoms = {name: atom(name) for name in names}
            target = connection.create_resource_object("window", bound.window.id)
            aware = target.get_full_property(atoms["XdndAware"], X.AnyPropertyType)
            if not aware or not len(aware.value):
                raise DriverError(
                    "UNSUPPORTED_ACTION", "This window does not accept dropped files"
                )
            version = min(5, int(aware.value[0]))
            proxy = target.get_full_property(atoms["XdndProxy"], Xatom.WINDOW)
            receiver = (
                connection.create_resource_object("window", int(proxy.value[0]))
                if proxy and len(proxy.value) else target
            )  # fmt: skip
            source = root.create_window(
                -10, -10, 1, 1, 0, 0, window_class=X.InputOnly,
                event_mask=X.PropertyChangeMask,
            )  # fmt: skip
            source.change_property(atoms["_OPENCURIA_TIME"], Xatom.STRING, 8, b"t")
            connection.flush()
            stamp = X.CurrentTime
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if connection.pending_events():
                    event = connection.next_event()
                    if event.type == X.PropertyNotify:
                        stamp = event.time
                        break
                else:
                    time.sleep(0.005)
            source.set_selection_owner(atoms["XdndSelection"], stamp)
            connection.flush()
            state = {"accepted": None, "finished": None, "served": 0}

            def message(kind: str, data: list[int]) -> None:
                receiver.send_event(
                    protocol.event.ClientMessage(
                        window=target,
                        client_type=atoms[kind],
                        data=(32, data + [0] * (5 - len(data))),
                    ),
                    event_mask=0,
                )
                connection.flush()

            def handle(event: Any) -> None:
                if event.type == X.SelectionRequest:
                    prop = event.property or event.target
                    if event.target == atoms["TARGETS"]:
                        event.requestor.change_property(
                            prop, Xatom.ATOM, 32,
                            [atoms["TARGETS"], atoms["text/uri-list"], atoms["UTF8_STRING"], atoms["text/plain"]],
                        )  # fmt: skip
                    elif event.target in {
                        atoms["text/uri-list"], atoms["UTF8_STRING"], atoms["text/plain"],
                        atoms["text/plain;charset=utf-8"],
                    }:  # fmt: skip
                        event.requestor.change_property(prop, event.target, 8, payload)
                        state["served"] += 1
                    else:
                        prop = X.NONE
                    event.requestor.send_event(
                        protocol.event.SelectionNotify(
                            time=event.time, requestor=event.requestor,
                            selection=event.selection, target=event.target, property=prop,
                        ),
                        event_mask=0,
                    )  # fmt: skip
                    connection.flush()
                elif event.type == X.ClientMessage and event.window.id == source.id:
                    _, data = event.data
                    if event.client_type == atoms["XdndStatus"]:
                        state["accepted"] = bool(data[1] & 1)
                    elif event.client_type == atoms["XdndFinished"]:
                        state["finished"] = bool(data[1] & 1) if version >= 5 else True

            def pump(until: Any, seconds: float) -> None:
                end = time.monotonic() + seconds
                while not until() and time.monotonic() < end:
                    if connection.pending_events():
                        handle(connection.next_event())
                    else:
                        time.sleep(0.005)

            message("XdndEnter", [source.id, version << 24, atoms["text/uri-list"]])
            for offset in (0, 1, 0):
                state["accepted"] = None
                message(
                    "XdndPosition",
                    [
                        source.id,
                        0,
                        ((x + offset) << 16) | (y & 0xFFFF),
                        stamp,
                        atoms["XdndActionCopy"],
                    ],
                )
                pump(lambda: state["accepted"] is not None, 2)
            if not state["accepted"]:
                message("XdndLeave", [source.id])
                raise DriverError(
                    "ACTION_FAILED",
                    "The drop target refused the files at this position",
                )
            message("XdndDrop", [source.id, 0, stamp])
            pump(lambda: state["finished"] is not None, 6)
            source.destroy()
            connection.flush()
            if state["finished"] is None:
                raise DriverError(
                    "ACTION_FAILED", "The drop was not confirmed by the application"
                )
            if not state["finished"]:
                raise DriverError(
                    "ACTION_FAILED", "The application rejected the dropped files"
                )
            return {"files": paths, "accepted": True}
        finally:
            connection.close()
