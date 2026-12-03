"""Menus, popovers, tooltips and bubbles that open over a bound window."""

from __future__ import annotations

import contextlib
from typing import Any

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
    _has,
    _ok,
    _states,
)


class PopupMixin:
    """Find popups over a window in its tree and on the screen."""

    def _in_popup(self, bound: BoundWindow, x: int, y: int) -> bool:
        return self._pointer_target(bound, x, y) is not bound.window

    def _overlays(self, bound: BoundWindow, bus_name: str) -> list[str]:
        """Open popups of the app over this window that its tree lacks: context
        menus and tooltips (override-redirect windows) and named bubbles drawn
        inside it. Dialogs with their own window are bound on their own."""
        bus = self.atspi
        if bus is None or bound.root is None or self._coords(bus_name) == WINDOW:
            return []
        try:
            children = bus.call(bus_name, ROOT, ACC, "GetChildren", timeout=1000)[0]
        except Exception:  # noqa: BLE001 -- popups are optional
            return []
        paths = [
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
                    (bus_name, path, ACC, "GetState", None, None),
                    (bus_name, path, PROPERTIES, "Get", (ACC, "Name"), "(ss)"),
                    (bus_name, path, ACC, "GetRoleName", None, None),
                    (bus_name, path, COMPONENT, "GetExtents", (SCREEN,), "(u)"),
                )
            ]
        )
        top = None
        managed: list[tuple[int, int, int, int]] | None = None
        wx, wy, ww, wh = self._geometry(bound.window)
        overlays = []
        for index, path in enumerate(paths):
            state, name, role, extents = details[index * 4 : index * 4 + 4]
            if not (_ok(state) and _ok(extents) and _ok(role)):
                continue
            states = _states(state)
            if not _has(states, "showing") or _has(states, "defunct"):
                continue
            x, y, width, height = extents[0]
            if width <= 0 or height <= 0:
                continue
            try:
                child = self.root.translate_coords(
                    self.root, x + width // 2, y + height // 2
                ).child
                if not child or child == X.NONE:
                    continue
                if child.get_attributes().override_redirect:
                    overlays.append(path)
                    continue
                if top is None:
                    top = self._toplevel(bound.window)
            except error.XError:
                continue
            # A bubble drawn inside this window: named, within it, and not
            # another window of the app (stacked dialogs cover their owner).
            if not (
                child.id == top.id
                and _ok(name)
                and name[0]
                and role[0] in {"alert", "dialog", "frame", "notification", "window"}
                and x >= wx - 4
                and y >= wy - 4
                and x + width <= wx + ww + 4
                and y + height <= wy + wh + 4
                and width * height < 0.8 * ww * wh
            ):
                continue
            if managed is None:
                managed = [
                    (m["x"], m["y"], m["width"], m["height"])
                    for m in self._list_windows()
                    if m["id"] != bound.window.id
                ]
            if not any(
                abs(mx - x) < 12
                and abs(my - y) < 48
                and abs(mw - width) < 24
                and abs(mh - height) < 64
                for mx, my, mw, mh in managed
            ):
                overlays.append(path)
        return overlays[:4]

    def _popup_roots(self, bound: BoundWindow, bus_name: str) -> list[str]:
        """Showing popup windows of the same application (GTK/Qt combo menus)."""
        bus = self.atspi
        assert bus is not None
        try:
            frames = bus.call(bus_name, ROOT, ACC, "GetChildren")[0]
        except Exception:  # noqa: BLE001 -- popups are optional
            return []
        frames = [
            path
            for child_bus, path in frames
            if child_bus == bus_name and (bound.root is None or path != bound.root[1])
        ]
        states = bus.many(
            [(bus_name, path, ACC, "GetState", None, None) for path in frames]
        )
        return [
            path
            for path, state in zip(frames, states)
            if _has(_states(state), "showing")
        ][:5]

    def _popups(self) -> list[tuple[Any, int, int, int, int, int]]:
        """Open menus, popovers and tooltips (mapped override-redirect windows),
        bottom to top: (window, x, y, width, height, depth)."""
        found = []
        try:
            children = self.root.query_tree().children
        except Exception:  # noqa: BLE001 -- no display, no popups
            return found
        for child in children:
            try:
                attributes = child.get_attributes()
                if (
                    not attributes.override_redirect
                    or attributes.map_state != X.IsViewable
                    or attributes.win_class == X.InputOnly
                ):
                    continue
                geometry = child.get_geometry()
                if geometry.width >= 4 and geometry.height >= 4:
                    found.append(
                        (
                            child, geometry.x, geometry.y,
                            geometry.width, geometry.height, geometry.depth,
                        )
                    )  # fmt: skip
            except error.XError:
                continue
        return found

    def _draw_popups(self, image: Any, origin_x: int, origin_y: int) -> None:
        """Draw open menus over a window image: a compositing window manager
        keeps them out of the window's own pixels."""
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
        """GTK 4 places popover contents as if the popover sat at its parent
        widget; move them to where the popover's own window is."""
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
                    ref.bus, path, COMPONENT, "GetExtents", (WINDOW,), "(u)"
                )[0]
            except Exception:  # noqa: BLE001 -- no position to correct
                return 0, 0
            for px, py, pw, ph in popups:
                if abs(ew - pw) <= 2 and abs(eh - ph) <= 2:
                    return px - (origin_x + ex), py - (origin_y + ey)
            try:
                parent = self.atspi.get(ref.bus, path, ACC, "Parent")
            except Exception:  # noqa: BLE001 -- top reached
                return 0, 0
            if not parent or parent[1] in {ROOT, "/org/a11y/atspi/null"}:
                return 0, 0
            path = parent[1]
        return 0, 0
