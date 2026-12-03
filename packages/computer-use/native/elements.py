"""Element identity, text and on-screen geometry, scrolling and focus."""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any

from common import (
    ACC,
    ACTION,
    COMPONENT,
    MAX_VALUE,
    OBJECT,
    PROPERTIES,
    ROOT,
    SCREEN,
    SCROLL_ANYWHERE,
    SCROLLING_ROLES,
    TEXT,
    WINDOW,
    BoundWindow,
    DriverError,
    Ref,
    _clean,
    _has,
    _ok,
    _role,
    _states,
)


class ElementMixin:
    """Resolve shown element IDs and bring elements into view and focus."""

    def _ref(self, bound: BoundWindow, identifier: Any) -> Ref:
        ref = self._lookup(bound, identifier)
        self.touched.add((ref.bus, ref.path))
        return ref

    def _lookup(self, bound: BoundWindow, identifier: Any) -> Ref:
        if not isinstance(identifier, int) or isinstance(identifier, bool):
            raise DriverError("INVALID_ARGUMENT", "An element ID must be an integer")
        ref = bound.refs.get(identifier)
        if ref is None:
            raise DriverError(
                "STALE_ELEMENT",
                f"Element {identifier} is unknown for this window; read the state or use find()",
            )
        if self.atspi is None:
            raise DriverError("UNSUPPORTED_ACTION", "Accessibility is unavailable")
        try:
            role, states = self.atspi.many(
                [
                    (ref.bus, ref.path, ACC, "GetRoleName", None, None),
                    (ref.bus, ref.path, ACC, "GetState", None, None),
                ]
            )
        except Exception as exc:  # noqa: BLE001 -- reported as stale
            raise DriverError(
                "STALE_ELEMENT", f"Element {identifier} no longer exists"
            ) from exc
        if not _ok(role) or not _ok(states) or _has(_states(states), "defunct"):
            raise DriverError(
                "STALE_ELEMENT",
                f"Element {identifier} ({ref.role} {ref.name!r}) no longer exists; find it again",
            )
        if _role(role[0]) != ref.role:
            raise DriverError(
                "STALE_ELEMENT", f"Element {identifier} was replaced; find it again"
            )
        return ref

    def _info(self, ref: Ref) -> dict[str, Any]:
        bus = self.atspi
        assert bus is not None
        states, interfaces = bus.many(
            [
                (ref.bus, ref.path, ACC, "GetState", None, None),
                (ref.bus, ref.path, ACC, "GetInterfaces", None, None),
            ]
        )
        names = {
            item.rsplit(".", 1)[-1]
            for item in (interfaces[0] if _ok(interfaces) else [])
        }
        actions: list[str] = []
        if "Action" in names:
            with contextlib.suppress(Exception):
                count = int(bus.get(ref.bus, ref.path, ACTION, "NActions"))
                results = bus.many(
                    [
                        (ref.bus, ref.path, ACTION, "GetName", (i,), "(i)")
                        for i in range(min(count, 16))
                    ]
                )
                actions = [str(r[0]) if _ok(r) else "" for r in results]
        return {"states": _states(states), "interfaces": names, "actions": actions}

    def _text(self, ref: Ref) -> str:
        bus = self.atspi
        assert bus is not None
        count = int(bus.get(ref.bus, ref.path, TEXT, "CharacterCount"))
        if count <= 0:
            return ""
        raw = str(
            bus.call(
                ref.bus,
                ref.path,
                TEXT,
                "GetText",
                (0, min(count, MAX_VALUE * 4)),
                "(ii)",
            )[0]
        )
        if OBJECT in raw and not raw.replace(OBJECT, "").strip():
            # Rich text editors (contenteditable) keep their text in child
            # paragraphs; the root only holds embedded-object placeholders.
            parts = []
            for child_bus, child_path in bus.call(
                ref.bus, ref.path, ACC, "GetChildren"
            )[0][:500]:
                with contextlib.suppress(Exception):
                    parts.append(self._text(Ref(child_bus, child_path, "", "")))
            return "\n".join(parts)
        return raw.replace(OBJECT, "")

    def _coords(self, bus_name: str) -> int:
        """GTK 4 reports (0, 0) as every screen position on X11; its positions
        relative to the window are right. Use those there (AT-SPI WINDOW)."""
        if bus_name not in self.coord_types:
            gtk4 = False
            if self.atspi is not None and "gtk" in self._toolkit(bus_name):
                with contextlib.suppress(Exception):
                    version = str(
                        self.atspi.get(
                            bus_name, ROOT, "org.a11y.atspi.Application", "Version"
                        )
                    )
                    gtk4 = int(version.split(".")[0]) >= 4
            self.coord_types[bus_name] = WINDOW if gtk4 else SCREEN
        return self.coord_types[bus_name]

    def _extents(
        self, ref: Ref, bound: BoundWindow | None = None
    ) -> tuple[int, int, int, int]:
        """Screen rectangle of an element (window-relative toolkits translated)."""
        assert self.atspi is not None
        kind = self._coords(ref.bus)
        try:
            x, y, width, height = self.atspi.call(
                ref.bus, ref.path, COMPONENT, "GetExtents", (kind,), "(u)"
            )[0]
        except Exception as exc:  # noqa: BLE001 -- reported as an action failure
            raise DriverError(
                "UNSUPPORTED_ACTION", "The element has no on-screen position"
            ) from exc
        target = bound or self.extent_bound
        if target is not None and kind == WINDOW:
            ox, oy = self._content_origin(target.window)
            dx, dy = self._popup_offset(ref, target)
            x, y = x + ox + dx, y + oy + dy
        elif target is not None:
            dx, dy = self._screen_error(ref, target, (x, y, width, height))
            x, y = x - dx, y - dy
        return x, y, width, height

    def _screen_error(
        self, ref: Ref, bound: BoundWindow, box: tuple[int, int, int, int]
    ) -> tuple[int, int]:
        """How far a GTK-based toolkit's screen position is off.

        LibreOffice adds the window frame's position instead of its content's
        (off by the title bar). Positions relative to the window are right
        there; they only do not apply to elements of popup windows."""
        if "gtk" not in self._toolkit(ref.bus):
            return 0, 0
        x, y, width, height = box
        with contextlib.suppress(Exception):
            wx, wy = self.atspi.call(
                ref.bus, ref.path, COMPONENT, "GetExtents", (WINDOW,), "(u)"
            )[0][:2]
            ox, oy, _, _ = self._geometry(bound.window)
            dx, dy = x - (wx + ox), y - (wy + oy)
            if (abs(dx) > 2 or abs(dy) > 2) and not self._in_popup(
                bound, x + width // 2, y + height // 2
            ):
                return dx, dy
        return 0, 0

    def _on_screen_center(self, bound: BoundWindow, ref: Ref) -> tuple[int, int] | None:
        """The element's center if it is shown inside its window (or a popup)."""
        with contextlib.suppress(Exception):
            if not _has(
                _states(self.atspi.call(ref.bus, ref.path, ACC, "GetState")), "showing"
            ):
                return None
            x, y, width, height = self._extents(ref, bound)
            if width <= 0 or height <= 0:
                return None
            cx, cy = x + width // 2, y + height // 2
            screen = self.root.get_geometry()
            if 0 <= cx < screen.width and 0 <= cy < screen.height:
                return cx, cy
        return None

    def _center(self, ref: Ref, bound: BoundWindow | None = None) -> tuple[int, int]:
        x, y, width, height = self._extents(ref, bound)
        return x + width // 2, y + height // 2

    async def _visible_point(self, bound: BoundWindow, ref: Ref) -> tuple[int, int]:
        """The center of the part of an element that is inside the window."""
        wx, wy, ww, wh = self._geometry(bound.window)
        x, y, width, height = self._extents(ref, bound)
        left, top = max(x, wx), max(y, wy)
        right, bottom = min(x + width, wx + ww), min(y + height, wy + wh)
        if right - left >= 2 and bottom - top >= 2:
            return (left + right) // 2, (top + bottom) // 2
        return await self._visible_center(bound, ref)

    async def _visible_center(self, bound: BoundWindow, ref: Ref) -> tuple[int, int]:
        """Scroll an element into the window if needed and return its screen center."""
        visible = await self._bring_into_view(bound, ref)
        if visible is not None:
            return visible
        x, y, width, height = self._extents(ref, bound)
        detached = (width, height) == (0, 0)
        with contextlib.suppress(Exception):
            state = _states(self.atspi.call(ref.bus, ref.path, ACC, "GetState"))
            detached = detached and not _has(state, "showing")
        if detached:
            # The page or view that held it was replaced.
            raise DriverError(
                "STALE_ELEMENT",
                f"{ref.role} {ref.name!r} no longer exists on screen; find it again",
            )
        raise DriverError(
            "ACTION_FAILED",
            "The element is not visible inside the window; scroll it into view first",
        )

    def _view_of(self, bound: BoundWindow, ref: Ref) -> tuple[int, int, int, int]:
        """The visible area of the list, table or pane that scrolls an element
        (its nearest scrolling ancestor, cut to the window)."""
        wx, wy, ww, wh = self._geometry(bound.window)
        path = ref.path
        for _ in range(12):
            try:
                parent = self.atspi.get(ref.bus, path, ACC, "Parent")
            except Exception:  # noqa: BLE001 -- top reached
                break
            if not parent or parent[1] in {ROOT, "/org/a11y/atspi/null"}:
                break
            path = parent[1]
            with contextlib.suppress(Exception):
                role = _role(self.atspi.call(ref.bus, path, ACC, "GetRoleName")[0])
                if role in SCROLLING_ROLES:
                    x, y, width, height = self._extents(
                        Ref(ref.bus, path, role, ""), bound
                    )
                    left, top = max(x, wx), max(y, wy)
                    right = min(x + width, wx + ww)
                    bottom = min(y + height, wy + wh)
                    if right - left > 8 and bottom - top > 8:
                        return left, top, right - left, bottom - top
        return wx, wy, ww, wh

    async def _bring_into_view(
        self, bound: BoundWindow, ref: Ref
    ) -> tuple[int, int] | None:
        """Make an element visible and return its center: the toolkit's
        ScrollTo, else the mouse wheel over its scrolled view (GTK tree views
        implement no ScrollTo), else focusing it (lists scroll to their cursor)."""
        bus = self.atspi
        assert bus is not None
        view = None

        def shown() -> tuple[tuple[int, int] | None, tuple[int, int, int, int]]:
            x, y, width, height = self._extents(ref, bound)
            vx, vy, vw, vh = view or self._geometry(bound.window)
            cx, cy = x + width // 2, y + height // 2
            inside = (
                width > 0 and height > 0 and vx <= cx < vx + vw and vy <= cy < vy + vh
            )
            return ((cx, cy) if inside else None), (x, y, width, height)

        center, box = shown()
        if center is not None:
            return center
        with contextlib.suppress(Exception):
            bus.call(
                ref.bus, ref.path, COMPONENT, "ScrollTo", (SCROLL_ANYWHERE,), "(u)"
            )
            await asyncio.sleep(0.25)
            center, box = shown()
            if center is not None:
                return center
        if box[2] <= 0 or box[3] <= 0:
            return None  # no position at all: nothing to scroll towards
        view = self._view_of(bound, ref)
        vx, vy, vw, vh = view
        for _ in range(12):
            center, box = shown()
            if center is not None:
                return center
            cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2
            if cy >= vy + vh or cy < vy:
                button, distance = (5 if cy >= vy + vh else 4), abs(cy - (vy + vh // 2))
            elif cx >= vx + vw or cx < vx:
                button, distance = (7 if cx >= vx + vw else 6), abs(cx - (vx + vw // 2))
            else:
                break
            for _ in range(max(1, min(10, distance // 60))):
                await self._click(bound, vx + vw // 2, vy + vh // 2, button)
            await asyncio.sleep(0.15)
            previous = box
            center, box = shown()
            if center is None and box == previous:
                break  # the view does not move: wheel scrolling has no effect
        center, box = shown()
        if center is not None:
            return center
        with contextlib.suppress(Exception):
            if _has(_states(bus.call(ref.bus, ref.path, ACC, "GetState")), "focusable"):
                bus.call(ref.bus, ref.path, COMPONENT, "GrabFocus")
                await asyncio.sleep(0.25)
        center, box = shown()
        return center

    async def _focus(self, bound: BoundWindow, ref: Ref) -> Ref:
        """Focus an element; returns it, or the element that replaced it on
        focus (Chromium swaps a search field for a combo box)."""
        bus = self.atspi
        assert bus is not None
        with contextlib.suppress(Exception):
            bus.pump()
        before = bus.focused.get(ref.bus)
        if not _has(_states(bus.call(ref.bus, ref.path, ACC, "GetState")), "focusable"):
            # A composite (date editor, toolbar, card): focus its first
            # focusable part, as clicking it would.
            nodes, _ = self._walk(ref.bus, ref.path, 300)
            part = next((n for n in nodes[1:] if _has(n["states"], "focusable")), None)
            if part is not None:
                ref = Ref(ref.bus, part["path"], part["role"], part["name"])
        with contextlib.suppress(Exception):
            bus.call(ref.bus, ref.path, COMPONENT, "GrabFocus")
        for attempt in range(2):
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                try:
                    state = _states(bus.call(ref.bus, ref.path, ACC, "GetState"))
                except Exception as exc:  # noqa: BLE001 -- transient item-view objects
                    raise DriverError(
                        "STALE_ELEMENT",
                        f"{ref.role} {ref.name!r} disappeared while focusing it",
                    ) from exc
                if _has(state, "focused"):
                    return ref
                successor = self._successor(ref, state, before)
                if successor is not None:
                    return successor
                await asyncio.sleep(0.025)
            if attempt == 0:
                x, y = await self._visible_center(bound, ref)
                await self._click(bound, x, y, 1)
        raise DriverError(
            "ACTION_FAILED",
            "The element did not receive focus; check for a blocking dialog",
        )

    def _successor(self, ref: Ref, state: int, before: str | None) -> Ref | None:
        """The newly focused field that took the place of a vanished one."""
        bus = self.atspi
        assert bus is not None
        with contextlib.suppress(Exception):
            bus.pump()
        focused = bus.focused.get(ref.bus)
        if not focused or focused in {ref.path, before}:
            return None
        with contextlib.suppress(Exception):
            role, states, name = bus.many(
                [
                    (ref.bus, focused, ACC, "GetRoleName", None, None),
                    (ref.bus, focused, ACC, "GetState", None, None),
                    (ref.bus, focused, PROPERTIES, "Get", (ACC, "Name"), "(ss)"),
                ]
            )
            gone = not _has(state, "showing") or _has(state, "defunct")
            same = _ok(name) and bool(ref.name) and _clean(name[0]) == ref.name
            if (
                (gone or same)
                and _ok(states)
                and _has(_states(states), "editable") == _has(state, "editable")
            ):
                self.touched.add((ref.bus, focused))
                return Ref(
                    ref.bus, focused, _role(role[0]) if _ok(role) else "", ref.name
                )
        return None

    async def _wait_text(self, ref: Ref, expected: str, timeout: float = 1.0) -> str:
        deadline = time.monotonic() + timeout
        actual = ""
        while True:
            with contextlib.suppress(Exception):
                actual = self._text(ref)
            if self._same(actual, expected) or time.monotonic() >= deadline:
                return actual
            await asyncio.sleep(0.05)

    @staticmethod
    def _same(actual: str, expected: str) -> bool:
        def norm(value: str) -> str:
            return value.replace("\r\n", "\n").replace(OBJECT, "").strip("\n")

        actual, expected = norm(actual), norm(expected)
        if (
            actual
            and len(set(actual)) == 1
            and actual[0] in "•●*·"
            and actual != expected
        ):
            # Password fields report one mask character per character typed.
            return len(actual) == len(expected)
        return actual == expected

    def _toolkit(self, bus_name: str) -> str:
        if bus_name not in self.toolkits:
            name = ""
            with contextlib.suppress(Exception):
                name = str(
                    self.atspi.get(
                        bus_name, ROOT, "org.a11y.atspi.Application", "ToolkitName"
                    )
                ).casefold()
            self.toolkits[bus_name] = name
        return self.toolkits[bus_name]
