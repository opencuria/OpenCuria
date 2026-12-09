"""X11 window discovery, metadata, geometry and binding."""

from __future__ import annotations

import contextlib
import os
import re
from typing import Any

from Xlib import X, error

from common import BoundWindow, DriverError, without_prefix, without_suffix


class WindowMixin:
    """X11 windows of the desktop and the window an execution is bound to."""

    def _property(self, window: Any, name: str) -> Any:
        value = window.get_full_property(
            self.connection.intern_atom(name), X.AnyPropertyType
        )
        return value.value if value else None

    def _geometry(self, window: Any) -> tuple[int, int, int, int]:
        geometry = window.get_geometry()
        origin = self.root.translate_coords(window, 0, 0)
        return origin.x, origin.y, geometry.width, geometry.height

    def _metadata(self, window: Any) -> dict[str, Any]:
        x, y, width, height = self._geometry(window)
        title = self._property(window, "_NET_WM_NAME")
        if isinstance(title, bytes):
            title = title.decode("utf-8", errors="replace")
        if not isinstance(title, str):
            title = window.get_wm_name() or ""
        pid = self._property(window, "_NET_WM_PID")
        transient = window.get_wm_transient_for()
        return {
            "id": window.id,
            "title": str(title)[:1024],
            "app": (window.get_wm_class() or (f"x11:{window.id}",))[-1],
            "pid": int(pid[0]) if pid is not None and len(pid) else None,
            "x": x,
            "y": y,
            "width": width,
            "height": height,
            "focused": self._focused(window),
            "transient_for": getattr(transient, "id", None) or None,
        }

    def _focused(self, window: Any) -> bool:
        active = self._property(self.root, "_NET_ACTIVE_WINDOW")
        if active is not None and len(active) and int(active[0]) != 0:
            return int(active[0]) == window.id
        focus = self.connection.get_input_focus().focus
        for _ in range(30):
            if not hasattr(focus, "id") or focus.id == self.root.id:
                return False
            if focus.id == window.id:
                return True
            try:
                focus = focus.query_tree().parent
            except error.XError:
                return False
        return False

    def _list_windows(self) -> list[dict[str, Any]]:
        listed = self._property(self.root, "_NET_CLIENT_LIST")
        candidates = (
            [self.connection.create_resource_object("window", int(i)) for i in listed]
            if listed is not None
            else []
        )
        for window in self.root.query_tree().children:
            try:
                attributes = window.get_attributes()
                if window.get_wm_class() or attributes.override_redirect:
                    candidates.append(window)
            except error.XError:
                continue
        result = []
        seen = set()
        for window in candidates:
            try:
                if window.id in seen:
                    continue
                seen.add(window.id)
                if window.get_attributes().map_state != X.IsViewable:
                    continue
                metadata = self._metadata(window)
                if metadata["width"] > 0 and metadata["height"] > 0:
                    result.append(metadata)
            except error.XError:
                continue
        return sorted(result, key=lambda item: (item["app"], item["id"]))[:200]

    def _public_window(self, metadata: dict[str, Any]) -> dict[str, Any]:
        """Project driver identity fields out of the agent-visible inventory."""
        window = self.connection.create_resource_object("window", metadata["id"])
        states = self._property(window, "_NET_WM_STATE")
        modal = self.connection.intern_atom("_NET_WM_STATE_MODAL")
        types = self._property(window, "_NET_WM_WINDOW_TYPE")
        window_type = (
            without_prefix(
                self.connection.get_atom_name(int(types[0])), "_NET_WM_WINDOW_TYPE_"
            ).lower()
            if types is not None and len(types)
            else "normal"
        )
        result = {key: value for key, value in metadata.items() if key != "pid"}
        if not result["title"]:
            result.pop("title")
        if not result["transient_for"]:
            result.pop("transient_for")
        result.update(
            modal=bool(states is not None and modal in states), window_type=window_type
        )
        return result

    def _apps(self, windows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Include installed launchable apps, with their matching open windows."""
        from gi.repository import Gio

        apps = []
        for desktop in Gio.AppInfo.get_all():
            if (
                desktop.get_nodisplay()
                or desktop.get_is_hidden()
                or desktop.get_boolean("Terminal")
            ):
                continue
            name = desktop.get_name()
            app_id = desktop.get_id()
            classes = {
                name.casefold(),
                without_suffix(app_id, ".desktop").casefold(),
                (desktop.get_startup_wm_class() or "").casefold(),
                # The program name too, unless options start another mode of it
                # ("xfce4-panel --preferences" is not the panel window).
                self._plain_executable(desktop),
            }
            # Windows listed under an app name that app by its inventory ID.
            running = [
                {**w, "app": app_id} for w in windows if w["app"].casefold() in classes
            ]
            apps.append(
                {
                    "id": app_id,
                    "displayName": name,
                    "isRunning": bool(running),
                    "windows": running,
                }
            )
        return sorted(apps, key=lambda app: (app["displayName"].casefold(), app["id"]))

    @staticmethod
    def _plain_executable(desktop: Any) -> str:
        command = re.sub(
            r"%[fFuUdDnNickvm]", "", desktop.get_commandline() or ""
        ).split()
        if len(command) != 1:
            return ""
        return os.path.basename(command[0]).casefold()

    def _bind(self, identifier: int) -> BoundWindow:
        window = self.connection.create_resource_object("window", identifier)
        window.change_attributes(event_mask=X.StructureNotifyMask)
        bound = self.windows.get(identifier) or BoundWindow(window=window)
        self.windows[identifier] = bound
        return bound

    def _bound(self, args: dict[str, Any]) -> BoundWindow:
        while self.connection.pending_events():
            event = self.connection.next_event()
            if event.type == X.DestroyNotify:
                self.windows.pop(event.window.id, None)
        identifier = args.get("windowId")
        bound = self.windows.get(identifier)
        if bound is None or args.get("identity") != bound.identity:
            raise DriverError(
                "WINDOW_CLOSED", "Bind this window again from a fresh inventory"
            )
        try:
            if bound.window.get_attributes().map_state != X.IsViewable:
                raise DriverError("WINDOW_CLOSED", "The selected window is not visible")
        except error.XError as exc:
            self.windows.pop(identifier, None)
            raise DriverError(
                "WINDOW_CLOSED", "The selected window was closed"
            ) from exc
        return bound

    def _require_focus(self, bound: BoundWindow) -> None:
        if not self._focused(bound.window):
            raise DriverError(
                "WINDOW_NOT_FOCUSED",
                "The window manager did not activate the selected window",
            )

    def _content_origin(self, window: Any) -> tuple[int, int]:
        """Screen position of a window's content: GTK 4 positions start inside
        the client-side shadow (_GTK_FRAME_EXTENTS: left, right, top, bottom)."""
        x, y, _, _ = self._geometry(window)
        with contextlib.suppress(Exception):
            extents = self._property(window, "_GTK_FRAME_EXTENTS")
            if extents is not None and len(extents) == 4:
                x, y = x + int(extents[0]), y + int(extents[2])
        return x, y

    def _toplevel(self, window: Any) -> Any:
        """The root child that holds a window (its window manager frame)."""
        current = window
        for _ in range(16):
            parent = current.query_tree().parent
            if not parent or parent == X.NONE or parent.id == self.root.id:
                return current
            current = parent
        return current
