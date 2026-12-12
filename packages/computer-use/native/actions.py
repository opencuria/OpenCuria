"""Element actions: clicks, values, dates, options and text selection."""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from typing import Any, Callable

from common import (
    ACC,
    ACTION,
    CELL_ROLES,
    CLICK_ACTIONS,
    EDITABLE,
    FIELD_ROLES,
    GENERIC_ACTIONS,
    MAX_INPUT_TEXT,
    OPTION_ROLES,
    PROPERTIES,
    TEXT,
    VALUE,
    BoundWindow,
    Click,
    DriverError,
    Ref,
    Request,
    click_options,
    format_number,
    has_state,
    shorten,
    state_bits,
)
from desktop import Desktop

DATE_ROLES = {"date editor", "time editor", "date time"}
#: Non-editable controls whose value is one of their options.
CHOICE_ROLES = {
    "combo box", "list box", "list", "menu button", "push button", "page tab list",
    "tree", "table",
}  # fmt: skip
#: How date and time editors name their segments, in a few languages.
DATE_WORDS = {
    "year": ("year", "jahr", "année", "año", "anno", "jaar"),
    "month": ("month", "monat", "mois", "mes", "mese", "maand"),
    "day": ("day", "tag", "jour", "día", "giorno", "dag"),
    "hour": ("hour", "stunde", "heure", "hora", "ora", "uur"),
    "minute": ("minute", "minuten", "minuto", "minuut"),
    "ampm": ("am/pm", "vormittag", "a.m.", "meridiem"),
}


def _first_action(lowered: list[str], names: tuple[str, ...]) -> int | None:
    """Return the index of the first of *names* among an element's actions."""
    return next((lowered.index(name) for name in names if name in lowered), None)


def _date_wanted(text: str) -> dict[str, int] | None:
    """Return the segments a date or a time sets; None for other text.

    Dates are "2024-05-01", optionally with a time ("2024-05-01 9:30"); times
    are "9:30".
    """
    date = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{1,2}):(\d{2}))?", text)
    if date:
        wanted = {"year": int(date[1]), "month": int(date[2]), "day": int(date[3])}
        if date[4]:
            wanted.update(hour=int(date[4]), minute=int(date[5]))
        return wanted
    clock = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if clock:
        return {"hour": int(clock[1]), "minute": int(clock[2])}
    return None


def _choose(options: list[dict[str, Any]], wanted: str) -> dict[str, Any] | None:
    """Return the option named *wanted*: exactly, by prefix, or by a part of its name."""
    tests: tuple[Callable[[str], bool], ...] = (
        lambda name: name == wanted,
        lambda name: name.startswith(wanted),
        lambda name: wanted in name,
    )
    for test in tests:
        matches = [n for n in options if test(n["name"].casefold())]
        if len({m["name"] for m in matches}) == 1:
            return matches[0]
        if len(matches) > 1:
            raise DriverError(
                "AMBIGUOUS",
                "Several options match: "
                + ", ".join(sorted({m["name"] for m in matches})[:10]),
            )
    return None


class ActionMixin(Desktop):
    """Operate elements through their accessibility interfaces."""

    def _do_action(self, ref: Ref, index: int) -> bool:
        """Run an element's action by index; whether the toolkit accepted it."""
        return bool(
            self._accessibility().call(
                Request(ref.bus, ref.path, ACTION, "DoAction", (index,), "(i)")
            )[0]
        )

    async def _click_element(
        self, bound: BoundWindow, ref: Ref, args: dict[str, Any]
    ) -> None:
        button, count = click_options(args)
        plain = count == 1 and not args.get("durationMs") and not args.get("key")
        info = self._info(ref)
        lowered = [action.lower() for action in info["actions"]]
        if plain and await self._semantic_click(bound, ref, info, button):
            return
        try:
            x, y = await self._visible_center(bound, ref)
        except DriverError:
            generic = [
                i
                for i, action in enumerate(lowered)
                if action in GENERIC_ACTIONS - {""}
            ]
            if plain and button == 1 and generic:
                self._do_action(ref, generic[0])
                return
            raise
        await self._click(
            bound,
            Click(x, y, button, count, args.get("durationMs", 0), args.get("key")),
        )

    async def _semantic_click(
        self, bound: BoundWindow, ref: Ref, info: dict[str, Any], button: int
    ) -> bool:
        """Do a plain left or right click the way the element prefers.

        False when a pointer click at its position is needed.
        """
        lowered = [action.lower() for action in info["actions"]]
        if button == 3:
            return "showcontextmenu" in lowered and self._do_action(
                ref, lowered.index("showcontextmenu")
            )
        if button != 1:
            return False
        if has_state(info["states"], "editable") and ref.role in FIELD_ROLES:
            await self._focus(bound, ref)
            return True
        if "gtk" in self._toolkit(ref.bus) and ref.role not in {"menu", "page tab"}:
            # GTK runs an action that opens a modal dialog inside the
            # accessibility request, which blocks every further request to
            # the app until the dialog closes. A pointer click does not.
            point = self._on_screen_center(bound, ref)
            if point is not None:
                await self._click(bound, Click(*point))
                return True
        # A click selects a row or cell; "activate" on those opens them.
        verbs = (
            ("click", "press", "select")
            if ref.role in CELL_ROLES | {"list item", "tree item", "icon"}
            else CLICK_ACTIONS
        )
        index = _first_action(lowered, verbs)
        return index is not None and self._do_action(ref, index)

    async def _set_value(
        self, bound: BoundWindow, ref: Ref, value: object
    ) -> dict[str, Any]:
        info = self._info(ref)
        if isinstance(value, bool):
            return await self._set_checked(bound, ref, info, checked=value)
        if isinstance(value, (int, float)) and "Value" in info["interfaces"]:
            return await self._set_number(ref, value)
        if not isinstance(value, (str, int, float)):
            raise DriverError(
                "INVALID_ARGUMENT", "setValue expects a string, number or boolean"
            )
        text = str(value)
        if len(text.encode()) > MAX_INPUT_TEXT:
            raise DriverError("INVALID_ARGUMENT", "Text must be at most 64 KiB")
        return await self._set_text_value(bound, ref, text, info)

    async def _set_text_value(
        self, bound: BoundWindow, ref: Ref, text: str, info: dict[str, Any]
    ) -> dict[str, Any]:
        """Set a date, choose an option or replace a field's text."""
        interfaces = info["interfaces"]
        editable = has_state(info["states"], "editable")
        if ref.role in DATE_ROLES or (
            not editable and re.fullmatch(r"\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2}", text)
        ):
            parts = await self._set_date_parts(bound, ref, text)
            if parts is not None:
                return parts
        if not editable and ref.role in CHOICE_ROLES:
            return await self._select_option(bound, ref, text, info)
        if not editable and "Text" not in interfaces:
            raise DriverError(
                "UNSUPPORTED_ACTION", f"Element is a {ref.role}, not an editable field"
            )
        if "EditableText" in interfaces:
            ref, done = await self._set_text_contents(bound, ref, text)
            if done is not None:
                return done
        return await self._type_value(bound, ref, text, interfaces)

    async def _set_checked(
        self, bound: BoundWindow, ref: Ref, info: dict[str, Any], *, checked: bool
    ) -> dict[str, Any]:
        """Check or uncheck a check box, toggle, switch or option."""
        bus = self._accessibility()
        states = info["states"]
        state = (
            "pressed"
            if ref.role == "toggle button" and not has_state(states, "checkable")
            else "checked"
        )
        if ref.role in OPTION_ROLES and not has_state(states, "checkable"):
            state = "selected"
        if has_state(states, state) != checked:
            await self._click_element(bound, ref, {})
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                await asyncio.sleep(0.05)
                reply = bus.call(Request(ref.bus, ref.path, ACC, "GetState"))
                if has_state(state_bits(reply), state) == checked:
                    break
        reply = bus.call(Request(ref.bus, ref.path, ACC, "GetState"))
        current = has_state(state_bits(reply), state)
        if current != checked:
            raise DriverError(
                "ACTION_FAILED",
                f"The element is still {'checked' if current else 'unchecked'}",
            )
        return {"checked": current}

    async def _set_number(self, ref: Ref, value: float) -> dict[str, Any]:
        """Set a slider, spin button or other range control."""
        bus = self._accessibility()
        bus.call(
            Request(
                ref.bus,
                ref.path,
                PROPERTIES,
                "Set",
                (VALUE, "CurrentValue", bus.GLib.Variant("d", float(value))),
                "(ssv)",
            )
        )
        await asyncio.sleep(0.1)
        current = bus.get_float(ref.bus, ref.path, VALUE, "CurrentValue")
        if abs(current - float(value)) > 1e-6:
            raise DriverError(
                "ACTION_FAILED",
                f"The control accepted {format_number(current)} instead of {format_number(value)}",
            )
        return {"value": current}

    async def _set_text_contents(
        self, bound: BoundWindow, ref: Ref, text: str
    ) -> tuple[Ref, dict[str, Any] | None]:
        """Replace a field's text through EditableText.

        Returns the field (it may be replaced on focus) and the result, None
        when the text did not arrive.
        """
        bus = self._accessibility()
        # Focus first, like typing would: a following pressKey("Return")
        # must reach this field.
        with contextlib.suppress(Exception):
            ref = await self._focus(bound, ref)
        with contextlib.suppress(Exception):
            if bus.call(
                Request(ref.bus, ref.path, EDITABLE, "SetTextContents", (text,), "(s)")
            )[0]:
                actual = await self._wait_text(ref, text, 0.5)
                if self._same(actual, text):
                    with contextlib.suppress(Exception):
                        bus.call(
                            Request(
                                ref.bus,
                                ref.path,
                                TEXT,
                                "SetCaretOffset",
                                (len(actual),),
                                "(i)",
                            )
                        )
                    return ref, {"value": actual}
        return ref, None

    async def _select_all_text(self, ref: Ref, count: int) -> bool:
        """Select all *count* characters of a field through its Text interface."""
        bus = self._accessibility()
        selected = False
        with contextlib.suppress(Exception):
            if int(bus.call(Request(ref.bus, ref.path, TEXT, "GetNSelections"))[0]):
                request = Request(
                    ref.bus, ref.path, TEXT, "SetSelection", (0, 0, count), "(iii)"
                )
            else:
                request = Request(
                    ref.bus, ref.path, TEXT, "AddSelection", (0, count), "(ii)"
                )
            selected = bool(bus.call(request)[0])
            await asyncio.sleep(0.03)
            start, end = bus.call(
                Request(ref.bus, ref.path, TEXT, "GetSelection", (0,), "(i)")
            )
            selected = selected and start == 0 and end >= count
        return selected

    async def _type_value(
        self, bound: BoundWindow, ref: Ref, text: str, interfaces: set[str]
    ) -> dict[str, Any]:
        """Replace a field's text by selecting it all and pasting the new one."""
        bus = self._accessibility()
        actual = ""
        for attempt in range(2):
            ref = await self._focus(bound, ref)
            count = 0
            with contextlib.suppress(Exception):
                count = bus.get_int(ref.bus, ref.path, TEXT, "CharacterCount")
            selected = False
            if count and attempt == 0 and "Text" in interfaces:
                selected = await self._select_all_text(ref, count)
            if count and not selected:
                await self._press(bound, "Control_L+a")
            if count:
                await self._press(bound, "BackSpace")
            if text:
                await self._paste_text(bound, text)
            actual = await self._wait_text(ref, text, 1.5)
            if self._same(actual, text):
                return {
                    "value": "•" * len(text) if ref.role == "password text" else actual
                }
        raise DriverError(
            "ACTION_FAILED",
            f"The field contains {shorten(actual, 200)!r} instead of the requested value",
        )

    def _date_segments(self, ref: Ref) -> dict[str, dict[str, Any]]:
        """Return the spin buttons of a date/time editor by the segment they set."""
        nodes, _ = self._walk(ref.bus, ref.path, 200)
        segments: dict[str, dict[str, Any]] = {}
        for node in nodes:
            if node["role"] not in {"spin button", "spin box"}:
                continue
            label = node["name"].casefold()
            for key, names in DATE_WORDS.items():
                if any(label.startswith(name) or f" {name}" in label for name in names):
                    segments.setdefault(key, node)
        return segments

    async def _set_date_parts(
        self, bound: BoundWindow, ref: Ref, text: str
    ) -> dict[str, Any] | None:
        """Fill date/time editors segment by segment (any locale order)."""
        wanted = _date_wanted(text)
        if wanted is None:
            return None
        segments = self._date_segments(ref)
        if not all(key in segments for key in wanted if key != "hour") or not segments:
            return None
        if "hour" in wanted and "ampm" in segments:
            hour = wanted["hour"]
            wanted["ampm"] = 2 if hour >= 12 else 1
            wanted["hour"] = hour % 12 or 12
        for key, number in wanted.items():
            node = segments.get(key)
            if node is None:
                return None
            # Typing digits is what every date widget accepts (setting the
            # value property is ignored by some, such as Chromium's).
            await self._focus(
                bound, Ref(ref.bus, node["path"], node["role"], node["name"])
            )
            if key == "ampm":
                digits = "A" if number == 1 else "P"
            else:
                digits = str(number).zfill(4 if key == "year" else 2)
            await self._type_characters(bound, digits)
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.15)
        bus = self._accessibility()
        for key, number in wanted.items():
            current = bus.get_float(
                ref.bus, segments[key]["path"], VALUE, "CurrentValue"
            )
            if round(current) != number:
                raise DriverError(
                    "ACTION_FAILED",
                    f"The {key} field shows {format_number(current)} instead of {number}",
                )
        return {"value": text}

    def _options(
        self, bound: BoundWindow, ref: Ref, *, showing_only: bool = False
    ) -> list[dict[str, Any]]:
        """Return the named options of a list or combo box and of its open popups."""
        nodes, _ = self._walk(ref.bus, ref.path, 3000)
        options = [
            n for n in nodes[1:] if n["role"] in OPTION_ROLES and n["name"]
            and (not showing_only or has_state(n["states"], "showing"))
        ]  # fmt: skip
        for root in self._popup_roots(bound, ref.bus):
            more, _ = self._walk(ref.bus, root, 3000)
            options += [
                n
                for n in more
                if n["role"] in OPTION_ROLES
                and n["name"]
                and has_state(n["states"], "showing")
            ]
        return options

    def _choice_state(self, ref: Ref) -> tuple[str, bool]:
        """Return the control's name and whether it is the current choice.

        GTK/Qt combo names show the current choice; web combo names are labels.
        """
        nodes, _ = self._walk(ref.bus, ref.path, 3000)
        if not nodes:
            raise DriverError("STALE_ELEMENT", "The list disappeared")
        names = {n["name"].casefold() for n in nodes[1:] if n["role"] in OPTION_ROLES}
        return nodes[0]["name"], nodes[0]["name"].casefold() in names

    async def _pick_option(
        self,
        bound: BoundWindow,
        ref: Ref,
        option: dict[str, Any],
        *,
        pointer: bool = False,
    ) -> None:
        """Choose an option by its action, or (*pointer*) by clicking it."""
        target = Ref(ref.bus, option["path"], option["role"], option["name"])
        if pointer and has_state(option["states"], "showing"):
            await self._click(bound, Click(*self._center(target, bound)))
        else:
            lowered = [a.lower() for a in self._info(target)["actions"]]
            index = _first_action(lowered, ("select", "click", "press", "activate"))
            if index is None:
                return  # no semantic choice: use the popup below
            self._do_action(target, index)
        self._mark()
        await self._settle(bound)

    async def _expand(self, bound: BoundWindow, ref: Ref, info: dict[str, Any]) -> None:
        """Open a combo box's popup by its action, or by clicking it."""
        lowered = [a.lower() for a in info["actions"]]
        index = _first_action(lowered, ("open", "expand", "showmenu", "press", "click"))
        if index is not None:
            self._do_action(ref, index)
        else:
            x, y = await self._visible_center(bound, ref)
            await self._click(bound, Click(x, y))
        self._mark()
        await self._settle(bound)

    def _shows_choice(
        self, nodes: list[dict[str, Any]], option: dict[str, Any], *, reflects: bool
    ) -> bool:
        """Whether a control's tree shows *option* as its choice."""
        top = nodes[0]
        if reflects:
            return top["name"].casefold() == option["name"].casefold()
        own = " ".join(
            filter(
                None,
                [top["name"], top["value"], self._selected_option(nodes, top)],
            )
        )
        return option["name"].casefold() in own.casefold() or any(
            n["name"] == option["name"] and has_state(n["states"], "selected")
            for n in nodes[1:]
        )

    async def _confirmed(
        self, ref: Ref, option: dict[str, Any], *, reflects: bool
    ) -> bool:
        """Wait up to 1.2 s for the control to show *option* as chosen."""
        deadline = time.monotonic() + 1.2
        while True:
            nodes, _ = self._walk(ref.bus, ref.path, 3000)
            if nodes and self._shows_choice(nodes, option, reflects=reflects):
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.1)

    async def _select_option(
        self, bound: BoundWindow, ref: Ref, text: str, info: dict[str, Any]
    ) -> dict[str, Any]:
        """Choose an option of a combo box or list by its visible text."""
        wanted = text.casefold().strip()
        before, reflects = self._choice_state(ref)
        if reflects and before.casefold() == wanted:
            return {"value": before}
        option = _choose(self._options(bound, ref), wanted)
        if option is not None:
            await self._pick_option(bound, ref, option)
            if await self._confirmed(ref, option, reflects=reflects):
                return {"value": option["name"]}
        # Toolkits such as Qt only commit choices made in the open popup.
        await self._expand(bound, ref, info)
        options = self._options(bound, ref, showing_only=True) or self._options(
            bound, ref
        )
        option = _choose(options, wanted)
        if option is None:
            names = sorted({n["name"] for n in options})
            with contextlib.suppress(Exception):
                await self._press(bound, "Escape")
            raise DriverError(
                "NOT_FOUND",
                f"No option named {text!r}. Options: {', '.join(names[:20]) or 'none found'}",
            )
        await self._pick_option(bound, ref, option, pointer=True)
        if await self._confirmed(ref, option, reflects=reflects):
            return {"value": option["name"]}
        raise DriverError(
            "ACTION_FAILED", f"Selecting {option['name']!r} could not be confirmed"
        )

    async def _select_text(
        self, bound: BoundWindow, ref: Ref, args: dict[str, Any]
    ) -> None:
        bus = self._accessibility()
        needle = args.get("text")
        if not isinstance(needle, str) or not needle:
            raise DriverError("INVALID_ARGUMENT", "selectText needs the text to select")
        content = self._text(ref)
        prefix, suffix = args.get("prefix") or "", args.get("suffix") or ""
        matches = [
            m.start() for m in re.finditer(re.escape(needle), content)
            if content[: m.start()].endswith(prefix) and content[m.start() + len(needle):].startswith(suffix)
        ]  # fmt: skip
        if not matches:
            raise DriverError(
                "NOT_FOUND", f"{needle!r} does not occur in the element's text"
            )
        if len(matches) > 1:
            raise DriverError(
                "AMBIGUOUS",
                f"{needle!r} occurs {len(matches)} times; pass prefix or suffix",
            )
        start, end = matches[0], matches[0] + len(needle)
        await self._focus(bound, ref)
        kind = args.get("selectionType", "text")
        if kind == "text":
            if int(bus.call(Request(ref.bus, ref.path, TEXT, "GetNSelections"))[0]):
                request = Request(
                    ref.bus, ref.path, TEXT, "SetSelection", (0, start, end), "(iii)"
                )
            else:
                request = Request(
                    ref.bus, ref.path, TEXT, "AddSelection", (start, end), "(ii)"
                )
        elif kind in {"cursor_before", "cursor_after"}:
            request = Request(
                ref.bus,
                ref.path,
                TEXT,
                "SetCaretOffset",
                (start if kind == "cursor_before" else end,),
                "(i)",
            )
        else:
            raise DriverError(
                "INVALID_ARGUMENT",
                "selectionType must be text, cursor_before or cursor_after",
            )
        if not bus.call(request)[0]:
            raise DriverError(
                "ACTION_FAILED", "The application rejected the text selection"
            )

    def _insert(self, ref: Ref, text: str) -> None:
        """Insert at the caret through EditableText, replacing a selection."""
        bus = self._accessibility()
        position = max(0, bus.get_int(ref.bus, ref.path, TEXT, "CaretOffset"))
        selections = int(
            bus.call(Request(ref.bus, ref.path, TEXT, "GetNSelections"))[0]
        )
        for index in reversed(range(selections)):
            start, end = bus.call(
                Request(ref.bus, ref.path, TEXT, "GetSelection", (index,), "(i)")
            )
            if end > start:
                position = start
                if not bus.call(
                    Request(
                        ref.bus, ref.path, EDITABLE, "DeleteText", (start, end), "(ii)"
                    )
                )[0]:
                    raise DriverError(
                        "ACTION_FAILED", "Selected text could not be replaced"
                    )
        insertion_length, offset_length = self._text_lengths(ref, text)
        if not bus.call(
            Request(
                ref.bus,
                ref.path,
                EDITABLE,
                "InsertText",
                (position, text, insertion_length),
                "(isi)",
            )
        )[0]:
            raise DriverError("ACTION_FAILED", "Text insertion was rejected")
        with contextlib.suppress(Exception):
            bus.call(
                Request(
                    ref.bus,
                    ref.path,
                    TEXT,
                    "SetCaretOffset",
                    (position + offset_length,),
                    "(i)",
                )
            )

    def _text_lengths(self, ref: Ref, text: str) -> tuple[int, int]:
        """Use the bridge's insertion-length and character-offset conventions."""
        toolkit = self._toolkit(ref.bus)
        if toolkit.startswith("qt"):
            # Qt 5's AT-SPI bridge applies InsertText.length to QString.resize,
            # although AT-SPI specifies UTF-8 bytes. Bytes append garbage for
            # non-ASCII input; QString and Qt text offsets use UTF-16 units.
            units = len(text.encode("utf-16-le")) // 2
            return units, units
        return len(text.encode("utf-8")), len(text)
