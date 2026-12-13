"""A window's AT-SPI root and the event-maintained mirror of its tree."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any

from common import (
    ACC,
    ACTION,
    CELL_ROLES,
    COMPONENT,
    CONTAINERS,
    INTERACTIVE_ROLES,
    LABELLED_BY,
    MAX_CHILDREN,
    MAX_DEPTH,
    MAX_VALUE,
    PROPERTIES,
    REGION_ROLES,
    REGISTRY,
    ROOT,
    SCREEN,
    STATIC_ROLES,
    TEXT,
    VALUE,
    WINDOW,
    BoundWindow,
    Ref,
    Request,
    answered,
    clean_text,
    format_number,
    has_state,
    role_name,
    state_bits,
)
from desktop import Desktop

if TYPE_CHECKING:
    from typing_extensions import TypeAlias

    from atspi import AtspiBus

    #: A frame (with its score and whether it is active) that matched a window.
    Scored: TypeAlias = "tuple[tuple[str, str], int, bool]"
    #: One object to read: its path, its parent's path and its depth.
    Entry: TypeAlias = "tuple[str, str | None, int]"

#: Roles that get their description read besides controls.
DESCRIBED_ROLES = {
    "image", "icon", "dialog", "alert", "file chooser", "document web",
    "document frame",
}  # fmt: skip
#: Roles with a numeric value (the Value interface); scroll bars are left out.
RANGE_ROLES = {"slider", "spin button", "spin box", "progress bar", "dial", "level bar"}
RANGE_PROPERTIES = ("CurrentValue", "MinimumValue", "MaximumValue")


def _reads_text(node: dict[str, Any]) -> bool:
    """Whether a node's text is its value (fields, cells, terminals, leaves)."""
    role, states = node["role"], node["states"]
    if role == "password text":
        return False
    if has_state(states, "editable") or role in CELL_ROLES:
        return True
    if role in {"terminal", "document text"}:
        return True
    return not node["name"] and not node["child_count"] and role not in CONTAINERS


def _wanted_details(bus_name: str, node: dict[str, Any]) -> list[tuple[str, Request]]:
    """Return the properties worth reading for a node, each with what it fills in."""
    role, states, path = node["role"], node["states"], node["path"]
    control = role in INTERACTIVE_ROLES or any(
        has_state(states, flag) for flag in ("focusable", "editable", "checkable")
    )
    wanted: list[tuple[str, Request]] = []
    if control or role in DESCRIBED_ROLES:
        wanted.append(
            (
                "description",
                Request(
                    bus_name, path, PROPERTIES, "Get", (ACC, "Description"), "(ss)"
                ),
            )
        )
    if role not in STATIC_ROLES:
        wanted.append(
            ("action0", Request(bus_name, path, ACTION, "GetName", (0,), "(i)"))
        )
    if control:
        wanted.append(
            (
                "nactions",
                Request(
                    bus_name, path, PROPERTIES, "Get", (ACTION, "NActions"), "(ss)"
                ),
            )
        )
    if _reads_text(node):
        wanted.append(
            (
                "characters",
                Request(
                    bus_name, path, PROPERTIES, "Get", (TEXT, "CharacterCount"), "(ss)"
                ),
            )
        )
    if role in RANGE_ROLES:
        # Individual properties only: some ATK bridges abort the whole
        # application while serializing Properties.GetAll(Value).
        wanted += [
            (prop, Request(bus_name, path, PROPERTIES, "Get", (VALUE, prop), "(ss)"))
            for prop in RANGE_PROPERTIES
        ]
    if not node["name"] and control:
        wanted.append(("relations", Request(bus_name, path, ACC, "GetRelationSet")))
    return wanted


def _followups(
    bus_name: str, path: str, kind: str, reply: tuple[Any, ...]
) -> list[tuple[Request, str, int | None]]:
    """Return the requests a first answer leads to: more actions, the text, label names."""
    value = reply[0]
    if kind == "nactions":
        return [
            (
                Request(bus_name, path, ACTION, "GetName", (action,), "(i)"),
                "action",
                action,
            )
            for action in range(1, min(int(value), 10))
        ]
    if kind == "characters":
        count = int(value)
        if count <= 0:
            return []
        return [
            (
                Request(
                    bus_name, path, TEXT, "GetText", (0, min(count, MAX_VALUE)), "(ii)"
                ),
                "text",
                count,
            )
        ]
    if kind == "relations":
        return [
            (
                Request(
                    target_bus, target_path, PROPERTIES, "Get", (ACC, "Name"), "(ss)"
                ),
                "label",
                None,
            )
            for relation, related in value
            if relation == LABELLED_BY
            for target_bus, target_path in related[:3]
        ]
    return []


def _range_text(numbers: dict[str, Any]) -> str | None:
    """Return a value with its range ("5 (0-10)"); None without a current value."""
    if "CurrentValue" not in numbers:
        return None
    text = format_number(numbers["CurrentValue"])
    low, high = numbers.get("MinimumValue"), numbers.get("MaximumValue")
    if low is not None and high is not None and high > low:
        text += f" ({format_number(low)}\u2013{format_number(high)})"
    return text


def _apply_answer(node: dict[str, Any], kind: str, reply: tuple[Any, ...]) -> None:
    """Fill in what a first answer says directly."""
    if kind == "description":
        node["description"] = clean_text(reply[0])
    elif kind == "action0":
        node["actions"] = [str(reply[0])]
    elif kind in RANGE_PROPERTIES:
        node.setdefault("range", {})[kind] = reply[0]


def _apply_followup(
    node: dict[str, Any], kind: str, extra: int | None, reply: tuple[Any, ...]
) -> None:
    value = reply[0]
    if kind == "action":
        node["actions"].append(str(value))
    elif kind == "text":
        text = clean_text(value, multiline=True)
        if extra is not None and extra > MAX_VALUE:
            text += f"… ({extra} chars)"
        node["value"] = text
    elif kind == "label" and clean_text(value):
        node["labels"].append(clean_text(value))


class TreeMixin(Desktop):
    """Find a window's accessibility root and keep its tree mirror current."""

    async def _ax_root(self, metadata: dict[str, Any]) -> tuple[str, str] | None:
        """Match an X11 window to its AT-SPI frame by process, title and geometry."""
        bus = self.atspi
        if bus is None:
            return None
        bus.pump()
        try:
            apps = bus.call(Request(REGISTRY, ROOT, ACC, "GetChildren"))[0]
        except Exception:  # noqa: BLE001 -- the registry may be restarting
            return None
        candidates: list[tuple[str, str]] = []
        for app_bus, app_path in apps[:200]:
            pid = bus.pid(app_bus)
            if metadata.get("pid") and pid and pid != metadata["pid"]:
                continue
            candidates.append((app_bus, app_path))
        children = await self._application_children(bus, candidates, metadata)
        frames = [
            (app_bus, path)
            for (app_bus, _), result in zip(candidates, children)
            if answered(result)
            for child_bus, path in result[0][:100]
            if child_bus == app_bus
        ]
        details = bus.many(
            [
                request
                for frame_bus, path in frames
                for request in (
                    Request(frame_bus, path, PROPERTIES, "Get", (ACC, "Name"), "(ss)"),
                    Request(frame_bus, path, COMPONENT, "GetExtents", (SCREEN,), "(u)"),
                    Request(frame_bus, path, ACC, "GetState"),
                )
            ]
        )
        return self._best_frame(metadata, frames, details)

    @staticmethod
    async def _application_children(
        bus: AtspiBus, candidates: list[tuple[str, str]], metadata: dict[str, Any]
    ) -> list[Any]:
        """Return the top-level children of each application, woken where dormant."""
        children = bus.many(
            [Request(app_bus, path, ACC, "GetChildren") for app_bus, path in candidates]
        )
        dormant = [
            index
            for index, result in enumerate(children)
            if answered(result)
            and all(path.endswith("/null") for _, path in result[0])
            and metadata.get("pid")
        ]
        if dormant:
            # Chromium/Electron expose their windows only after an assistive
            # client reads extended properties of the application, as Orca does.
            bus.many([Request(*candidates[i], ACC, "GetAttributes") for i in dormant])
            await asyncio.sleep(0.3)
            woken = bus.many(
                [Request(*candidates[i], ACC, "GetChildren") for i in dormant]
            )
            for index, result in zip(dormant, woken):
                children[index] = result
        return children

    @staticmethod
    def _frame_score(
        metadata: dict[str, Any], replies: list[Any]
    ) -> tuple[int, bool] | None:
        """How well a frame matches the window, and whether it is active.

        *replies* are the frame's name, extents and state; None for a dead frame.
        """
        name, extents, state = replies
        states = state_bits(state)
        if answered(state) and has_state(states, "defunct"):
            return None
        # Closed dialogs can linger as hidden frames with the same title.
        score = 1 if answered(state) and has_state(states, "showing") else 0
        if answered(name) and name[0] and name[0] == metadata["title"]:
            score += 5
        if answered(extents):
            x, y, width, height = extents[0]
            if (
                abs(x - metadata["x"]) < 8
                and abs(y - metadata["y"]) < 40
                and abs(width - metadata["width"]) < 16
                and abs(height - metadata["height"]) < 48
            ):
                score += 3
        return score, answered(state) and has_state(states, "active")

    def _best_frame(
        self,
        metadata: dict[str, Any],
        frames: list[tuple[str, str]],
        details: list[Any],
    ) -> tuple[str, str] | None:
        """Return the frame that matches the window best, if one does unambiguously."""
        scored: list[Scored] = []
        for index, frame in enumerate(frames):
            match = self._frame_score(metadata, details[index * 3 : index * 3 + 3])
            if match is not None:
                scored.append((frame, *match))
        best: tuple[str, str] | None = None
        best_score = 0
        ambiguous = False
        for frame, score, _ in scored:
            if score > best_score:
                best, best_score, ambiguous = frame, score, False
            elif score and score == best_score:
                newer = (
                    self._newer(frame[1], best[1])
                    if best is not None and frame[0] == best[0]
                    else None
                )
                if newer is None:
                    ambiguous = True
                elif newer:
                    # Toolkits such as Qt can leak the frame of a closed dialog;
                    # object paths grow, so the newest identical frame is live.
                    best = frame
        if ambiguous and best_score >= 3:
            return self._twin(
                metadata, [entry for entry in scored if entry[1] == best_score]
            )
        return None if ambiguous or best_score < 3 else best

    def _twin(
        self,
        metadata: dict[str, Any],
        tied: list[Scored],
    ) -> tuple[str, str] | None:
        """One of several identical windows of an app.

        Two "New Document" editors without screen positions: the focused one
        has the active frame; otherwise frames and X window ids both follow
        creation order.
        """
        if len({frame[0] for frame, _, _ in tied}) != 1:
            return None
        matching = [
            frame
            for frame, _, active in tied
            if active == bool(metadata.get("focused"))
        ]
        if len(matching) == 1:
            return matching[0]
        try:
            listed = self._list_windows()
        except Exception:  # noqa: BLE001 -- no inventory, no guess
            return None
        twins = sorted(
            window["id"]
            for window in listed
            if window.get("pid") == metadata.get("pid")
            and window["title"] == metadata["title"]
        )
        if len(twins) == len(tied) and metadata["id"] in twins:
            return tied[twins.index(metadata["id"])][0]
        return None

    @staticmethod
    def _newer(path: str, other: str) -> bool | None:
        left, right = path.rsplit("/", 1)[-1], other.rsplit("/", 1)[-1]
        if not (left.isdigit() and right.isdigit()):
            return None
        return int(left) > int(right)

    async def _root_for(self, bound: BoundWindow) -> tuple[str, str] | None:
        if bound.root is not None and self.atspi is not None:
            try:
                self.atspi.call(Request(*bound.root, ACC, "GetRoleName"), 1000)
            except Exception:  # noqa: BLE001 -- rediscover a replaced frame
                bound.root = None
            else:
                return bound.root
        bound.root = await self._ax_root(self._metadata(bound.window))
        return bound.root

    def _fetch(
        self,
        bus_name: str,
        entries: list[Entry],
        limit: int,
        nodes: dict[str, dict[str, Any]],
    ) -> bool:
        """Read subtrees breadth-first into ``nodes`` with one batch per level."""
        level: list[tuple[str, str | None, int, bool]] = [
            (path, parent, depth, False) for path, parent, depth in entries
        ]
        truncated = False
        fresh: list[dict[str, Any]] = []
        while level:
            parents = self._read_level(bus_name, level, nodes, fresh)
            children_of = self._children_of(bus_name, parents)
            level = []
            for node in parents:
                for child_path in children_of.get(node["path"], []):
                    if child_path in nodes:
                        continue
                    if len(nodes) + len(level) >= limit:
                        truncated = True
                        break
                    level.append((child_path, node["path"], node["depth"] + 1, True))
        self._details(bus_name, fresh)
        return truncated

    def _read_level(
        self,
        bus_name: str,
        level: list[tuple[str, str | None, int, bool]],
        nodes: dict[str, dict[str, Any]],
        fresh: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Read one level of objects into *nodes* (and *fresh*).

        Returns the ones whose children are read next.
        """
        results = self._accessibility().many(
            [
                request
                for path, _, _, _ in level
                for request in (
                    Request(
                        bus_name, path, PROPERTIES, "Get", (ACC, "ChildCount"), "(ss)"
                    ),
                    Request(bus_name, path, PROPERTIES, "Get", (ACC, "Name"), "(ss)"),
                    Request(bus_name, path, ACC, "GetRoleName"),
                    Request(bus_name, path, ACC, "GetState"),
                )
            ]
        )
        parents: list[dict[str, Any]] = []
        for index, (path, parent, depth, attach) in enumerate(level):
            count, name, role, states = results[index * 4 : index * 4 + 4]
            if not answered(role) or not answered(states):
                continue
            state = state_bits(states)
            if has_state(state, "defunct"):
                continue
            node: dict[str, Any] = {
                "path": path, "parent": parent, "depth": depth,
                "role": role_name(role[0]),
                "name": clean_text(name[0]) if answered(name) else "",
                "states": state, "children": [],
                "child_count": int(count[0]) if answered(count) else 0,
                "value": "", "description": "", "actions": [], "labels": [],
                "context": "",
            }  # fmt: skip
            nodes[path] = node
            fresh.append(node)
            if attach and parent in nodes:
                nodes[parent]["children"].append(path)
            if depth < MAX_DEPTH and (node["child_count"] or not answered(count)):
                parents.append(node)
        return parents

    def _children_of(
        self, bus_name: str, parents: list[dict[str, Any]]
    ) -> dict[str, list[str]]:
        """Return the child paths of each parent.

        Never enumerate huge virtual containers (a spreadsheet reports 2^31
        cells): applications build every child on request and hang for minutes.
        Their visible children are found by position.
        """
        listed = [n for n in parents if n["child_count"] <= MAX_CHILDREN]
        replies = self._accessibility().many(
            [Request(bus_name, n["path"], ACC, "GetChildren") for n in listed]
        )
        children_of: dict[str, list[str]] = {
            n["path"]: [p for b, p in reply[0] if b == bus_name]
            for n, reply in zip(listed, replies)
            if answered(reply)
        }
        for n in parents:
            if n["path"] not in children_of and n not in listed:
                n["managed"] = n["child_count"]
                children_of[n["path"]] = self._visible_children(bus_name, n)
        return children_of

    def _probe_area(
        self, bus_name: str, node: dict[str, Any], kind: int
    ) -> tuple[int, int, int, int] | None:
        """Return the part of a virtual container that the window shows.

        In *kind* coordinates; None if nothing of it is visible.
        """
        try:
            x, y, width, height = self._accessibility().call(
                Request(bus_name, node["path"], COMPONENT, "GetExtents", (kind,), "(u)")
            )[0]
        except Exception:  # noqa: BLE001 -- nothing visible to probe
            return None
        if self.viewport is not None:
            vx, vy, vw, vh = self.viewport
            if kind == WINDOW:
                vx, vy = 0, 0
            elif self.extent_bound is not None:
                # Probe where the toolkit believes the window is.
                dx, dy = self._screen_error(
                    Ref(bus_name, node["path"], "", ""),
                    self.extent_bound,
                    (x, y, width, height),
                )
                vx, vy = vx + dx, vy + dy
            left, top = max(x, vx), max(y, vy)
            right, bottom = min(x + width, vx + vw), min(y + height, vy + vh)
            x, y, width, height = left, top, right - left, bottom - top
        if width <= 0 or height <= 0:
            return None
        return x, y, width, height

    def _visible_children(self, bus_name: str, node: dict[str, Any]) -> list[str]:
        """Children of a virtual container found by probing its visible area."""
        kind = self._coords(bus_name)
        area = self._probe_area(bus_name, node, kind)
        if area is None:
            return []
        x, y, width, height = area
        step_x, step_y = 40, 14
        while (width // step_x + 1) * (height // step_y + 1) > 1200:
            step_x, step_y = step_x + 10, step_y + 4
        replies = self._accessibility().many(
            [
                Request(
                    bus_name,
                    node["path"],
                    COMPONENT,
                    "GetAccessibleAtPoint",
                    (px, py, kind),
                    "(iiu)",
                )
                for py in range(y + step_y // 2, y + height, step_y)
                for px in range(x + step_x // 2, x + width, step_x)
            ]
        )
        found: list[str] = []
        seen: set[str] = {node["path"]}
        for reply in replies:
            if not answered(reply):
                continue
            child_bus, child_path = reply[0]
            if (
                child_bus == bus_name
                and child_path not in seen
                and not child_path.endswith("/null")
            ):
                seen.add(child_path)
                found.append(child_path)
        return found[:MAX_CHILDREN]

    def _walk(
        self, bus_name: str, root_path: str, limit: int
    ) -> tuple[list[dict[str, Any]], bool]:
        """Return a fresh subtree as an index-linked list (root first)."""
        nodes: dict[str, dict[str, Any]] = {}
        with contextlib.suppress(Exception):
            # Chromium/Electron enable their full tree for assistive clients
            # that read extended properties, as Orca does.
            self._accessibility().call(
                Request(bus_name, root_path, ACC, "GetAttributes"), 1000
            )
        truncated = self._fetch(bus_name, [(root_path, None, 0)], limit, nodes)
        return self._flatten(nodes, root_path), truncated

    @staticmethod
    def _flatten(nodes: dict[str, dict[str, Any]], start: str) -> list[dict[str, Any]]:
        order: list[dict[str, Any]] = []
        positions: dict[str, int] = {}
        stack = [start]
        while stack:
            path = stack.pop()
            node = nodes.get(path)
            if node is None or path in positions:
                continue
            positions[path] = len(order)
            order.append(node)
            stack.extend(reversed(node["children"]))
        flat: list[dict[str, Any]] = []
        for node in order:
            copy = dict(node)
            copy["parent"] = (
                -1 if node["path"] == start else positions.get(node["parent"], -1)
            )
            copy["children"] = [
                positions[c] for c in node["children"] if c in positions
            ]
            copy["labels"] = list(node["labels"])
            flat.append(copy)
        return flat

    def _details(self, bus_name: str, nodes: list[dict[str, Any]]) -> None:
        """Fetch values, actions, descriptions and labels where they matter."""
        bus = self._accessibility()
        first: list[Request] = []
        targets: list[tuple[int, str]] = []
        for index, node in enumerate(nodes):
            node.update(value="", description="", actions=[], labels=[])
            for kind, request in _wanted_details(bus_name, node):
                first.append(request)
                targets.append((index, kind))
        second: list[Request] = []
        followups: list[tuple[int, str, int | None]] = []
        for (index, kind), result in zip(targets, bus.many(first)):
            if not answered(result):
                continue
            node = nodes[index]
            _apply_answer(node, kind, result)
            for request, follow, extra in _followups(
                bus_name, node["path"], kind, result
            ):
                second.append(request)
                followups.append((index, follow, extra))
        for node in nodes:
            text = _range_text(node.pop("range", None) or {})
            if text is not None:
                node["value"] = text
        for (index, kind, extra), result in zip(followups, bus.many(second)):
            if answered(result):
                _apply_followup(nodes[index], kind, extra, result)

    def _refresh(self, bus_name: str, nodes: list[dict[str, Any]]) -> None:
        """Re-read changed properties of known nodes in place."""
        if not nodes:
            return
        results = self._accessibility().many(
            [
                request
                for node in nodes
                for request in (
                    Request(
                        bus_name, node["path"], PROPERTIES, "Get", (ACC, "Name"), "(ss)"
                    ),
                    Request(bus_name, node["path"], ACC, "GetRoleName"),
                    Request(bus_name, node["path"], ACC, "GetState"),
                )
            ]
        )
        for index, node in enumerate(nodes):
            name, role, states = results[index * 3 : index * 3 + 3]
            if answered(name):
                node["name"] = clean_text(name[0])
            if answered(role):
                node["role"] = role_name(role[0])
            if answered(states):
                node["states"] = state_bits(states)
        self._details(bus_name, nodes)

    @staticmethod
    def _region(nodes: dict[str, dict[str, Any]], path: str, cap: int = 1500) -> str:
        """Return the nearest enclosing region (table, list, form, dialog…) of a node."""

        def size(start: str) -> int:
            count, pending = 0, [start]
            while pending and count <= cap:
                count += 1
                pending.extend(nodes[pending.pop()]["children"])
            return count

        best = path
        while True:
            parent: Any = nodes[best]["parent"]
            if parent not in nodes or size(parent) > cap:
                return best
            best = parent
            if nodes[best]["role"] in REGION_ROLES:
                return best

    @staticmethod
    def _changed(
        nodes: dict[str, dict[str, Any]], changes: dict[str, Any]
    ) -> tuple[set[str], set[str]]:
        """Return the known paths to re-read whole (structure) and those to refresh."""
        structure = {path for path in changes["structure"] if path in nodes}
        for path in changes.get("defunct", ()):
            if path in nodes and nodes[path]["parent"] in nodes:
                structure.add(nodes[path]["parent"])
        structure |= set(changes.get("regions", ()))
        props = {path for path in changes["props"] if path in nodes} - structure
        return structure, props

    @staticmethod
    def _covered(
        nodes: dict[str, dict[str, Any]], structure: set[str], path: str
    ) -> bool:
        """Whether an ancestor of *path* is re-read anyway."""
        parent: str | None = nodes[path]["parent"]
        while parent is not None:
            if parent in structure:
                return True
            parent = nodes[parent]["parent"] if parent in nodes else None
        return False

    def _update(
        self, mirror: dict[str, Any], changes: dict[str, Any], limit: int
    ) -> bool:
        """Apply change events to the mirror; False when a full read is cheaper."""
        nodes = mirror["nodes"]
        root_path = mirror["root"][1]
        if any(path not in nodes for path in changes["documents"]):
            # A document was attached without children-changed events (Chromium
            # does this while enabling web accessibility): its place is unknown.
            return False
        structure, props = self._changed(nodes, changes)
        if not structure and not props:
            return True
        tops = [path for path in structure if not self._covered(nodes, structure, path)]
        if root_path in tops or len(tops) > 300:
            return False
        for path in tops:
            self._reread(mirror, path, limit)
        self._refresh(
            mirror["root"][0], [nodes[path] for path in props if path in nodes]
        )
        mirror["version"] += 1
        return True

    def _reread(self, mirror: dict[str, Any], path: str, limit: int) -> None:
        """Replace a subtree of the mirror with a fresh read."""
        nodes = mirror["nodes"]
        node = nodes[path]
        parent, depth = node["parent"], node["depth"]
        pending = [path]
        while pending:
            removed = nodes.pop(pending.pop(), None)
            if removed is not None:
                pending.extend(removed["children"])
        fresh: dict[str, dict[str, Any]] = {}
        if self._fetch(
            mirror["root"][0],
            [(path, parent, depth)],
            max(1, limit - len(nodes)),
            fresh,
        ):
            mirror["truncated"] = True
        nodes.update(fresh)
        if path not in fresh and parent in nodes:
            nodes[parent]["children"] = [
                c for c in nodes[parent]["children"] if c != path
            ]
