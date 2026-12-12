"""Menus, popovers, tooltips and bubbles that open over a bound window."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from PIL import Image
from Xlib import X, error

from common import (
    ACC,
    COMPONENT,
    PROPERTIES,
    ROOT,
    SCREEN,
    WINDOW,
    BoundWindow,
    Ref,
    Request,
    answered,
    has_state,
    state_bits,
)
from desktop import Desktop

if TYPE_CHECKING:
    from PIL.Image import Image as Picture
    from Xlib.xobject.drawable import Window

#: Roles of named bubbles that an app draws inside its window.
BUBBLE_ROLES = {"alert", "dialog", "frame", "notification", "window"}


@dataclass
class _OverlayScan:
    """What a scan for overlays of one window found out so far."""

    window: tuple[int, int, int, int]
    top: Window | None = None
    managed: list[tuple[int, int, int, int]] | None = None


def _bubble_inside(
    box: tuple[int, int, int, int], window: tuple[int, int, int, int]
) -> bool:
    """Tell whether a box lies within a window (4 px slack) and covers less of it."""
    x, y, width, height = box
    wx, wy, ww, wh = window
    return (
        x >= wx - 4
        and y >= wy - 4
        and x + width <= wx + ww + 4
        and y + height <= wy + wh + 4
        and width * height < 0.8 * ww * wh
    )


def _like_any(
    box: tuple[int, int, int, int], windows: list[tuple[int, int, int, int]]
) -> bool:
    """Whether a box is (about) where one of the managed windows is."""
    x, y, width, height = box
    return any(
        abs(mx - x) < 12
        and abs(my - y) < 48
        and abs(mw - width) < 24
        and abs(mh - height) < 64
        for mx, my, mw, mh in windows
    )


def _showing_box(replies: list[Any]) -> tuple[int, int, int, int] | None:
    """Return the screen box of a showing, live frame; None for anything else.

    *replies* are the frame's state, name, role and extents.
    """
    state, _, role, extents = replies
    if not (answered(state) and answered(extents) and answered(role)):
        return None
    states = state_bits(state)
    if not has_state(states, "showing") or has_state(states, "defunct"):
        return None
    box: tuple[int, int, int, int] = tuple(extents[0])
    if box[2] <= 0 or box[3] <= 0:
        return None
    return box


class PopupMixin(Desktop):
    """Find popups over a window in its tree and on the screen."""

    def _window_at(self, box: tuple[int, int, int, int]) -> Window | None:
        """Return the root child at the center of a screen box, if any."""
        x, y, width, height = box
        try:
            child = self.root.translate_coords(
                self.root.id, x + width // 2, y + height // 2
            ).child
        except error.XError:
            return None
        if not child or child == X.NONE:
            return None
        return child

    def _in_popup(self, bound: BoundWindow, x: int, y: int) -> bool:
        return self._pointer_target(bound, x, y) is not bound.window

    def _overlays(self, bound: BoundWindow, bus_name: str) -> list[str]:
        """Open popups of the app over this window that its tree lacks.

        Context menus and tooltips (override-redirect windows) and named bubbles
        drawn inside it. Dialogs with their own window are bound on their own.
        """
        bus = self.atspi
        if bus is None or bound.root is None or self._coords(bus_name) == WINDOW:
            return []
        try:
            children = bus.call(Request(bus_name, ROOT, ACC, "GetChildren"), 1000)[0]
        except Exception:  # noqa: BLE001 -- popups are optional
            return []
        paths: list[str] = [
            path
            for child_bus, path in children[:40]
            if child_bus == bus_name and path != bound.root[1]
        ]
        if not paths:
            return []
        details = bus.many(
            [
                request
                for path in paths
                for request in (
                    Request(bus_name, path, ACC, "GetState"),
                    Request(bus_name, path, PROPERTIES, "Get", (ACC, "Name"), "(ss)"),
                    Request(bus_name, path, ACC, "GetRoleName"),
                    Request(bus_name, path, COMPONENT, "GetExtents", (SCREEN,), "(u)"),
                )
            ]
        )
        scan = _OverlayScan(self._geometry(bound.window))
        overlays = [
            path
            for index, path in enumerate(paths)
            if self._is_overlay(bound, details[index * 4 : index * 4 + 4], scan)
        ]
        return overlays[:4]

    def _is_overlay(
        self, bound: BoundWindow, replies: list[Any], scan: _OverlayScan
    ) -> bool:
        """Tell whether a frame of the app is a popup over the bound window.

        *replies* are its state, name, role and extents. Override-redirect
        popups and named bubbles inside the window count.
        """
        _, name, role, _ = replies
        box = _showing_box(replies)
        if box is None:
            return False
        child = self._window_at(box)
        if child is None:
            return False
        try:
            if child.get_attributes().override_redirect:
                return True
            if scan.top is None:
                scan.top = self._toplevel(bound.window)
        except error.XError:
            return False
        # A bubble drawn inside this window: named, within it, and not
        # another window of the app (stacked dialogs cover their owner).
        if not (
            child.id == scan.top.id
            and answered(name)
            and name[0]
            and role[0] in BUBBLE_ROLES
            and _bubble_inside(box, scan.window)
        ):
            return False
        if scan.managed is None:
            scan.managed = [
                (m["x"], m["y"], m["width"], m["height"])
                for m in self._list_windows()
                if m["id"] != bound.window.id
            ]
        return not _like_any(box, scan.managed)

    def _popup_roots(self, bound: BoundWindow, bus_name: str) -> list[str]:
        """Return the showing popup windows of the same application (GTK/Qt combo menus)."""
        bus = self.atspi
        if bus is None:
            return []
        try:
            children = bus.call(Request(bus_name, ROOT, ACC, "GetChildren"))[0]
        except Exception:  # noqa: BLE001 -- popups are optional
            return []
        frames: list[str] = [
            path
            for child_bus, path in children
            if child_bus == bus_name and (bound.root is None or path != bound.root[1])
        ]
        states = bus.many([Request(bus_name, path, ACC, "GetState") for path in frames])
        return [
            path
            for path, state in zip(frames, states)
            if has_state(state_bits(state), "showing")
        ][:5]

    def _popups(self) -> list[tuple[Window, int, int, int, int, int]]:
        """Open menus, popovers and tooltips (mapped override-redirect windows).

        Bottom to top: (window, x, y, width, height, depth).
        """
        try:
            children = self.root.query_tree().children
        except Exception:  # noqa: BLE001 -- no display, no popups
            return []
        found: list[tuple[Window, int, int, int, int, int]] = []
        for child in children:
            popup = self._popup(child)
            if popup is not None:
                found.append(popup)
        return found

    @staticmethod
    def _popup(child: Window) -> tuple[Window, int, int, int, int, int] | None:
        """Return a root child as an open popup, or None for anything else."""
        try:
            attributes = child.get_attributes()
            if (
                not attributes.override_redirect
                or attributes.map_state != X.IsViewable
                or attributes.win_class == X.InputOnly
            ):
                return None
            geometry = child.get_geometry()
        except error.XError:
            return None
        if geometry.width < 4 or geometry.height < 4:
            return None
        return (
            child, geometry.x, geometry.y,
            geometry.width, geometry.height, geometry.depth,
        )  # fmt: skip

    def _draw_popups(self, image: Picture, origin_x: int, origin_y: int) -> None:
        """Draw open menus over a window image.

        A compositing window manager keeps them out of the window's own pixels.
        """
        width, height = image.size
        for child, px, py, pw, ph, depth in self._popups():
            left, top = max(px, origin_x), max(py, origin_y)
            right = min(px + pw, origin_x + width)
            bottom = min(py + ph, origin_y + height)
            if right - left < 2 or bottom - top < 2:
                continue
            with contextlib.suppress(Exception):
                raw = child.get_image(
                    left - px, top - py, right - left, bottom - top,
                    X.ZPixmap, 0xFFFFFFFF,
                )  # fmt: skip
                size = (right - left, bottom - top)
                position = (left - origin_x, top - origin_y)
                if depth == 32:
                    # Popovers with shadows: keep the window behind them.
                    patch = Image.frombytes("RGBA", size, raw.data, "raw", "BGRA")
                    image.paste(patch.convert("RGB"), position, patch)
                else:
                    image.paste(
                        Image.frombytes("RGB", size, raw.data, "raw", "BGRX"), position
                    )

    def _popup_offset(self, ref: Ref, bound: BoundWindow) -> tuple[int, int]:
        """Where a GTK 4 popover's contents really are, relative to the toolkit.

        GTK 4 places popover contents as if the popover sat at its parent
        widget; move them to where the popover's own window is.
        """
        popups = [
            (px, py, pw, ph)
            for _, px, py, pw, ph, _ in self._popups()
            if pw > 8 and ph > 8
        ]
        if not popups or self.atspi is None:
            return 0, 0
        origin_x, origin_y = self._content_origin(bound.window)
        path = ref.path
        for _ in range(24):
            try:
                ex, ey, ew, eh = self.atspi.call(
                    Request(ref.bus, path, COMPONENT, "GetExtents", (WINDOW,), "(u)")
                )[0]
            except Exception:  # noqa: BLE001 -- no position to correct
                return 0, 0
            for px, py, pw, ph in popups:
                if abs(ew - pw) <= 2 and abs(eh - ph) <= 2:
                    return px - (origin_x + ex), py - (origin_y + ey)
            parent = self._parent(ref.bus, path)
            if parent is None:
                return 0, 0
            path = parent
        return 0, 0
