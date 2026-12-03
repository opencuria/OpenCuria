"""A window's AT-SPI root and the event-maintained mirror of its tree."""

from __future__ import annotations

import contextlib
import time
from typing import Any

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
    _clean,
    _has,
    _number,
    _ok,
    _role,
    _states,
)


class TreeMixin:
    """Find a window's accessibility root and keep its tree mirror current."""

    def _ax_root(self, metadata: dict[str, Any]) -> tuple[str, str] | None:
        """Match an X11 window to its AT-SPI frame by process, title and geometry."""
        bus = self.atspi
        if bus is None:
            return None
        bus.pump()
        try:
            apps = bus.call(REGISTRY, ROOT, ACC, "GetChildren")[0]
        except Exception:  # noqa: BLE001 -- the registry may be restarting
            return None
        candidates = []
        for app_bus, app_path in apps[:200]:
            pid = bus.pid(app_bus)
            if metadata.get("pid") and pid and pid != metadata["pid"]:
                continue
            candidates.append((app_bus, app_path))
        children = bus.many(
            [
                (app_bus, path, ACC, "GetChildren", None, None)
                for app_bus, path in candidates
            ]
        )
        dormant = [
            index
            for index, result in enumerate(children)
            if _ok(result)
            and all(path.endswith("/null") for _, path in result[0])
            and metadata.get("pid")
        ]
        if dormant:
            # Chromium/Electron expose their windows only after an assistive
            # client reads extended properties of the application, as Orca does.
            bus.many(
                [(*candidates[i], ACC, "GetAttributes", None, None) for i in dormant]
            )
            time.sleep(0.3)
            for index, result in zip(
                dormant,
                bus.many(
                    [(*candidates[i], ACC, "GetChildren", None, None) for i in dormant]
                ),
            ):
                children[index] = result
        frames = [
            (app_bus, path)
            for (app_bus, _), result in zip(candidates, children)
            if _ok(result)
            for child_bus, path in result[0][:100]
            if child_bus == app_bus
        ]
        details = bus.many(
            [
                request
                for frame_bus, path in frames
                for request in (
                    (frame_bus, path, PROPERTIES, "Get", (ACC, "Name"), "(ss)"),
                    (frame_bus, path, COMPONENT, "GetExtents", (SCREEN,), "(u)"),
                    (frame_bus, path, ACC, "GetState", None, None),
                )
            ]
        )
        best = None
        best_score = 0
        ambiguous = False
        scored: list[tuple[tuple[str, str], int, bool]] = []
        for index, frame in enumerate(frames):
            name, extents, state = details[index * 3 : index * 3 + 3]
            if _ok(state) and _has(_states(state), "defunct"):
                continue
            # Closed dialogs can linger as hidden frames with the same title.
            score = 1 if _ok(state) and _has(_states(state), "showing") else 0
            if _ok(name) and name[0] and name[0] == metadata["title"]:
                score += 5
            if _ok(extents):
                x, y, width, height = extents[0]
                if (
                    abs(x - metadata["x"]) < 8
                    and abs(y - metadata["y"]) < 40
                    and abs(width - metadata["width"]) < 16
                    and abs(height - metadata["height"]) < 48
                ):
                    score += 3
            scored.append((frame, score, _ok(state) and _has(_states(state), "active")))
            if score > best_score:
                best, best_score, ambiguous = frame, score, False
            elif score and score == best_score:
                if (
                    best is not None
                    and frame[0] == best[0]
                    and self._newer(frame[1], best[1]) is not None
                ):
                    # Toolkits such as Qt can leak the frame of a closed dialog;
                    # object paths grow, so the newest identical frame is live.
                    best = frame if self._newer(frame[1], best[1]) else best
                else:
                    ambiguous = True
        if ambiguous and best_score >= 3:
            return self._twin(
                metadata, [entry for entry in scored if entry[1] == best_score]
            )
        return None if ambiguous or best_score < 3 else best

    def _twin(
        self,
        metadata: dict[str, Any],
        tied: list[tuple[tuple[str, str], int, bool]],
    ) -> tuple[str, str] | None:
        """One of several identical windows of an app (two "New Document"
        editors without screen positions): the focused one has the active
        frame; otherwise frames and X window ids both follow creation order."""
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

    def _root_for(self, bound: BoundWindow) -> tuple[str, str] | None:
        if bound.root is not None and self.atspi is not None:
            try:
                self.atspi.call(*bound.root, ACC, "GetRoleName", timeout=1000)
                return bound.root
            except Exception:  # noqa: BLE001 -- rediscover a replaced frame
                bound.root = None
        bound.root = self._ax_root(self._metadata(bound.window))
        return bound.root

    def _fetch(
        self,
        bus_name: str,
        entries: list[tuple[str, str | None, int]],
        limit: int,
        nodes: dict[str, dict[str, Any]],
    ) -> bool:
        """Read subtrees breadth-first into ``nodes`` with one batch per level."""
        bus = self.atspi
        assert bus is not None
        level = [(path, parent, depth, False) for path, parent, depth in entries]
        truncated = False
        fresh: list[dict[str, Any]] = []
        while level:
            requests = []
            for path, _, _, _ in level:
                requests += [
                    (bus_name, path, PROPERTIES, "Get", (ACC, "ChildCount"), "(ss)"),
                    (bus_name, path, PROPERTIES, "Get", (ACC, "Name"), "(ss)"),
                    (bus_name, path, ACC, "GetRoleName", None, None),
                    (bus_name, path, ACC, "GetState", None, None),
                ]
            results = bus.many(requests)
            parents: list[dict[str, Any]] = []
            for index, (path, parent, depth, attach) in enumerate(level):
                count, name, role, states = results[index * 4 : index * 4 + 4]
                if not _ok(role) or not _ok(states):
                    continue
                state = _states(states)
                if _has(state, "defunct"):
                    continue
                node = {
                    "path": path, "parent": parent, "depth": depth,
                    "role": _role(role[0]),
                    "name": _clean(name[0]) if _ok(name) else "",
                    "states": state, "children": [],
                    "child_count": int(count[0]) if _ok(count) else 0,
                    "value": "", "description": "", "actions": [], "labels": [],
                    "context": "",
                }  # fmt: skip
                nodes[path] = node
                fresh.append(node)
                if attach and parent in nodes:
                    nodes[parent]["children"].append(path)
                if depth < MAX_DEPTH and (node["child_count"] or not _ok(count)):
                    parents.append(node)
            # Never enumerate huge virtual containers (a spreadsheet reports
            # 2^31 cells): applications build every child on request and hang
            # for minutes. Their visible children are found by position.
            listed = [n for n in parents if n["child_count"] <= MAX_CHILDREN]
            replies = bus.many(
                [(bus_name, n["path"], ACC, "GetChildren", None, None) for n in listed]
            )
            children_of = {
                n["path"]: [p for b, p in reply[0] if b == bus_name]
                for n, reply in zip(listed, replies)
                if _ok(reply)
            }
            for n in parents:
                if n["path"] not in children_of and n not in listed:
                    n["managed"] = n["child_count"]
                    children_of[n["path"]] = self._visible_children(bus_name, n)
            following: list[tuple[str, str | None, int, bool]] = []
            for n in parents:
                for child_path in children_of.get(n["path"], []):
                    if child_path in nodes:
                        continue
                    if len(nodes) + len(following) >= limit:
                        truncated = True
                        break
                    following.append((child_path, n["path"], n["depth"] + 1, True))
            level = following
        self._details(bus_name, fresh)
        return truncated

    def _visible_children(self, bus_name: str, node: dict[str, Any]) -> list[str]:
        """Children of a virtual container found by probing its visible area."""
        bus = self.atspi
        assert bus is not None
        kind = self._coords(bus_name)
        try:
            x, y, width, height = bus.call(
                bus_name, node["path"], COMPONENT, "GetExtents", (kind,), "(u)"
            )[0]
        except Exception:  # noqa: BLE001 -- nothing visible to probe
            return []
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
            return []
        step_x, step_y = 40, 14
        while (width // step_x + 1) * (height // step_y + 1) > 1200:
            step_x, step_y = step_x + 10, step_y + 4
        points = [
            (px, py)
            for py in range(y + step_y // 2, y + height, step_y)
            for px in range(x + step_x // 2, x + width, step_x)
        ]
        found: list[str] = []
        seen: set[str] = {node["path"]}
        for reply in bus.many(
            [
                (
                    bus_name,
                    node["path"],
                    COMPONENT,
                    "GetAccessibleAtPoint",
                    (px, py, kind),
                    "(iiu)",
                )
                for px, py in points
            ]
        ):
            if _ok(reply):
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
        """A fresh subtree as an index-linked list (root first)."""
        nodes: dict[str, dict[str, Any]] = {}
        with contextlib.suppress(Exception):
            # Chromium/Electron enable their full tree for assistive clients
            # that read extended properties, as Orca does.
            self.atspi.call(bus_name, root_path, ACC, "GetAttributes", timeout=1000)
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
        flat = []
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
        bus = self.atspi
        assert bus is not None
        first: list[tuple] = []
        targets: list[tuple[int, str]] = []
        for index, node in enumerate(nodes):
            role, states, path = node["role"], node["states"], node["path"]
            node.update(value="", description="", actions=[], labels=[])
            control = role in INTERACTIVE_ROLES or any(
                _has(states, flag) for flag in ("focusable", "editable", "checkable")
            )
            if control or role in {
                "image",
                "icon",
                "dialog",
                "alert",
                "file chooser",
                "document web",
                "document frame",
            }:
                first.append(
                    (bus_name, path, PROPERTIES, "Get", (ACC, "Description"), "(ss)")
                )
                targets.append((index, "description"))
            if role not in STATIC_ROLES:
                first.append((bus_name, path, ACTION, "GetName", (0,), "(i)"))
                targets.append((index, "action0"))
            if control:
                first.append(
                    (bus_name, path, PROPERTIES, "Get", (ACTION, "NActions"), "(ss)")
                )
                targets.append((index, "nactions"))
            if role != "password text" and (
                _has(states, "editable")
                or role in CELL_ROLES
                or role in {"terminal", "document text"}
                or (
                    not node["name"]
                    and not node["child_count"]
                    and role not in CONTAINERS
                )
            ):
                first.append(
                    (
                        bus_name,
                        path,
                        PROPERTIES,
                        "Get",
                        (TEXT, "CharacterCount"),
                        "(ss)",
                    )
                )
                targets.append((index, "characters"))
            if (
                role
                in {
                    "slider",
                    "spin button",
                    "spin box",
                    "progress bar",
                    "dial",
                    "level bar",
                    "scroll bar",
                }
                and role != "scroll bar"
            ):
                # Individual properties only: some ATK bridges abort the whole
                # application while serializing Properties.GetAll(Value).
                for prop in ("CurrentValue", "MinimumValue", "MaximumValue"):
                    first.append(
                        (bus_name, path, PROPERTIES, "Get", (VALUE, prop), "(ss)")
                    )
                    targets.append((index, prop))
            if not node["name"] and control:
                first.append((bus_name, path, ACC, "GetRelationSet", None, None))
                targets.append((index, "relations"))
        results = bus.many(first)
        second: list[tuple] = []
        followups: list[tuple[int, str, Any]] = []
        for (index, kind), result in zip(targets, results):
            if not _ok(result):
                continue
            node = nodes[index]
            path = node["path"]
            if kind == "description":
                node["description"] = _clean(result[0])
            elif kind == "action0":
                node["actions"] = [str(result[0])]
            elif kind == "nactions":
                for action in range(1, min(int(result[0]), 10)):
                    second.append((bus_name, path, ACTION, "GetName", (action,), "(i)"))
                    followups.append((index, "action", action))
            elif kind == "characters":
                count = int(result[0])
                if count > 0:
                    second.append(
                        (
                            bus_name,
                            path,
                            TEXT,
                            "GetText",
                            (0, min(count, MAX_VALUE)),
                            "(ii)",
                        )
                    )
                    followups.append((index, "text", count))
            elif kind in {"CurrentValue", "MinimumValue", "MaximumValue"}:
                node.setdefault("range", {})[kind] = result[0]
            elif kind == "relations":
                for relation, related in result[0]:
                    if relation == LABELLED_BY:
                        for target_bus, target_path in related[:3]:
                            second.append(
                                (
                                    target_bus,
                                    target_path,
                                    PROPERTIES,
                                    "Get",
                                    (ACC, "Name"),
                                    "(ss)",
                                )
                            )
                            followups.append((index, "label", None))
        for node in nodes:
            numbers = node.pop("range", None)
            if numbers and "CurrentValue" in numbers:
                text = _number(numbers["CurrentValue"])
                low, high = numbers.get("MinimumValue"), numbers.get("MaximumValue")
                if low is not None and high is not None and high > low:
                    text += f" ({_number(low)}–{_number(high)})"
                node["value"] = text
        for (index, kind, extra), result in zip(followups, bus.many(second)):
            if not _ok(result):
                continue
            node = nodes[index]
            if kind == "action":
                node["actions"].append(str(result[0]))
            elif kind == "text":
                value = _clean(result[0], multiline=True)
                if extra > MAX_VALUE:
                    value += f"… ({extra} chars)"
                node["value"] = value
            elif kind == "label" and _clean(result[0]):
                node["labels"].append(_clean(result[0]))

    def _refresh(self, bus_name: str, nodes: list[dict[str, Any]]) -> None:
        """Re-read changed properties of known nodes in place."""
        if not nodes:
            return
        bus = self.atspi
        assert bus is not None
        results = bus.many(
            [
                request
                for node in nodes
                for request in (
                    (bus_name, node["path"], PROPERTIES, "Get", (ACC, "Name"), "(ss)"),
                    (bus_name, node["path"], ACC, "GetRoleName", None, None),
                    (bus_name, node["path"], ACC, "GetState", None, None),
                )
            ]
        )
        for index, node in enumerate(nodes):
            name, role, states = results[index * 3 : index * 3 + 3]
            if _ok(name):
                node["name"] = _clean(name[0])
            if _ok(role):
                node["role"] = _role(role[0])
            if _ok(states):
                node["states"] = _states(states)
        self._details(bus_name, nodes)

    @staticmethod
    def _region(nodes: dict[str, dict[str, Any]], path: str, cap: int = 1500) -> str:
        """The nearest enclosing region (table, list, form, dialog…) of a node."""

        def size(start: str) -> int:
            count, pending = 0, [start]
            while pending and count <= cap:
                count += 1
                pending.extend(nodes[pending.pop()]["children"])
            return count

        best = path
        while True:
            parent = nodes[best]["parent"]
            if parent not in nodes or size(parent) > cap:
                return best
            best = parent
            if nodes[best]["role"] in REGION_ROLES:
                return best

    def _update(
        self, mirror: dict[str, Any], changes: dict[str, Any], limit: int
    ) -> bool:
        """Apply change events to the mirror; False when a full read is cheaper."""
        nodes = mirror["nodes"]
        bus_name, root_path = mirror["root"]
        if any(path not in nodes for path in changes["documents"]):
            # A document was attached without children-changed events (Chromium
            # does this while enabling web accessibility): its place is unknown.
            return False
        structure = {path for path in changes["structure"] if path in nodes}
        for path in changes.get("defunct", ()):
            if path in nodes and nodes[path]["parent"] in nodes:
                structure.add(nodes[path]["parent"])
        structure |= set(changes.get("regions", ()))
        props = {path for path in changes["props"] if path in nodes} - structure
        if not structure and not props:
            return True

        def covered(path: str) -> bool:
            parent = nodes[path]["parent"]
            while parent is not None:
                if parent in structure:
                    return True
                parent = nodes[parent]["parent"] if parent in nodes else None
            return False

        tops = [path for path in structure if not covered(path)]
        if root_path in tops or len(tops) > 300:
            return False
        for path in tops:
            node = nodes[path]
            parent, depth = node["parent"], node["depth"]
            pending = [path]
            while pending:
                removed = nodes.pop(pending.pop(), None)
                if removed is not None:
                    pending.extend(removed["children"])
            fresh: dict[str, dict[str, Any]] = {}
            if self._fetch(
                bus_name, [(path, parent, depth)], max(1, limit - len(nodes)), fresh
            ):
                mirror["truncated"] = True
            nodes.update(fresh)
            if path not in fresh and parent in nodes:
                nodes[parent]["children"] = [
                    c for c in nodes[parent]["children"] if c != path
                ]
        self._refresh(bus_name, [nodes[path] for path in props if path in nodes])
        mirror["version"] += 1
        return True
