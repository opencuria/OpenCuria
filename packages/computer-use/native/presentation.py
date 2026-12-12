"""The agent-visible element list of a window or subtree."""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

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
    Request,
    has_state,
    shorten,
)
from desktop import Desktop

#: Flags shown as they are, with their label.
PLAIN_FLAGS = (
    ("required", "required"),
    ("invalid", "invalid"),
    ("modal", "modal"),
    ("is_default", "default"),
    ("busy", "busy"),
)
CHECK_ROLES = {"check box", "radio button", "check menu item", "radio menu item"}
#: Roles that never look disabled (they take no input anyway).
PASSIVE_ROLES = CONTAINERS | TEXT_ROLES | {"paragraph", "heading"}
#: Unnamed nodes of these roles pass their children up.
TRANSPARENT_ROLES = CONTAINERS | TEXT_ROLES | INLINE_ROLES | {"paragraph"}
#: Actions of rows and cells that a click already does.
ITEM_ACTIONS = {"edit", "activate", "expand or contract"}


def _enabled(states: int) -> bool:
    return has_state(states, "enabled") or has_state(states, "sensitive")


def _check_flags(states: int, role: str) -> list[str]:
    """Return the checked, unchecked and pressed flags of a node.

    Toggle buttons are on when "pressed" (Chromium) or "checked" (ATK): one
    vocabulary for queries and output.
    """
    toggle = role in {"toggle button", "switch"}
    flags: list[str] = []
    if has_state(states, "checked") or (toggle and has_state(states, "pressed")):
        flags.append("checked")
    elif (
        has_state(states, "checkable") or toggle or role in CHECK_ROLES
    ) and not has_state(states, "indeterminate"):
        flags.append("unchecked")
    if has_state(states, "pressed") and not toggle:
        flags.append("pressed")
    return flags


def _secondary_actions(node: dict[str, Any]) -> list[str]:
    """Actions besides the default one that the agent may want to name."""
    role = node["role"]
    return [
        action
        for position, action in enumerate(node["actions"])
        if action.lower() not in IGNORED_ACTIONS | {"setfocus"}
        and not action.lower().startswith("scroll")
        and not (position == 0 and action.lower() in DEFAULT_VERBS)
        and not (
            role in CELL_ROLES | {"tree item", "list item"}
            and action.lower() in ITEM_ACTIONS
        )
    ]


@dataclass
class _Compactor:
    """Drop what adds nothing to the agent's view of a tree.

    *hide* drops hidden widgets (closed popovers, unmapped buttons), which are
    not operable; toolkits that never report visibility keep everything.
    """

    nodes: list[dict[str, Any]]
    hide: bool
    interactive: Callable[[dict[str, Any]], bool]

    def compact(
        self, index: int, *, top: bool, inside_choice: bool = False
    ) -> list[int]:
        """Return the indexes that stand for a node in the output (itself, its kids or none)."""
        node: dict[str, Any] = self.nodes[index]
        if self._empty_managed_cell(node):
            return []  # empty cells of a spreadsheet's visible area
        choice = inside_choice or node["role"] in {"combo box", "list box"}
        kids: list[int] = []
        for child in node["children"]:
            kids.extend(self.compact(child, top=False, inside_choice=choice))
        if (
            self.hide
            and not top
            and not inside_choice
            and not has_state(node["states"], "visible")
        ):
            # A hidden container can still hold named controls that report
            # themselves visible and accept actions (hidden toolbar items);
            # unnamed buttons and fields of closed popovers are noise.
            return [
                kid
                for kid in kids
                if self.nodes[kid]["name"]
                and not has_state(self.nodes[kid]["states"], "editable")
            ]
        kids = self._without_echo(node, kids)
        node["out"] = kids
        named = bool(
            node.get("managed")
            or node["name"]
            or node["value"]
            or node["description"]
            or node["role"] in {"image", "icon"}
        )
        active = self.interactive(node)
        if top:
            return [index]
        return self._kept(index, kids, named=named, active=active)

    def _empty_managed_cell(self, node: dict[str, Any]) -> bool:
        parent: int = node["parent"]
        return (
            parent >= 0
            and bool(self.nodes[parent].get("managed"))
            and node["role"] in CELL_ROLES
            and not node["value"]
            and not any(has_state(node["states"], s) for s in ("focused", "selected"))
        )

    def _without_echo(self, node: dict[str, Any], kids: list[int]) -> list[int]:
        """Drop a link's own text or same-named image, which adds nothing ("[8]" > "8")."""
        if len(kids) != 1 or not node["name"]:
            return kids
        only = self.nodes[kids[0]]
        echoes = (
            only["name"] == node["name"]
            if only["role"] in {"image", "icon"}
            else only["role"] in TEXT_ROLES and only["name"] in node["name"]
        )
        if not only["out"] and not self.interactive(only) and only["name"] and echoes:
            return []
        return kids

    def _kept(
        self, index: int, kids: list[int], *, named: bool, active: bool
    ) -> list[int]:
        node: dict[str, Any] = self.nodes[index]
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
        if not active and not named and node["role"] in TRANSPARENT_ROLES:
            return kids
        if (
            not named
            and not kids
            and not node["context"]
            and (not _enabled(node["states"]) or node["role"] in CELL_ROLES)
        ):
            return []  # disabled placeholders and empty renderer cells
        if len(kids) > 1:
            node["out"] = kids = self._unique(kids)
        if node["role"] in CELL_ROLES and not named and len(kids) == 1:
            return kids
        self._absorb_text(node, kids)
        return [index]

    def _unique(self, kids: list[int]) -> list[int]:
        """Drop repeated leaves (same role and name) among siblings."""
        seen: set[tuple[str, str]] = set()
        unique: list[int] = []
        for kid in kids:
            item = self.nodes[kid]
            signature = (item["role"], item["name"])
            if not item["out"] and item["name"] and signature in seen:
                continue
            seen.add(signature)
            unique.append(kid)
        return unique

    def _absorb_text(self, node: dict[str, Any], kids: list[int]) -> None:
        """Name a node after its only text child.

        "list item" + "text Alpha" reads (and is queried) as "list item Alpha",
        like buttons whose name is their text.
        """
        if node["name"] or len(kids) != 1:
            return
        child = self.nodes[kids[0]]
        if (
            child["role"] in TEXT_ROLES
            and not child["out"]
            and child["name"]
            and not self.interactive(child)
        ):
            node["name"] = child["name"]
            node["out"] = []


@dataclass
class _View:
    """The element list being built for one window and application."""

    bound: BoundWindow
    bus_name: str
    nodes: list[dict[str, Any]]
    ordered: list[dict[str, Any]]


class PresentationMixin(Desktop):
    """Compact the mirrored tree into the element list shown to the agent."""

    @staticmethod
    def _flags(node: dict[str, Any]) -> tuple[list[str], list[str]]:
        """Return the displayed flags and the full state vocabulary for queries."""
        states = node["states"]
        role = node["role"]
        shown = [
            flag
            for flag in ("focused", "selected", "expanded", "indeterminate")
            if has_state(states, flag)
        ]
        if has_state(states, "expandable") and not has_state(states, "expanded"):
            shown.append("collapsed")
        shown += _check_flags(states, role)
        if has_state(states, "editable"):
            shown.append("settable")
            if has_state(states, "read_only"):
                shown.append("read-only")
        shown += [label for flag, label in PLAIN_FLAGS if has_state(states, flag)]
        if not _enabled(states) and role not in PASSIVE_ROLES:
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
        compactor = _Compactor(
            nodes, has_state(nodes[0]["states"], "visible"), self._interactive
        )
        for node in nodes:
            node["out"] = []
        view = _View(bound, bus_name, nodes, [])
        for index in compactor.compact(0, top=True):
            self._emit(view, index, 0, None)
        return view.ordered

    def _element_id(self, view: _View, node: dict[str, Any]) -> int:
        """Return the element's ID for this window (stable across reads)."""
        key = (view.bus_name, node["path"])
        identifier = view.bound.ids.get(key)
        if identifier is None:
            identifier = self.next_element
            self.next_element += 1
            view.bound.ids[key] = identifier
        view.bound.refs[identifier] = Ref(
            view.bus_name, node["path"], node["role"], node["name"]
        )
        return identifier

    def _describe(self, node: dict[str, Any], shown: list[str]) -> str:
        """Return the element's line: role, flags, name, value, description, context."""
        role = node["role"]
        display_role = (
            "container"
            if role in CONTAINERS
            else "text"
            if role in TEXT_ROLES and not has_state(node["states"], "editable")
            else role
        )
        info: list[str] = []
        if node["name"]:
            info.append(shorten(node["name"]))  # full text stays in "name"
        if node["value"] and node["value"] != node["name"]:
            info.append(f"Value: {shorten(node['value'])}")
        if (
            node["description"]
            and not self._echoes(node["name"], node["description"])
            and node["description"] != node["value"]
        ):
            info.append(f"Description: {shorten(node['description'], 200)}")
        if node["context"]:
            info.append(f"Context: {node['context']}")
        secondary = _secondary_actions(node)
        if secondary:
            # GTK 4 lists every action of a widget's groups: show a few.
            more = f", +{len(secondary) - 4} more" if len(secondary) > 5 else ""
            listed = secondary[:4] if more else secondary
            info.append(f"Secondary Actions: {', '.join(listed)}{more}")
        return " ".join(
            part
            for part in (
                display_role,
                f"({', '.join(shown)})" if shown else "",
                ", ".join(info),
            )
            if part
        )

    def _folding(
        self, nodes: list[dict[str, Any]], node: dict[str, Any]
    ) -> tuple[set[int], str]:
        """Return the children a node folds and how the line counts them.

        Closed menus and drop-down lists fold their items: queries still find
        them, but the printed tree shows only how many there are. So do the
        pages of tabs that are not selected (GTK notebooks).
        """
        page = node["role"] == "page tab" and not has_state(node["states"], "selected")
        if node["role"] not in FOLDING_ROLES and not page:
            return set(), ""
        out: list[int] = node["out"]
        closed = {
            child for child in out if not has_state(nodes[child]["states"], "showing")
        }
        hidden = 0
        pending: list[int] = list(closed)
        while pending:
            current = pending.pop()
            hidden += (
                self._interactive(nodes[current])
                if page
                else nodes[current]["role"] in OPTION_ROLES
            )
            pending.extend(nodes[current]["out"])
        if not hidden:
            return closed, ""
        return closed, f" [{hidden} controls]" if page else f" [{hidden} items]"

    def _emit(
        self,
        view: _View,
        index: int,
        depth: int,
        parent_id: int | None,
        *,
        folded: bool = False,
    ) -> None:
        node = view.nodes[index]
        identifier = self._element_id(view, node)
        shown, every = self._flags(node)
        closed, counted = self._folding(view.nodes, node)
        line = self._describe(node, shown) + counted
        if node.get("managed", 0) > len(node["out"]):
            line += f" [visible part: {len(node['out'])} of {node['managed']} children]"
        line = line.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
        entry = {"popup": True} if node.get("overlay") else {}
        view.ordered.append(
            {
                **entry,
                "folded": folded,
                "id": identifier,
                "parent": parent_id,
                "depth": depth,
                "role": node["role"],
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
            self._emit(
                view, child, depth + 1, identifier, folded=folded or child in closed
            )

    @staticmethod
    def _echoes(name: str, description: str) -> bool:
        """Tell whether a tooltip only restates the name ("Save" / "Save the document")."""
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
        pending: list[int] = list(combo["children"])
        visited = 0
        while pending and visited < 400:
            visited += 1
            node = nodes[pending.pop(0)]
            if (
                node["role"] in OPTION_ROLES
                and has_state(node["states"], "selected")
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
        root = await self._root_for(bound)
        if root is None:
            return self._fallback(bound, metadata)
        self.viewport = self._geometry(bound.window)
        self.extent_bound = bound
        self.atspi.pump()
        started = time.monotonic()
        mirror = await self._current_mirror(
            bound, root, limit, fresh=bool(args.get("fresh"))
        )
        if mirror is None:
            return self._fallback(bound, metadata)
        start = root[1]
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
                return self._result(bound, ref.bus, flat, started, truncated=truncated)
        return self._mirror_result(bound, mirror, start, started)

    def _pending_changes(
        self, bus_name: str, mirror: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Return the application's change events plus what this driver acted on."""
        bus = self._accessibility()
        changes = bus.take(bus_name)
        # Elements this driver acted on are re-read even if the toolkit sent
        # no change event (Qt combo boxes, for example).
        touched = {path for owner, path in self.touched if owner == bus_name}
        if self.touch_focus and bus.focused.get(bus_name):
            touched.add(bus.focused[bus_name])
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
        return changes

    async def _current_mirror(
        self, bound: BoundWindow, root: tuple[str, str], limit: int, *, fresh: bool
    ) -> dict[str, Any] | None:
        """Return the window's mirror, updated from events or read anew.

        None if the window's tree is unreadable.
        """
        bus = self._accessibility()
        mirror = bound.mirror
        changes = self._pending_changes(root[0], mirror)
        reusable = (
            mirror is not None
            and mirror["root"] == root
            and mirror["limit"] == limit
            and bus.listening
            and self._incremental(root[0])
            and not fresh
            and not changes["overflow"]
            and time.monotonic() - mirror["time"] < MIRROR_MAX_AGE
        )
        if reusable and mirror is not None and self._update(mirror, changes, limit):
            return mirror
        return await self._read_mirror(bound, root, limit)

    async def _read_mirror(
        self, bound: BoundWindow, root: tuple[str, str], limit: int
    ) -> dict[str, Any] | None:
        """Read the whole tree into a new mirror; None if the root is gone."""
        bus_name, root_path = root
        nodes: dict[str, dict[str, Any]] = {}
        with contextlib.suppress(Exception):
            # Chromium/Electron enable their full tree for assistive
            # clients that read extended properties, as Orca does.
            self._accessibility().call(
                Request(bus_name, root_path, ACC, "GetAttributes"), 1000
            )
        truncated = self._fetch(bus_name, [(root_path, None, 0)], limit, nodes)
        if not bound.ax_observed:
            for _ in range(5):
                if len(nodes) > 1:
                    break
                await asyncio.sleep(0.1)
                nodes = {}
                truncated = self._fetch(bus_name, [(root_path, None, 0)], limit, nodes)
            bound.ax_observed = True
        if root_path not in nodes:
            return None
        version = (bound.mirror or {}).get("version", 0) + 1
        bound.mirror = {
            "root": root, "limit": limit, "nodes": nodes, "truncated": truncated,
            "version": version, "time": time.monotonic(),
        }  # fmt: skip
        return bound.mirror

    def _mirror_result(
        self, bound: BoundWindow, mirror: dict[str, Any], start: str, started: float
    ) -> dict[str, Any]:
        """Present the mirror from *start*, with the popups open over the window."""
        bus_name, root_path = mirror["root"]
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
        result = self._result(
            bound, bus_name, flat, started, truncated=mirror["truncated"]
        )
        result["scanned"] = len(mirror["nodes"])
        # Popups are read fresh each time; their trees are not mirrored.
        bound.cache = None if overlays else {"key": key, "result": result}
        return result

    def _result(
        self,
        bound: BoundWindow,
        bus_name: str,
        flat: list[dict[str, Any]],
        started: float,
        *,
        truncated: bool,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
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
