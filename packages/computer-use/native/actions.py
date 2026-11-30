"""Element actions: clicks, values, dates, options and text selection."""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from typing import Any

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
    DriverError,
    Ref,
    _has,
    _number,
    _short,
    _states,
)


class ActionMixin:
    """Operate elements through their accessibility interfaces."""

    async def _click_element(
        self, bound: BoundWindow, ref: Ref, args: dict[str, Any]
    ) -> None:
        button_name = args.get("mouseButton", "left")
        button = {"left": 1, "middle": 2, "right": 3, "l": 1, "m": 2, "r": 3}.get(
            button_name
        )
        count = args.get("clickCount", 1)
        if button is None or not isinstance(count, int) or not 1 <= count <= 100:
            raise DriverError(
                "INVALID_ARGUMENT", "Unsupported mouse button or click count"
            )
        plain = count == 1 and not args.get("durationMs") and not args.get("key")
        info = self._info(ref)
        lowered = [action.lower() for action in info["actions"]]
        bus = self.atspi
        assert bus is not None
        if plain and button == 1:
            if _has(info["states"], "editable") and ref.role in FIELD_ROLES:
                await self._focus(bound, ref)
                return
            if "gtk" in self._toolkit(ref.bus) and ref.role not in {"menu", "page tab"}:
                # GTK runs an action that opens a modal dialog inside the
                # accessibility request, which blocks every further request to
                # the app until the dialog closes. A pointer click does not.
                point = self._on_screen_center(bound, ref)
                if point is not None:
                    await self._click(bound, *point, 1)
                    return
            # A click selects a row or cell; "activate" on those opens them.
            verbs = (
                ("click", "press", "select")
                if ref.role in CELL_ROLES | {"list item", "tree item", "icon"}
                else CLICK_ACTIONS
            )
            for name in verbs:
                if name in lowered:
                    if bus.call(
                        ref.bus,
                        ref.path,
                        ACTION,
                        "DoAction",
                        (lowered.index(name),),
                        "(i)",
                    )[0]:
                        return
                    break
        if plain and button == 3 and "showcontextmenu" in lowered:
            if bus.call(
                ref.bus,
                ref.path,
                ACTION,
                "DoAction",
                (lowered.index("showcontextmenu"),),
                "(i)",
            )[0]:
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
                bus.call(ref.bus, ref.path, ACTION, "DoAction", (generic[0],), "(i)")
                return
            raise
        await self._click(
            bound, x, y, button, count, args.get("durationMs", 0), args.get("key")
        )

    async def _set_value(
        self, bound: BoundWindow, ref: Ref, value: Any
    ) -> dict[str, Any]:
        bus = self.atspi
        assert bus is not None
        info = self._info(ref)
        states, interfaces = info["states"], info["interfaces"]
        if isinstance(value, bool):
            state = (
                "pressed"
                if ref.role == "toggle button" and not _has(states, "checkable")
                else "checked"
            )
            if ref.role in OPTION_ROLES and not _has(states, "checkable"):
                state = "selected"
            if _has(states, state) != value:
                await self._click_element(bound, ref, {})
                deadline = time.monotonic() + 1.5
                while time.monotonic() < deadline:
                    await asyncio.sleep(0.05)
                    if (
                        _has(
                            _states(bus.call(ref.bus, ref.path, ACC, "GetState")), state
                        )
                        == value
                    ):
                        break
            current = _has(_states(bus.call(ref.bus, ref.path, ACC, "GetState")), state)
            if current != value:
                raise DriverError(
                    "ACTION_FAILED",
                    f"The element is still {'checked' if current else 'unchecked'}",
                )
            return {"checked": current}
        if isinstance(value, (int, float)) and "Value" in interfaces:
            bus.call(
                ref.bus,
                ref.path,
                PROPERTIES,
                "Set",
                (VALUE, "CurrentValue", self.atspi.GLib.Variant("d", float(value))),
                "(ssv)",
            )
            await asyncio.sleep(0.1)
            current = float(bus.get(ref.bus, ref.path, VALUE, "CurrentValue"))
            if abs(current - float(value)) > 1e-6:
                raise DriverError(
                    "ACTION_FAILED",
                    f"The control accepted {_number(current)} instead of {_number(value)}",
                )
            return {"value": current}
        if not isinstance(value, (str, int, float)):
            raise DriverError(
                "INVALID_ARGUMENT", "setValue expects a string, number or boolean"
            )
        text = str(value)
        if len(text.encode()) > MAX_INPUT_TEXT:
            raise DriverError("INVALID_ARGUMENT", "Text must be at most 64 KiB")
        if ref.role in {"date editor", "time editor", "date time"} or (
            not _has(states, "editable")
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2}", text)
        ):
            parts = await self._set_date_parts(bound, ref, text)
            if parts is not None:
                return parts
        if not _has(states, "editable") and ref.role in {
            "combo box",
            "list box",
            "list",
            "menu button",
            "push button",
            "page tab list",
            "tree",
            "table",
        }:
            return await self._select_option(bound, ref, text, info)
        if not _has(states, "editable") and "Text" not in interfaces:
            raise DriverError(
                "UNSUPPORTED_ACTION", f"Element is a {ref.role}, not an editable field"
            )
        if "EditableText" in interfaces:
            # Focus first, like typing would: a following pressKey("Return")
            # must reach this field.
            with contextlib.suppress(Exception):
                ref = await self._focus(bound, ref)
            with contextlib.suppress(Exception):
                if bus.call(
                    ref.bus, ref.path, EDITABLE, "SetTextContents", (text,), "(s)"
                )[0]:
                    actual = await self._wait_text(ref, text, 0.5)
                    if self._same(actual, text):
                        with contextlib.suppress(Exception):
                            bus.call(
                                ref.bus,
                                ref.path,
                                TEXT,
                                "SetCaretOffset",
                                (len(actual),),
                                "(i)",
                            )
                        return {"value": actual}
        for attempt in range(2):
            ref = await self._focus(bound, ref)
            count = 0
            with contextlib.suppress(Exception):
                count = int(bus.get(ref.bus, ref.path, TEXT, "CharacterCount"))
            selected = False
            if count and attempt == 0 and "Text" in interfaces:
                with contextlib.suppress(Exception):
                    if int(bus.call(ref.bus, ref.path, TEXT, "GetNSelections")[0]):
                        selected = bool(
                            bus.call(
                                ref.bus,
                                ref.path,
                                TEXT,
                                "SetSelection",
                                (0, 0, count),
                                "(iii)",
                            )[0]
                        )
                    else:
                        selected = bool(
                            bus.call(
                                ref.bus,
                                ref.path,
                                TEXT,
                                "AddSelection",
                                (0, count),
                                "(ii)",
                            )[0]
                        )
                    await asyncio.sleep(0.03)
                    start, end = bus.call(
                        ref.bus, ref.path, TEXT, "GetSelection", (0,), "(i)"
                    )
                    selected = selected and start == 0 and end >= count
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
            f"The field contains {_short(actual, 200)!r} instead of the requested value",
        )

    async def _set_date_parts(
        self, bound: BoundWindow, ref: Ref, text: str
    ) -> dict[str, Any] | None:
        """Fill date/time editors segment by segment (any locale order)."""
        bus = self.atspi
        assert bus is not None
        date = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{1,2}):(\d{2}))?", text)
        clock = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
        if not date and not clock:
            return None
        wanted: dict[str, int] = {}
        if date:
            wanted.update(year=int(date[1]), month=int(date[2]), day=int(date[3]))
            if date[4]:
                wanted.update(hour=int(date[4]), minute=int(date[5]))
        else:
            wanted.update(hour=int(clock[1]), minute=int(clock[2]))
        words = {
            "year": ("year", "jahr", "année", "año", "anno", "jaar"),
            "month": ("month", "monat", "mois", "mes", "mese", "maand"),
            "day": ("day", "tag", "jour", "día", "giorno", "dag"),
            "hour": ("hour", "stunde", "heure", "hora", "ora", "uur"),
            "minute": ("minute", "minuten", "minuto", "minuut"),
            "ampm": ("am/pm", "vormittag", "a.m.", "meridiem"),
        }
        nodes, _ = self._walk(ref.bus, ref.path, 200)
        segments = {}
        for node in nodes:
            if node["role"] not in {"spin button", "spin box"}:
                continue
            label = node["name"].casefold()
            for key, names in words.items():
                if any(label.startswith(name) or f" {name}" in label for name in names):
                    segments.setdefault(key, node)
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
        for key, number in wanted.items():
            current = bus.get(ref.bus, segments[key]["path"], VALUE, "CurrentValue")
            if int(round(float(current))) != number:
                raise DriverError(
                    "ACTION_FAILED",
                    f"The {key} field shows {_number(current)} instead of {number}",
                )
        return {"value": text}

    async def _select_option(
        self, bound: BoundWindow, ref: Ref, text: str, info: dict[str, Any]
    ) -> dict[str, Any]:
        """Choose an option of a combo box or list by its visible text."""
        bus = self.atspi
        assert bus is not None
        wanted = text.casefold().strip()

        def candidates(showing_only: bool = False) -> list[dict[str, Any]]:
            nodes, _ = self._walk(ref.bus, ref.path, 3000)
            options = [
                n for n in nodes[1:] if n["role"] in OPTION_ROLES and n["name"]
                and (not showing_only or _has(n["states"], "showing"))
            ]  # fmt: skip
            for root in self._popup_roots(bound, ref.bus):
                more, _ = self._walk(ref.bus, root, 3000)
                options += [
                    n
                    for n in more
                    if n["role"] in OPTION_ROLES
                    and n["name"]
                    and _has(n["states"], "showing")
                ]
            return options

        def choose(options: list[dict[str, Any]]) -> dict[str, Any] | None:
            for test in (
                lambda n: n["name"].casefold() == wanted,
                lambda n: n["name"].casefold().startswith(wanted),
                lambda n: wanted in n["name"].casefold(),
            ):
                matches = [n for n in options if test(n)]
                if len({m["name"] for m in matches}) == 1:
                    return matches[0]
                if len(matches) > 1:
                    raise DriverError(
                        "AMBIGUOUS",
                        "Several options match: "
                        + ", ".join(sorted({m["name"] for m in matches})[:10]),
                    )
            return None

        def state() -> tuple[str, bool]:
            nodes, _ = self._walk(ref.bus, ref.path, 3000)
            if not nodes:
                raise DriverError("STALE_ELEMENT", "The list disappeared")
            names = {
                n["name"].casefold() for n in nodes[1:] if n["role"] in OPTION_ROLES
            }
            # GTK/Qt combo names show the current choice; web combo names are labels.
            return nodes[0]["name"], nodes[0]["name"].casefold() in names

        async def activate(option: dict[str, Any], pointer: bool = False) -> None:
            target = Ref(ref.bus, option["path"], option["role"], option["name"])
            lowered = [a.lower() for a in self._info(target)["actions"]]
            if pointer and _has(option["states"], "showing"):
                x, y = self._center(target, bound)
                await self._click(bound, x, y, 1)
                self._mark()
                await self._settle(bound)
                return
            for name in ("select", "click", "press", "activate"):
                if name in lowered:
                    bus.call(
                        target.bus,
                        target.path,
                        ACTION,
                        "DoAction",
                        (lowered.index(name),),
                        "(i)",
                    )
                    break
            else:
                return  # no semantic choice: use the popup below
            self._mark()
            await self._settle(bound)

        async def expand() -> None:
            lowered = [a.lower() for a in info["actions"]]
            for name in ("open", "expand", "showmenu", "press", "click"):
                if name in lowered:
                    bus.call(
                        ref.bus,
                        ref.path,
                        ACTION,
                        "DoAction",
                        (lowered.index(name),),
                        "(i)",
                    )
                    break
            else:
                x, y = await self._visible_center(bound, ref)
                await self._click(bound, x, y, 1)
            self._mark()
            await self._settle(bound)

        async def confirmed(option: dict[str, Any], reflects: bool) -> bool:
            deadline = time.monotonic() + 1.2
            while True:
                nodes, _ = self._walk(ref.bus, ref.path, 3000)
                if nodes:
                    top = nodes[0]
                    if reflects:
                        if top["name"].casefold() == option["name"].casefold():
                            return True
                    else:
                        own = " ".join(
                            filter(
                                None,
                                [
                                    top["name"],
                                    top["value"],
                                    self._selected_option(nodes, top),
                                ],
                            )
                        )
                        if option["name"].casefold() in own.casefold() or any(
                            n["name"] == option["name"]
                            and _has(n["states"], "selected")
                            for n in nodes[1:]
                        ):
                            return True
                if time.monotonic() >= deadline:
                    return False
                await asyncio.sleep(0.1)

        before, reflects = state()
        if reflects and before.casefold() == wanted:
            return {"value": before}
        option = choose(candidates())
        if option is not None:
            await activate(option)
            if await confirmed(option, reflects):
                return {"value": option["name"]}
        # Toolkits such as Qt only commit choices made in the open popup.
        await expand()
        options = candidates(showing_only=True) or candidates()
        option = choose(options)
        if option is None:
            names = sorted({n["name"] for n in options})
            with contextlib.suppress(Exception):
                await self._press(bound, "Escape")
            raise DriverError(
                "NOT_FOUND",
                f"No option named {text!r}. Options: {', '.join(names[:20]) or 'none found'}",
            )
        await activate(option, pointer=True)
        if await confirmed(option, reflects):
            return {"value": option["name"]}
        raise DriverError(
            "ACTION_FAILED", f"Selecting {option['name']!r} could not be confirmed"
        )

    async def _select_text(
        self, bound: BoundWindow, ref: Ref, args: dict[str, Any]
    ) -> None:
        bus = self.atspi
        assert bus is not None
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
            if int(bus.call(ref.bus, ref.path, TEXT, "GetNSelections")[0]):
                ok = bus.call(
                    ref.bus, ref.path, TEXT, "SetSelection", (0, start, end), "(iii)"
                )[0]
            else:
                ok = bus.call(
                    ref.bus, ref.path, TEXT, "AddSelection", (start, end), "(ii)"
                )[0]
        elif kind in {"cursor_before", "cursor_after"}:
            ok = bus.call(
                ref.bus,
                ref.path,
                TEXT,
                "SetCaretOffset",
                (start if kind == "cursor_before" else end,),
                "(i)",
            )[0]
        else:
            raise DriverError(
                "INVALID_ARGUMENT",
                "selectionType must be text, cursor_before or cursor_after",
            )
        if not ok:
            raise DriverError(
                "ACTION_FAILED", "The application rejected the text selection"
            )

    def _insert(self, ref: Ref, text: str) -> None:
        """Insert at the caret through EditableText, replacing a selection."""
        bus = self.atspi
        assert bus is not None
        position = max(0, int(bus.get(ref.bus, ref.path, TEXT, "CaretOffset")))
        for index in reversed(
            range(int(bus.call(ref.bus, ref.path, TEXT, "GetNSelections")[0]))
        ):
            start, end = bus.call(
                ref.bus, ref.path, TEXT, "GetSelection", (index,), "(i)"
            )
            if end > start:
                position = start
                if not bus.call(
                    ref.bus, ref.path, EDITABLE, "DeleteText", (start, end), "(ii)"
                )[0]:
                    raise DriverError(
                        "ACTION_FAILED", "Selected text could not be replaced"
                    )
        insertion_length, offset_length = self._text_lengths(ref, text)
        if not bus.call(
            ref.bus,
            ref.path,
            EDITABLE,
            "InsertText",
            (position, text, insertion_length),
            "(isi)",
        )[0]:
            raise DriverError("ACTION_FAILED", "Text insertion was rejected")
        with contextlib.suppress(Exception):
            bus.call(
                ref.bus,
                ref.path,
                TEXT,
                "SetCaretOffset",
                (position + offset_length,),
                "(i)",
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
