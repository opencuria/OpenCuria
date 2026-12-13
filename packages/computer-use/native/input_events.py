"""Keyboard and pointer input, typing and clipboard paste for a bound window."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import os
import time
from typing import TYPE_CHECKING, Any

from Xlib import XK, X, error, protocol
from Xlib.ext import xtest

from common import (
    ACC,
    WINDOW,
    BoundWindow,
    Click,
    DriverError,
    Pointer,
    Request,
    has_state,
    role_name,
)
from desktop import Desktop

if TYPE_CHECKING:
    from Xlib.xobject.drawable import Window

KEY_ALIASES = {
    "ctrl": "Control_L", "control": "Control_L", "alt": "Alt_L",
    "shift": "Shift_L", "super": "Super_L", "meta": "Super_L",
    "cmd": "Super_L", "win": "Super_L", "enter": "Return", "esc": "Escape",
    "del": "Delete", "ins": "Insert", "pgup": "Prior", "pageup": "Prior",
    "pgdn": "Next", "pagedown": "Next", "space": "space", "backspace": "BackSpace",
    "tab": "Tab", "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "home": "Home", "end": "End", "escape": "Escape", "return": "Return",
    "delete": "Delete", "plus": "plus", "minus": "minus",
}  # fmt: skip
POINTER_EVENTS = {
    "press": protocol.event.ButtonPress,
    "release": protocol.event.ButtonRelease,
    "motion": protocol.event.MotionNotify,
}


def _event_time() -> int:
    return int(time.monotonic() * 1000) & 0xFFFFFFFF


class InputMixin(Desktop):
    """Deliver keyboard and pointer input and own it per execution."""

    def _keycodes(self, chord: object) -> list[int]:
        if not isinstance(chord, str) or not chord or len(chord) > 100:
            raise DriverError("INVALID_ARGUMENT", "A bounded X11 key chord is required")
        parts = chord.split("+") if chord != "+" else ["plus"]
        keys: list[str] = []
        for raw in parts:
            key = raw.strip()
            keys.append(KEY_ALIASES.get(key.casefold(), key) if len(key) > 1 else key)
        result: list[int] = []
        for key in keys:
            keysym = XK.string_to_keysym(key)
            if not keysym and len(key) == 1:
                keysym = ord(key) if ord(key) < 0x100 else 0x01000000 + ord(key)
            code = self.connection.keysym_to_keycode(keysym) if keysym else 0
            if not keysym or not code:
                raise DriverError("INVALID_ARGUMENT", f"Unknown X11 key {key[:40]}")
            result.append(code)
        return result

    def _real_input(self, bound: BoundWindow) -> bool:
        """GTK 4 ignores synthetic (XSendEvent) input; it needs real input."""
        if bound.real_input is None:
            root = bound.root
            bound.real_input = bool(
                root is not None and self._coords(root[0]) == WINDOW
            )
        return bound.real_input

    def _request_activation(self, window: Window) -> None:
        """Raise a window and ask the window manager to activate it."""
        window.configure(stack_mode=X.Above)
        self.root.send_event(
            protocol.event.ClientMessage(
                window=window,
                client_type=self.connection.intern_atom("_NET_ACTIVE_WINDOW"),
                data=(32, [2, X.CurrentTime, 0, 0, 0]),
            ),
            event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask,
        )

    def _reactivate(self, bound: BoundWindow) -> None:
        """Ask the window manager to activate the bound window if it lost focus."""
        if self._focused(bound.window):
            return
        self._request_activation(bound.window)
        with contextlib.suppress(error.XError):
            bound.window.set_input_focus(X.RevertToParent, X.CurrentTime)
        self.connection.sync()

    async def _activate(self, bound: BoundWindow, *, real: bool = False) -> None:
        """Real input goes to the focused window: activate the bound one first."""
        if not (real or self._real_input(bound)):
            return
        self._reactivate(bound)
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            if self._focused(bound.window):
                return
            await asyncio.sleep(0.02)

    def _send_key(
        self,
        bound: BoundWindow,
        code: int,
        state: int,
        *,
        pressed: bool,
        shift: bool = False,
    ) -> None:
        """Route a key directly to the bound window without stealing focus."""
        if self._real_input(bound):
            self._reactivate(bound)
            shift_code = self.connection.keysym_to_keycode(XK.XK_Shift_L)
            if pressed and shift:
                xtest.fake_input(self.connection, X.KeyPress, shift_code)
            xtest.fake_input(
                self.connection, X.KeyPress if pressed else X.KeyRelease, code
            )
            if not pressed and shift:
                xtest.fake_input(self.connection, X.KeyRelease, shift_code)
            self.connection.sync()
            return
        event = protocol.event.KeyPress if pressed else protocol.event.KeyRelease
        bound.window.send_event(
            event(
                time=_event_time(),
                root=self.root,
                window=bound.window,
                child=X.NONE,
                root_x=0,
                root_y=0,
                event_x=0,
                event_y=0,
                state=state,
                detail=code,
                same_screen=1,
            ),
            propagate=False,
            event_mask=0,
        )
        self.connection.sync()

    def _modifier(self, code: int) -> int:
        """Resolve modifier masks from the server's active keyboard map."""
        for index, codes in enumerate(self.connection.get_modifier_mapping()):
            if code in codes:
                return 1 << index
        return 0

    def _pointer_target(self, bound: BoundWindow, x: int, y: int) -> Window:
        """Return the bound window, or a popup/menu window of any app stacked above the point."""
        try:
            child = self.root.translate_coords(self.root.id, x, y).child
            if child and child != X.NONE and child.id != bound.window.id:
                attributes = child.get_attributes()
                if (
                    attributes.override_redirect
                    and attributes.map_state == X.IsViewable
                ):
                    return child
        except error.XError:
            pass
        return bound.window

    def _send_pointer(self, bound: BoundWindow, pointer: Pointer) -> None:
        """Deliver window-relative pointer events without moving the desktop mouse."""
        x, y, kind = pointer.x, pointer.y, pointer.kind
        if pointer.real or self._real_input(bound):
            self._reactivate(bound)
            xtest.fake_input(self.connection, X.MotionNotify, x=x, y=y)
            if kind != "motion":
                xtest.fake_input(
                    self.connection,
                    X.ButtonPress if kind == "press" else X.ButtonRelease,
                    pointer.button,
                )
            self.connection.sync()
            return
        target = pointer.target or bound.window
        origin_x, origin_y, _, _ = self._geometry(target)
        event = POINTER_EVENTS[kind]
        if kind == "motion":
            target.send_event(
                protocol.event.EnterNotify(
                    time=_event_time(),
                    root=self.root, window=target, child=X.NONE,
                    root_x=x, root_y=y, event_x=x - origin_x, event_y=y - origin_y,
                    state=pointer.state, mode=X.NotifyNormal, detail=X.NotifyNonlinear,
                    flags=1,
                ),
                propagate=False,
                event_mask=0,
            )  # fmt: skip
        target.send_event(
            event(
                time=_event_time(),
                root=self.root, window=target, child=X.NONE,
                root_x=x, root_y=y, event_x=x - origin_x, event_y=y - origin_y,
                state=pointer.state, detail=pointer.button, same_screen=1,
            ),
            propagate=False,
            event_mask=0,
        )  # fmt: skip
        self.connection.sync()

    async def _click(self, bound: BoundWindow, click: Click) -> None:
        """Release modifier chords and held buttons even when a click is cancelled."""
        x, y, button = click.x, click.y, click.button
        codes = self._keycodes(click.key) if click.key else []
        target = self._pointer_target(bound, x, y)
        await self._activate(bound)
        for index in range(click.count):
            state = 0
            try:
                for code in codes:
                    self._send_key(bound, code, state, pressed=True)
                    state |= self._modifier(code)
                self._send_pointer(
                    bound, Pointer(x, y, "motion", state=state, target=target)
                )
                self._send_pointer(
                    bound, Pointer(x, y, "press", button, state, target=target)
                )
                await asyncio.sleep(click.duration_ms / 1000)
            finally:
                self._send_pointer(
                    bound,
                    Pointer(
                        x, y, "release", button, state | (1 << (7 + button)), target
                    ),
                )
                for code in reversed(codes):
                    self._send_key(bound, code, state, pressed=False)
                    state &= ~self._modifier(code)
            if index + 1 < click.count:
                await asyncio.sleep(0.03)

    async def _press(
        self, bound: BoundWindow, chord: object, duration_ms: int = 25
    ) -> None:
        codes = self._keycodes(chord)
        await self._activate(bound)
        state = 0
        try:
            for code in codes:
                self._send_key(bound, code, state, pressed=True)
                state |= self._modifier(code)
                await asyncio.sleep(0.033)
            await asyncio.sleep(duration_ms / 1000)
        finally:
            for code in reversed(codes):
                self._send_key(bound, code, state, pressed=False)
                state &= ~self._modifier(code)
                await asyncio.sleep(0.033)

    def _spare_keycode(self, character: str) -> int:
        """Return the highest keycode without symbols, to map *character* to."""
        info = self.connection.display.info
        mapping = self.connection.get_keyboard_mapping(
            info.min_keycode, info.max_keycode - info.min_keycode + 1
        )
        free = [
            info.min_keycode + offset
            for offset, symbols in enumerate(mapping)
            if not any(symbols) and info.min_keycode + offset > 8
        ]
        if not free:
            raise DriverError("UNSUPPORTED_KEY", f"No key for {character!r}")
        return free[-1]

    async def _type_characters(self, bound: BoundWindow, text: str) -> int:
        """Send printable keys, temporarily mapping characters absent from the keymap."""
        spare: int | None = None
        sent = 0
        await self._activate(bound)
        try:
            for character in text:
                special = {"\n": XK.XK_Return, "\r": XK.XK_Return, "\t": XK.XK_Tab}
                keysym = special.get(character) or (
                    ord(character)
                    if ord(character) < 0x100
                    else 0x01000000 + ord(character)
                )
                mapped = [
                    (code, index)
                    for code, index in self.connection.keysym_to_keycodes(keysym)
                    if index in (0, 1)
                ]
                if mapped:
                    code, index = mapped[0]
                    state = X.ShiftMask if index == 1 else 0
                else:
                    if spare is None:
                        spare = self._spare_keycode(character)
                    self.connection.change_keyboard_mapping(spare, [(keysym, keysym)])
                    self.connection.sync()
                    await asyncio.sleep(0.04)
                    code, state = spare, 0
                shifted = bool(state & X.ShiftMask)
                self._send_key(bound, code, state, pressed=True, shift=shifted)
                self._send_key(bound, code, state, pressed=False, shift=shifted)
                sent += 1
                if not mapped:
                    await asyncio.sleep(0.02)
        finally:
            if spare is not None:
                self.connection.change_keyboard_mapping(spare, [(0, 0)])
                self.connection.sync()
        return sent

    def cleanup_keys(self) -> None:
        """XSendEvent does not change the server's global key/button state."""
        self.connection.sync()

    def end(self) -> None:
        """Release one execution's native input ownership."""
        self.cleanup_keys()
        if self.lock_fd is not None:
            fcntl.flock(self.lock_fd, fcntl.LOCK_UN)
            os.close(self.lock_fd)
            self.lock_fd = None
        self.execution_id = ""

    async def _paste_text(self, bound: BoundWindow, text: str) -> None:
        """Paste Unicode text through the selected window's native input route."""
        if self._focused_role(bound) == "terminal":
            # Terminals paste with another shortcut and warn about multi-line
            # pastes; typing is what a person does there ("\n" presses Return).
            await self._type_characters(bound, text)
            return
        selection = self.connection.intern_atom("CLIPBOARD")
        previous_owner = self.connection.get_selection_owner(selection)
        previous_id = getattr(previous_owner, "id", 0)
        clipboard = await asyncio.create_subprocess_exec(
            "xclip",
            "-selection",
            "clipboard",
            "-quiet",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await self._own_clipboard(clipboard, text, selection, previous_id)
            await self._press(bound, "Control_L+v")
            # GTK requests TARGETS and UTF8_STRING separately. A one-request
            # clipboard owner exits too early and silently pastes nothing.
            await asyncio.sleep(0.2)
        finally:
            if clipboard.returncode is None:
                clipboard.terminate()
            try:
                await asyncio.wait_for(clipboard.wait(), 1)
            except asyncio.TimeoutError:
                clipboard.kill()
                await clipboard.wait()

    async def _own_clipboard(
        self,
        clipboard: asyncio.subprocess.Process,
        text: str,
        selection: int,
        previous_id: int,
    ) -> None:
        """Hand *text* to xclip and wait until it owns the clipboard *selection*.

        *previous_id* is the window that owned it before.
        """
        stdin = clipboard.stdin
        if stdin is None:
            raise DriverError("CLIPBOARD_UNAVAILABLE", "xclip has no input")
        stdin.write(text.encode("utf-8"))
        await stdin.drain()
        stdin.close()
        deadline = time.monotonic() + 1
        while True:
            owner = self.connection.get_selection_owner(selection)
            if getattr(owner, "id", 0) not in {0, previous_id}:
                return
            if clipboard.returncode is not None or time.monotonic() >= deadline:
                raise DriverError(
                    "CLIPBOARD_UNAVAILABLE", "Clipboard ownership was not acquired"
                )
            await asyncio.sleep(0.01)

    def _focused_role(self, bound: BoundWindow) -> str:
        """Role of the element with keyboard focus (from events, else the tree)."""
        bus = self.atspi
        if bus is None or bound.root is None:
            return ""
        focused = bus.focused.get(bound.root[0])
        if focused:
            with contextlib.suppress(Exception):
                return role_name(
                    bus.call(Request(bound.root[0], focused, ACC, "GetRoleName"), 500)[
                        0
                    ]
                )
        nodes: dict[str, dict[str, Any]] = (bound.mirror or {}).get("nodes") or {}
        for node in nodes.values():
            if has_state(node["states"], "focused") and node["role"] not in {
                "frame",
                "window",
            }:
                return node["role"]
        return ""
