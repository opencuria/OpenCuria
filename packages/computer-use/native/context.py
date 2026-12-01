"""Context labels that name controls by label, table, layout or neighbor."""

from __future__ import annotations

from typing import Any

from common import (
    CELL_ROLES,
    COMPONENT,
    CONTEXT_ROLES,
    HEADER_ROLES,
    IGNORED_ACTIONS,
    INTERACTIVE_ROLES,
    ROW_ROLES,
    STATIC_ROLES,
    TABLE_ROLES,
    TEXT_ROLES,
    TOGGLE_ROLES,
    _has,
    _ok,
)


class ContextMixin:
    """Derive the context shown next to controls from the surrounding tree."""

    @staticmethod
    def _interactive(node: dict[str, Any]) -> bool:
        states = node["states"]
        if node["role"] in INTERACTIVE_ROLES:
            return True
        if any(
            _has(states, flag)
            for flag in ("focusable", "editable", "checkable", "expandable")
        ):
            return True
        return any(action.lower() not in IGNORED_ACTIONS for action in node["actions"])

    @staticmethod
    def _text_of(nodes: list[dict[str, Any]], index: int, *, last: bool = False) -> str:
        """The first (or last) visible text inside a subtree."""
        stack = [index]
        found = ""
        visited = 0
        while stack and visited < 80:
            visited += 1
            current = stack.pop(0) if not last else stack.pop()
            node = nodes[current]
            text = node["name"] or (
                node["value"] if node["role"] in STATIC_ROLES else ""
            )
            if text:
                if not last:
                    return text[:80]
                found = text[:80]
            children = node["children"]
            if last:
                stack.extend(children)
            else:
                stack[0:0] = children
        return found

    def _contexts(self, bus_name: str, nodes: list[dict[str, Any]]) -> None:
        """Name label-related controls; describe the rest by table, layout or neighbor."""
        need: list[int] = []
        for index, node in enumerate(nodes):
            if (
                node["name"]
                or node["role"] not in CONTEXT_ROLES
                or not self._interactive(node)
            ):
                continue
            if node["labels"]:
                node["name"] = ", ".join(node["labels"])
                continue
            if _has(node["states"], "multi_line") or node["description"]:
                continue  # editors and documents; a description already labels it
            if any(self._text_of(nodes, child) for child in node["children"]):
                continue
            node["context"] = self._table_context(nodes, index)
            if not node["context"]:
                need.append(index)
        if need:
            self._spatial_contexts(bus_name, nodes, need)
        groups: dict[tuple[int, str, str], list[int]] = {}
        for index, node in enumerate(nodes):
            if node["context"]:
                groups.setdefault(
                    (node["parent"], node["role"], node["context"]), []
                ).append(index)
        for members in groups.values():
            if len(members) > 1:
                for position, index in enumerate(members, 1):
                    nodes[index]["context"] += f" #{position}"

    def _spatial_contexts(
        self, bus_name: str, nodes: list[dict[str, Any]], need: list[int]
    ) -> None:
        """Use the label left of a control (its row) and the text above it (its column)."""
        texts: set[int] = set()
        for index in need[:200]:
            scope = index
            for _ in range(4):
                if nodes[scope]["parent"] < 0:
                    break
                scope = nodes[scope]["parent"]
            pending = [scope]
            found = 0
            while pending and found < 400:
                current = pending.pop()
                node = nodes[current]
                if node["role"] in TEXT_ROLES | HEADER_ROLES | CELL_ROLES | {
                    "heading",
                    "row header",
                } and (node["name"] or node["value"]):
                    texts.add(current)
                    found += 1
                pending.extend(node["children"])
        wanted = sorted(set(need[:200]) | texts)
        extents: dict[int, tuple[int, int, int, int]] = {}
        if self.atspi is not None and wanted:
            results = self.atspi.many(
                [
                    (
                        bus_name,
                        nodes[i]["path"],
                        COMPONENT,
                        "GetExtents",
                        (self._coords(bus_name),),
                        "(u)",
                    )
                    for i in wanted
                ]
            )
            for index, result in zip(wanted, results):
                if _ok(result) and result[0][2] > 0 and result[0][3] > 0:
                    extents[index] = tuple(result[0])
        # Text inside another control's own container (a chosen value, a chip)
        # labels that control, not its neighbors.
        controls = [0] * len(nodes)
        for position in range(len(nodes) - 1, -1, -1):
            item = nodes[position]
            own = int(item["role"] in CONTEXT_ROLES and self._interactive(item))
            controls[position] = own + sum(controls[c] for c in item["children"])

        def foreign(text: int, target: int) -> bool:
            lineage = set()
            current = target
            while current >= 0:
                lineage.add(current)
                current = nodes[current]["parent"]
            current = nodes[text]["parent"]
            for _ in range(3):
                if current < 0 or current in lineage:
                    return False
                if controls[current]:
                    return True
                current = nodes[current]["parent"]
            return False

        for index in need:
            node = nodes[index]
            box = extents.get(index)
            context = ""
            if box is not None:
                x, y, width, height = box
                cx, cy = x + width / 2, y + height / 2
                # Text within the control's own wrapper (a chosen chip, a unit
                # prefix) only labels it when no label stands outside of it.
                wrapper = set()
                current = node["parent"]
                for _ in range(2):
                    if current < 0:
                        break
                    wrapper.add(current)
                    current = nodes[current]["parent"]

                def within(text: int, wrapper: set[int] = wrapper) -> bool:
                    current = nodes[text]["parent"]
                    for _ in range(2):
                        if current < 0:
                            return False
                        if current in wrapper:
                            return True
                        current = nodes[current]["parent"]
                    return False

                rows: dict[bool, tuple[float, int]] = {}
                column, column_gap = None, max(3 * height, 60)
                # Check boxes and radio buttons are labeled by the text right
                # next to them ("[x] Bacon"); it wins over row and column text.
                follows = node["role"] in TOGGLE_ROLES
                right, right_gap = None, max(40, 2 * height)
                for text in texts:
                    other = extents.get(text)
                    if other is None or text == index or foreign(text, index):
                        continue
                    ox, oy, ow, oh = other
                    if (
                        follows
                        and abs((oy + oh / 2) - cy) <= max(height, oh) / 2
                        and ox >= x + width - 2
                        and ox - (x + width) < right_gap
                    ):
                        right, right_gap = text, ox - (x + width)
                    if abs((oy + oh / 2) - cy) <= max(height, oh) / 2 and ox + ow <= cx:
                        gap, inner = cx - (ox + ow), within(text)
                        if gap < rows.get(inner, (float("inf"), -1))[0]:
                            rows[inner] = (gap, text)
                    if (
                        abs((ox + ow / 2) - cx) <= max(width, ow) / 2 + 4
                        and oy + oh <= cy
                        and cy - (oy + oh) < column_gap
                    ):
                        column, column_gap = text, cy - (oy + oh)
                row = (rows.get(False) or rows.get(True) or (0, None))[1]
                if right is not None:
                    row, column = right, None
                parts = []
                for choice in (row, column):
                    if choice is not None:
                        label = nodes[choice]["name"] or nodes[choice]["value"]
                        if label and label not in parts:
                            parts.append(label[:80])
                context = " › ".join(parts)
            if not context and not node["value"]:
                context = self._preceding_text(nodes, index)
            node["context"] = context

    def _table_context(self, nodes: list[dict[str, Any]], index: int) -> str:
        cell = index
        for _ in range(4):
            cell = nodes[cell]["parent"]
            if cell < 0:
                return ""
            if nodes[cell]["role"] in CELL_ROLES:
                break
        else:
            return ""
        row = nodes[cell]["parent"]
        if row < 0 or nodes[row]["role"] not in ROW_ROLES:
            return ""
        cells = [
            c
            for c in nodes[row]["children"]
            if nodes[c]["role"] in CELL_ROLES | HEADER_ROLES | {"row header"}
        ]
        if cell not in cells:
            return ""
        column = cells.index(cell)
        table = nodes[row]["parent"]
        for _ in range(3):
            if table < 0 or nodes[table]["role"] in TABLE_ROLES:
                break
            table = nodes[table]["parent"]
        parts = []
        if cells[0] != cell:
            parts.append(self._text_of(nodes, cells[0]))
        if table >= 0:
            rows = []
            pending = list(nodes[table]["children"])
            while pending and len(rows) < 3:
                current = pending.pop(0)
                if nodes[current]["role"] in ROW_ROLES:
                    rows.append(current)
                elif nodes[current]["role"] not in CELL_ROLES:
                    pending[0:0] = nodes[current]["children"]
            for candidate in rows:
                headers = [
                    c
                    for c in nodes[candidate]["children"]
                    if nodes[c]["role"] in HEADER_ROLES | CELL_ROLES
                ]
                if (
                    candidate != row
                    and column < len(headers)
                    and (
                        any(nodes[c]["role"] in HEADER_ROLES for c in headers)
                        or candidate == rows[0]
                    )
                ):
                    parts.append(self._text_of(nodes, headers[column]))
                    break
        return " › ".join(part for part in parts if part)

    def _preceding_text(self, nodes: list[dict[str, Any]], index: int) -> str:
        current = index
        for _ in range(4):
            parent = nodes[current]["parent"]
            if parent < 0:
                return ""
            siblings = nodes[parent]["children"]
            position = siblings.index(current) if current in siblings else 0
            for sibling in reversed(siblings[:position]):
                if self._holds_control(nodes, sibling):
                    continue  # another field, or chips of a chosen value
                text = self._text_of(nodes, sibling, last=True)
                if text:
                    return text
            current = parent
        return ""

    def _holds_control(self, nodes: list[dict[str, Any]], index: int) -> bool:
        pending, visited = [index], 0
        while pending and visited < 200:
            visited += 1
            node = nodes[pending.pop()]
            if node["role"] in CONTEXT_ROLES and self._interactive(node):
                return True
            pending.extend(node["children"])
        return False
