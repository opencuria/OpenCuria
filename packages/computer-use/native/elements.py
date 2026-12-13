"""Element identity, text and on-screen geometry, scrolling and focus."""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import TYPE_CHECKING, Any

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
    Click,
    DriverError,
    Ref,
    Request,
    answered,
    clean_text,
    has_state,
    role_name,
    state_bits,
)
from desktop import Desktop

if TYPE_CHECKING:
    from atspi import AtspiBus

#: Where AT-SPI parents end: the desktop root and the null object.
TOP_PATHS = {ROOT, "/org/a11y/atspi/null"}
APPLICATION = "org.a11y.atspi.Application"


def _wheel_step(
    box: tuple[int, int, int, int], view: tuple[int, int, int, int]
) -> tuple[int, int] | None:
    """Return the wheel button towards a box outside a view and how far it is off."""
    vx, vy, vw, vh = view
    cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2
    if cy >= vy + vh or cy < vy:
        return (5 if cy >= vy + vh else 4), abs(cy - (vy + vh // 2))
    if cx >= vx + vw or cx < vx:
        return (7 if cx >= vx + vw else 6), abs(cx - (vx + vw // 2))
    return None


class ElementMixin(Desktop):
    """Resolve shown element IDs and bring elements into view and focus."""

    def _accessibility(self) -> AtspiBus:
        """Return the accessibility bus; what needs it fails without it."""
        if self.atspi is None:
            raise DriverError("UNSUPPORTED_ACTION", "Accessibility is unavailable")
        return self.atspi

    def _ref(self, bound: BoundWindow, identifier: object) -> Ref:
        ref = self._lookup(bound, identifier)
        self.touched.add((ref.bus, ref.path))
        return ref

    def _lookup(self, bound: BoundWindow, identifier: object) -> Ref:
        if not isinstance(identifier, int) or isinstance(identifier, bool):
            raise DriverError("INVALID_ARGUMENT", "An element ID must be an integer")
        ref = bound.refs.get(identifier)
        if ref is None:
            raise DriverError(
                "STALE_ELEMENT",
                f"Element {identifier} is unknown for this window; read the state or use find()",
            )
        bus = self._accessibility()
        try:
            role, states = bus.many(
                [
                    Request(ref.bus, ref.path, ACC, "GetRoleName"),
                    Request(ref.bus, ref.path, ACC, "GetState"),
                ]
            )
        except Exception as exc:
            raise DriverError(
                "STALE_ELEMENT", f"Element {identifier} no longer exists"
            ) from exc
        if (
            not answered(role)
            or not answered(states)
            or has_state(state_bits(states), "defunct")
        ):
            raise DriverError(
                "STALE_ELEMENT",
                f"Element {identifier} ({ref.role} {ref.name!r}) no longer exists; find it again",
            )
        if role_name(role[0]) != ref.role:
            raise DriverError(
                "STALE_ELEMENT", f"Element {identifier} was replaced; find it again"
            )
        return ref

    def _info(self, ref: Ref) -> dict[str, Any]:
        bus = self._accessibility()
        states, interfaces = bus.many(
            [
                Request(ref.bus, ref.path, ACC, "GetState"),
                Request(ref.bus, ref.path, ACC, "GetInterfaces"),
            ]
        )
        names = {
            str(item).rsplit(".", 1)[-1]
            for item in (interfaces[0] if answered(interfaces) else ())
        }
        actions: list[str] = []
        if "Action" in names:
            with contextlib.suppress(Exception):
                count = bus.get_int(ref.bus, ref.path, ACTION, "NActions")
                results = bus.many(
                    [
                        Request(ref.bus, ref.path, ACTION, "GetName", (i,), "(i)")
                        for i in range(min(count, 16))
                    ]
                )
                actions = [str(r[0]) if answered(r) else "" for r in results]
        return {"states": state_bits(states), "interfaces": names, "actions": actions}

    def _text(self, ref: Ref) -> str:
        bus = self._accessibility()
        count = bus.get_int(ref.bus, ref.path, TEXT, "CharacterCount")
        if count <= 0:
            return ""
        raw = str(
            bus.call(
                Request(
                    ref.bus,
                    ref.path,
                    TEXT,
                    "GetText",
                    (0, min(count, MAX_VALUE * 4)),
                    "(ii)",
                )
            )[0]
        )
        if OBJECT in raw and not raw.replace(OBJECT, "").strip():
            # Rich text editors (contenteditable) keep their text in child
            # paragraphs; the root only holds embedded-object placeholders.
            parts: list[str] = []
            children = bus.call(Request(ref.bus, ref.path, ACC, "GetChildren"))[0]
            for child_bus, child_path in children[:500]:
                with contextlib.suppress(Exception):
                    parts.append(self._text(Ref(child_bus, child_path, "", "")))
            return "\n".join(parts)
        return raw.replace(OBJECT, "")

    def _coords(self, bus_name: str) -> int:
        """Return the AT-SPI coordinate type to read an application's positions in.

        GTK 4 reports (0, 0) as every screen position on X11; its positions
        relative to the window are right. Use those there (AT-SPI WINDOW).
        """
        if bus_name not in self.coord_types:
            gtk4 = False
            if self.atspi is not None and "gtk" in self._toolkit(bus_name):
                with contextlib.suppress(Exception):
                    version = self.atspi.get_text(
                        bus_name, ROOT, APPLICATION, "Version"
                    )
                    gtk4 = int(version.split(".")[0]) >= 4
            self.coord_types[bus_name] = WINDOW if gtk4 else SCREEN
        return self.coord_types[bus_name]

    def _extents(
        self, ref: Ref, bound: BoundWindow | None = None
    ) -> tuple[int, int, int, int]:
        """Screen rectangle of an element (window-relative toolkits translated)."""
        bus = self._accessibility()
        kind = self._coords(ref.bus)
        try:
            x, y, width, height = bus.call(
                Request(ref.bus, ref.path, COMPONENT, "GetExtents", (kind,), "(u)")
            )[0]
        except Exception as exc:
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
        there; they only do not apply to elements of popup windows.
        """
        bus = self.atspi
        if bus is None or "gtk" not in self._toolkit(ref.bus):
            return 0, 0
        x, y, width, height = box
        with contextlib.suppress(Exception):
            wx, wy = bus.call(
                Request(ref.bus, ref.path, COMPONENT, "GetExtents", (WINDOW,), "(u)")
            )[0][:2]
            ox, oy, _, _ = self._geometry(bound.window)
            dx, dy = x - (wx + ox), y - (wy + oy)
            if (abs(dx) > 2 or abs(dy) > 2) and not self._in_popup(
                bound, x + width // 2, y + height // 2
            ):
                return dx, dy
        return 0, 0

    def _showing(self, ref: Ref) -> bool:
        """Whether the toolkit reports an element as showing (False if unknown)."""
        bus = self.atspi
        if bus is None:
            return False
        try:
            state = bus.call(Request(ref.bus, ref.path, ACC, "GetState"))
        except Exception:  # noqa: BLE001 -- a vanished element shows nothing
            return False
        return has_state(state_bits(state), "showing")

    def _on_screen_center(self, bound: BoundWindow, ref: Ref) -> tuple[int, int] | None:
        """Return the element's center if it is shown inside its window (or a popup)."""
        with contextlib.suppress(Exception):
            if not self._showing(ref):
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
        """Return the center of the part of an element that is inside the window."""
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
        _, _, width, height = self._extents(ref, bound)
        detached = (width, height) == (0, 0)
        with contextlib.suppress(Exception):
            state = state_bits(
                self._accessibility().call(Request(ref.bus, ref.path, ACC, "GetState"))
            )
            detached = detached and not has_state(state, "showing")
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

    def _parent(self, bus_name: str, path: str) -> str | None:
        """Return the path of an object's parent; None at the top or when unknown."""
        try:
            parent = self._accessibility().get_object(bus_name, path, ACC, "Parent")
        except Exception:  # noqa: BLE001 -- top reached
            return None
        if parent is None or parent[1] in TOP_PATHS:
            return None
        return parent[1]

    def _view_of(self, bound: BoundWindow, ref: Ref) -> tuple[int, int, int, int]:
        """Return the visible area of the list, table or pane that scrolls an element.

        That is its nearest scrolling ancestor, cut to the window.
        """
        wx, wy, ww, wh = self._geometry(bound.window)
        path = ref.path
        for _ in range(12):
            parent = self._parent(ref.bus, path)
            if parent is None:
                break
            path = parent
            with contextlib.suppress(Exception):
                role = role_name(
                    self._accessibility().call(
                        Request(ref.bus, path, ACC, "GetRoleName")
                    )[0]
                )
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

    def _shown(
        self, bound: BoundWindow, ref: Ref, view: tuple[int, int, int, int] | None
    ) -> tuple[tuple[int, int] | None, tuple[int, int, int, int]]:
        """Return an element's center if it lies in *view* (else None), and its box."""
        x, y, width, height = self._extents(ref, bound)
        vx, vy, vw, vh = view or self._geometry(bound.window)
        cx, cy = x + width // 2, y + height // 2
        inside = width > 0 and height > 0 and vx <= cx < vx + vw and vy <= cy < vy + vh
        return ((cx, cy) if inside else None), (x, y, width, height)

    async def _bring_into_view(
        self, bound: BoundWindow, ref: Ref
    ) -> tuple[int, int] | None:
        """Make an element visible and return its center.

        The toolkit's ScrollTo, else the mouse wheel over its scrolled view (GTK
        tree views implement no ScrollTo), else focusing it (lists scroll to
        their cursor).
        """
        bus = self._accessibility()
        center, box = self._shown(bound, ref, None)
        if center is not None:
            return center
        with contextlib.suppress(Exception):
            bus.call(
                Request(
                    ref.bus, ref.path, COMPONENT, "ScrollTo", (SCROLL_ANYWHERE,), "(u)"
                )
            )
            await asyncio.sleep(0.25)
            center, box = self._shown(bound, ref, None)
            if center is not None:
                return center
        if box[2] <= 0 or box[3] <= 0:
            return None  # no position at all: nothing to scroll towards
        view = self._view_of(bound, ref)
        center = await self._wheel_into_view(bound, ref, view)
        if center is not None:
            return center
        with contextlib.suppress(Exception):
            state = bus.call(Request(ref.bus, ref.path, ACC, "GetState"))
            if has_state(state_bits(state), "focusable"):
                bus.call(Request(ref.bus, ref.path, COMPONENT, "GrabFocus"))
                await asyncio.sleep(0.25)
        center, _ = self._shown(bound, ref, view)
        return center

    async def _wheel_into_view(
        self, bound: BoundWindow, ref: Ref, view: tuple[int, int, int, int]
    ) -> tuple[int, int] | None:
        """Turn the mouse wheel over *view* until the element shows in it."""
        vx, vy, vw, vh = view
        for _ in range(12):
            center, box = self._shown(bound, ref, view)
            if center is not None:
                return center
            step = _wheel_step(box, view)
            if step is None:
                break
            button, distance = step
            for _ in range(max(1, min(10, distance // 60))):
                await self._click(bound, Click(vx + vw // 2, vy + vh // 2, button))
            await asyncio.sleep(0.15)
            previous = box
            center, box = self._shown(bound, ref, view)
            if center is None and box == previous:
                break  # the view does not move: wheel scrolling has no effect
        center, _ = self._shown(bound, ref, view)
        return center

    async def _focus(self, bound: BoundWindow, ref: Ref) -> Ref:
        """Focus an element and return it.

        Returns the element that replaced it on focus where one did (Chromium
        swaps a search field for a combo box).
        """
        bus = self._accessibility()
        with contextlib.suppress(Exception):
            bus.pump()
        before = bus.focused.get(ref.bus)
        state = bus.call(Request(ref.bus, ref.path, ACC, "GetState"))
        if not has_state(state_bits(state), "focusable"):
            # A composite (date editor, toolbar, card): focus its first
            # focusable part, as clicking it would.
            nodes, _ = self._walk(ref.bus, ref.path, 300)
            part = next(
                (n for n in nodes[1:] if has_state(n["states"], "focusable")), None
            )
            if part is not None:
                ref = Ref(ref.bus, part["path"], part["role"], part["name"])
        with contextlib.suppress(Exception):
            bus.call(Request(ref.bus, ref.path, COMPONENT, "GrabFocus"))
        for attempt in range(2):
            focused = await self._await_focus(ref, before)
            if focused is not None:
                return focused
            if attempt == 0:
                x, y = await self._visible_center(bound, ref)
                await self._click(bound, Click(x, y))
        raise DriverError(
            "ACTION_FAILED",
            "The element did not receive focus; check for a blocking dialog",
        )

    async def _await_focus(self, ref: Ref, before: str | None) -> Ref | None:
        """Return the element (or its successor) once focused; None after a second."""
        bus = self._accessibility()
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            try:
                state = state_bits(
                    bus.call(Request(ref.bus, ref.path, ACC, "GetState"))
                )
            except Exception as exc:
                raise DriverError(
                    "STALE_ELEMENT",
                    f"{ref.role} {ref.name!r} disappeared while focusing it",
                ) from exc
            if has_state(state, "focused"):
                return ref
            successor = self._successor(ref, state, before)
            if successor is not None:
                return successor
            await asyncio.sleep(0.025)
        return None

    def _successor(self, ref: Ref, state: int, before: str | None) -> Ref | None:
        """Return the newly focused field that took the place of a vanished one."""
        bus = self._accessibility()
        with contextlib.suppress(Exception):
            bus.pump()
        focused = bus.focused.get(ref.bus)
        if not focused or focused in {ref.path, before}:
            return None
        with contextlib.suppress(Exception):
            role, states, name = bus.many(
                [
                    Request(ref.bus, focused, ACC, "GetRoleName"),
                    Request(ref.bus, focused, ACC, "GetState"),
                    Request(ref.bus, focused, PROPERTIES, "Get", (ACC, "Name"), "(ss)"),
                ]
            )
            gone = not has_state(state, "showing") or has_state(state, "defunct")
            same = answered(name) and bool(ref.name) and clean_text(name[0]) == ref.name
            if (
                (gone or same)
                and answered(states)
                and has_state(state_bits(states), "editable")
                == has_state(state, "editable")
            ):
                self.touched.add((ref.bus, focused))
                return Ref(
                    ref.bus,
                    focused,
                    role_name(role[0]) if answered(role) else "",
                    ref.name,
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
                name = (
                    self._accessibility()
                    .get_text(bus_name, ROOT, APPLICATION, "ToolkitName")
                    .casefold()
                )
            self.toolkits[bus_name] = name
        return self.toolkits[bus_name]
