"""The agent-visible element list of a window or subtree."""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from typing import Any

from common import (
    ACC,
    CELL_ROLES,
    CONTAINERS,
    DEFAULT_MAX_NODES,
    DEFAULT_VERBS,
    FOLDING_ROLES,
    HARD_MAX_NODES,
    IGNORED_ACTIONS,
    INLINE_ROLES,
    MIRROR_MAX_AGE,
    OPTION_ROLES,
    STATE_NAMES,
    TEXT_ROLES,
    BoundWindow,
    DriverError,
    Ref,
    _has,
    _short,
)


class PresentationMixin:
    """Compact the mirrored tree into the element list shown to the agent."""

    @staticmethod
    def _flags(node: dict[str, Any]) -> tuple[list[str], list[str]]:
        """Displayed flags and the full state vocabulary for queries."""
        states = node["states"]
        role = node["role"]
        shown = [
            flag
            for flag in ("focused", "selected", "expanded", "indeterminate")
            if _has(states, flag)
        ]
        if _has(states, "expandable") and not _has(states, "expanded"):
            shown.append("collapsed")
        # Toggle buttons are on when "pressed" (Chromium) or "checked" (ATK):
        # one vocabulary for queries and output.
        toggle = role in {"toggle button", "switch"}
        if _has(states, "checked") or (toggle and _has(states, "pressed")):
            shown.append("checked")
        elif (
            _has(states, "checkable")
            or toggle
            or role
            in {"check box", "radio button", "check menu item", "radio menu item"}
        ) and not _has(states, "indeterminate"):
            shown.append("unchecked")
        if _has(states, "pressed") and not toggle:
            shown.append("pressed")
        if _has(states, "editable"):
            shown.append("settable")
            if _has(states, "read_only"):
                shown.append("read-only")
        for flag, label in (
            ("required", "required"),
            ("invalid", "invalid"),
            ("modal", "modal"),
            ("is_default", "default"),
            ("busy", "busy"),
        ):
            if _has(states, flag):
                shown.append(label)
        if not (
            _has(states, "enabled") or _has(states, "sensitive")
        ) and role not in CONTAINERS | TEXT_ROLES | {
            "paragraph",
            "heading",
        }:
            shown.append("disabled")
        every = set(shown)
        every.update(name for name, bit in STATE_NAMES if states >> bit & 1)
        if "settable" in every:
            every.add("editable")
        if "enabled" not in every and "sensitive" not in every:
            every.add("disabled")  # GTK 4 reports only "sensitive"
        return shown, sorted(every)

    def _present(
        self, bound: BoundWindow, bus_name: str, nodes: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Compact the raw tree into the agent-visible element list."""
        if not nodes:
            return []
        self._contexts(bus_name, nodes)
        for node in nodes:
            if node["role"] == "combo box" and not node["value"]:
                node["value"] = self._selected_option(nodes, node)

        # Hidden widgets (closed popovers, unmapped buttons) are not operable.
        # Toolkits that never report visibility keep everything.
        hide = _has(nodes[0]["states"], "visible")

        def compact(index: int, top: bool, inside_choice: bool = False) -> list[int]:
            node = nodes[index]
            parent = node["parent"]
            if (
                parent >= 0
                and nodes[parent].get("managed")
                and node["role"] in CELL_ROLES
                and not node["value"]
                and not any(_has(node["states"], s) for s in ("focused", "selected"))
            ):
                return []  # empty cells of a spreadsheet's visible area
            choice = inside_choice or node["role"] in {"combo box", "list box"}
            kids: list[int] = []
            for child in node["children"]:
                kids.extend(compact(child, False, choice))
            if (
                hide
                and not top
                and not inside_choice
                and not _has(node["states"], "visible")
            ):
                # A hidden container can still hold named controls that report
                # themselves visible and accept actions (hidden toolbar items);
                # unnamed buttons and fields of closed popovers are noise.
                return [
                    kid
                    for kid in kids
                    if nodes[kid]["name"] and not _has(nodes[kid]["states"], "editable")
                ]
            if len(kids) == 1 and node["name"]:
                # A link's own text or same-named image adds nothing: "[8]" › "8".
                only = nodes[kids[0]]
                if (
                    not only["out"]
                    and not self._interactive(only)
                    and only["name"]
                    and (
                        only["name"] == node["name"]
                        if only["role"] in {"image", "icon"}
                        else only["role"] in TEXT_ROLES and only["name"] in node["name"]
                    )
                ):
                    kids = []
            node["out"] = kids
            named = bool(
                node.get("managed")
                or node["name"]
                or node["value"]
                or node["description"]
                or node["role"] in {"image", "icon"}
            )
            active = self._interactive(node)
            if top:
                return [index]
            if not (named or kids or active):
                return []
            if (
                node["role"] in TEXT_ROLES
                and not kids
                and not active
                and len(node["name"]) == 1
                and not node["name"].isalnum()
            ):
                return []  # list bullets and separators
            if (
                not active
                and not named
                and node["role"]
                in CONTAINERS | TEXT_ROLES | INLINE_ROLES | {"paragraph"}
            ):
                return kids
            if (
                not named
                and not kids
                and not node["context"]
                and (
                    not (
                        _has(node["states"], "enabled")
                        or _has(node["states"], "sensitive")
                    )
                    or node["role"] in CELL_ROLES
                )
            ):
                return []  # disabled placeholders and empty renderer cells
            if len(kids) > 1:
                seen: set[tuple[str, str]] = set()
                unique = []
                for kid in kids:
                    item = nodes[kid]
                    signature = (item["role"], item["name"])
                    if not item["out"] and item["name"] and signature in seen:
                        continue
                    seen.add(signature)
                    unique.append(kid)
                node["out"] = kids = unique
            if node["role"] in CELL_ROLES and not named and len(kids) == 1:
                return kids
            if not node["name"] and len(kids) == 1:
                # "list item" + "text Alpha" reads (and is queried) as
                # "list item Alpha", like buttons whose name is their text.
                child = nodes[kids[0]]
                if (
                    child["role"] in TEXT_ROLES
                    and not child["out"]
                    and child["name"]
                    and not self._interactive(child)
                ):
                    node["name"] = child["name"]
                    node["out"] = kids = []
            return [index]

        for node in nodes:
            node["out"] = []
        ordered: list[dict[str, Any]] = []

        def emit(
            index: int, depth: int, parent_id: int | None, folded: bool = False
        ) -> None:
            node = nodes[index]
            key = (bus_name, node["path"])
            identifier = bound.ids.get(key)
            if identifier is None:
                identifier = self.next_element
                self.next_element += 1
                bound.ids[key] = identifier
            bound.refs[identifier] = Ref(
                bus_name, node["path"], node["role"], node["name"]
            )
            shown, every = self._flags(node)
            role = node["role"]
            secondary = [
                action
                for position, action in enumerate(node["actions"])
                if action.lower() not in IGNORED_ACTIONS | {"setfocus"}
                and not action.lower().startswith("scroll")
                and not (position == 0 and action.lower() in DEFAULT_VERBS)
                and not (
                    role in CELL_ROLES | {"tree item", "list item"}
                    and action.lower() in {"edit", "activate", "expand or contract"}
                )
            ]
            role = node["role"]
            display_role = (
                "container"
                if role in CONTAINERS
                else "text"
                if role in TEXT_ROLES and not _has(node["states"], "editable")
                else role
            )
            info: list[str] = []
            if node["name"]:
                info.append(_short(node["name"]))  # full text stays in "name"
            if node["value"] and node["value"] != node["name"]:
                info.append(f"Value: {_short(node['value'])}")
            if (
                node["description"]
                and not self._echoes(node["name"], node["description"])
                and node["description"] != node["value"]
            ):
                info.append(f"Description: {_short(node['description'], 200)}")
            if node["context"]:
                info.append(f"Context: {node['context']}")
            if secondary:
                # GTK 4 lists every action of a widget's groups: show a few.
                more = f", +{len(secondary) - 4} more" if len(secondary) > 5 else ""
                listed = secondary[:4] if more else secondary
                info.append(f"Secondary Actions: {', '.join(listed)}{more}")
            line = " ".join(
                part
                for part in (
                    display_role,
                    f"({', '.join(shown)})" if shown else "",
                    ", ".join(info),
                )
                if part
            )
            # Closed menus and drop-down lists fold their items: queries still
            # find them, but the printed tree shows only how many there are.
            # So do the pages of tabs that are not selected (GTK notebooks).
            page = role == "page tab" and not _has(node["states"], "selected")
            folding = role in FOLDING_ROLES or page
            closed = {
                child for child in node["out"]
                if folding and not _has(nodes[child]["states"], "showing")
            }  # fmt: skip
            hidden, pending = 0, list(closed)
            while pending:
                current = pending.pop()
                hidden += (
                    self._interactive(nodes[current])
                    if page
                    else nodes[current]["role"] in OPTION_ROLES
                )
                pending.extend(nodes[current]["out"])
            if hidden:
                line += f" [{hidden} controls]" if page else f" [{hidden} items]"
            if node.get("managed", 0) > len(node["out"]):
                line += (
                    f" [visible part: {len(node['out'])} of {node['managed']} children]"
                )
            line = line.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
            entry = {"popup": True} if node.get("overlay") else {}
            ordered.append(
                {
                    **entry,
                    "folded": folded,
                    "id": identifier,
                    "parent": parent_id,
                    "depth": depth,
                    "role": role,
                    "name": node["name"],
                    "value": node["value"],
                    "description": node["description"],
                    "context": node["context"],
                    "states": every,
                    "actions": node["actions"],
                    "line": line,
                }
            )
            for child in node["out"]:
                emit(child, depth + 1, identifier, folded or child in closed)

        for index in compact(0, True):
            emit(index, 0, None)
        return ordered

    @staticmethod
    def _echoes(name: str, description: str) -> bool:
        """A tooltip that only restates the name ("Save" / "Save the document")."""
        word = re.sub(r"[\W_]+", " ", name).strip().casefold()
        return bool(word) and (
            word == description.casefold()
            or re.search(
                rf"\b{re.escape(word)}\b",
                re.sub(r"[\W_]+", " ", description).casefold(),
            )
            is not None
        )

    @staticmethod
    def _selected_option(nodes: list[dict[str, Any]], combo: dict[str, Any]) -> str:
        pending = list(combo["children"])
        visited = 0
        while pending and visited < 400:
            visited += 1
            node = nodes[pending.pop(0)]
            if (
                node["role"] in OPTION_ROLES
                and _has(node["states"], "selected")
                and node["name"]
            ):
                return node["name"]
            pending.extend(node["children"])
        return ""

    def _fallback(self, bound: BoundWindow, metadata: dict[str, Any]) -> dict[str, Any]:
        key = ("x11", str(bound.window.id))
        identifier = bound.ids.setdefault(key, self.next_element)
        if identifier == self.next_element:
            self.next_element += 1
        return {
            "source": "x11",
            "nodes": [
                {
                    "id": identifier, "parent": None, "depth": 0, "role": "window",
                    "name": metadata.get("title", ""), "value": "", "description": "",
                    "context": "", "states": [], "actions": [],
                    "line": f"window {metadata.get('title', '')}".strip(),
                }
            ],
            "truncated": False,
            "notice": (
                "This window has not exposed an AT-SPI accessibility tree. Use a "
                "screenshot and coordinates. Apps started with accessibility disabled "
                "may need reopening; Chromium/Electron may need "
                "--force-renderer-accessibility."
            ),
        }  # fmt: skip

    async def _tree(self, bound: BoundWindow, args: dict[str, Any]) -> dict[str, Any]:
        """Present the window (or a subtree) from an event-maintained mirror."""
        metadata = self._metadata(bound.window)
        if self.atspi is None:
            return self._fallback(bound, metadata)
        limit = min(
            HARD_MAX_NODES, max(10, int(args.get("maxNodes") or DEFAULT_MAX_NODES))
        )
        root = self._root_for(bound)
        if root is None:
            return self._fallback(bound, metadata)
        bus_name, root_path = root
        self.viewport = self._geometry(bound.window)
        self.extent_bound = bound
        self.atspi.pump()
        started = time.monotonic()
        mirror = bound.mirror
        changes = self.atspi.take(bus_name)
        # Elements this driver acted on are re-read even if the toolkit sent
        # no change event (Qt combo boxes, for example).
        touched = {path for bus, path in self.touched if bus == bus_name}
        if self.touch_focus and self.atspi.focused.get(bus_name):
            touched.add(self.atspi.focused[bus_name])
        self.touched = {item for item in self.touched if item[0] != bus_name}
        self.touch_focus = False
        if mirror is not None:
            # Toolkits do not report every consequence of input (Chromium
            # sends nothing when a table re-sorts its rows): re-read the
            # region around what was acted on, not just the element.
            changes["regions"] = {
                self._region(mirror["nodes"], path)
                for path in touched
                if path in mirror["nodes"]
            }
        changes["structure"] |= touched
        reusable = (
            mirror is not None
            and mirror["root"] == root
            and mirror["limit"] == limit
            and self.atspi.listening
            and self._incremental(bus_name)
            and not args.get("fresh")
            and not changes["overflow"]
            and time.monotonic() - mirror["time"] < MIRROR_MAX_AGE
        )
        if not reusable or not self._update(mirror, changes, limit):
            nodes: dict[str, dict[str, Any]] = {}
            with contextlib.suppress(Exception):
                # Chromium/Electron enable their full tree for assistive
                # clients that read extended properties, as Orca does.
                self.atspi.call(bus_name, root_path, ACC, "GetAttributes", timeout=1000)
            truncated = self._fetch(bus_name, [(root_path, None, 0)], limit, nodes)
            if not bound.ax_observed:
                for _ in range(5):
                    if len(nodes) > 1:
                        break
                    await asyncio.sleep(0.1)
                    nodes = {}
                    truncated = self._fetch(
                        bus_name, [(root_path, None, 0)], limit, nodes
                    )
                bound.ax_observed = True
            if root_path not in nodes:
                return self._fallback(bound, metadata)
            version = (mirror or {}).get("version", 0) + 1
            mirror = bound.mirror = {
                "root": root, "limit": limit, "nodes": nodes, "truncated": truncated,
                "version": version, "time": time.monotonic(),
            }  # fmt: skip
        start = root_path
        root_id = args.get("root")
        if root_id is not None:
            ref = self._lookup(bound, root_id)
            start = ref.path
            if start not in mirror["nodes"]:
                flat, truncated = self._walk(ref.bus, ref.path, limit)
                if not flat:
                    raise DriverError(
                        "STALE_ELEMENT", f"Element {root_id} no longer exists"
                    )
                return self._result(bound, ref.bus, flat, truncated, started)
        # Context menus, tooltips and bubbles are separate accessibles of the
        # app; show the open ones over this window with it.
        overlays = self._overlays(bound, bus_name) if start == root_path else []
        key = (start, mirror["version"])
        if not overlays and bound.cache and bound.cache["key"] == key:
            return bound.cache["result"]
        flat = self._flatten(mirror["nodes"], start)
        for path in overlays:
            extra, _ = self._walk(bus_name, path, 600)
            offset = len(flat)
            for node in extra:
                node["parent"] = 0 if node["parent"] < 0 else node["parent"] + offset
                node["children"] = [child + offset for child in node["children"]]
                node["overlay"] = True
            flat[0]["children"] = [*flat[0]["children"], offset]
            flat.extend(extra)
        result = self._result(bound, bus_name, flat, mirror["truncated"], started)
        result["scanned"] = len(mirror["nodes"])
        # Popups are read fresh each time; their trees are not mirrored.
        bound.cache = None if overlays else {"key": key, "result": result}
        return result

    def _result(
        self,
        bound: BoundWindow,
        bus_name: str,
        flat: list[dict[str, Any]],
        truncated: bool,
        started: float,
    ) -> dict[str, Any]:
        result = {
            "source": "at_spi",
            "nodes": self._present(bound, bus_name, flat),
            "truncated": truncated,
            "scanned": len(flat),
            "elapsedMs": round((time.monotonic() - started) * 1000),
        }
        if truncated:
            result["notice"] = (
                f"Partial tree: stopped after {len(flat)} elements. Use find(), "
                "getAXState({ root }) or a larger maxNodes for the rest."
            )
        return result

    def _incremental(self, bus_name: str) -> bool:
        """Only toolkits with complete change events may be read incrementally."""
        toolkit = self._toolkit(bus_name)
        return any(
            name in toolkit for name in ("chrom", "gtk", "gail", "gecko", "electron")
        )
