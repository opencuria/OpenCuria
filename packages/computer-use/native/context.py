"""Context labels that name controls by label, table, layout or neighbor."""

from __future__ import annotations

from dataclasses import dataclass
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
    Request,
    answered,
    has_state,
)
from desktop import Desktop

#: Joins the parts of a context ("Row label > Column header").
SEPARATOR = " \u203a "
#: Roles whose text may label a control next to or above it.
LABEL_ROLES = TEXT_ROLES | HEADER_ROLES | CELL_ROLES | {"heading", "row header"}


@dataclass
class _Layout:
    """Where texts and controls are, to name controls by what is next to them.

    *extents* are screen boxes of the texts and the controls; *controls* counts
    the labelable controls in each node's subtree.
    """

    nodes: list[dict[str, Any]]
    texts: set[int]
    extents: dict[int, tuple[int, int, int, int]]
    controls: list[int]

    def _ancestors(self, index: int, levels: int) -> list[int]:
        """Up to *levels* ancestors of a node, nearest first."""
        found: list[int] = []
        current: int = self.nodes[index]["parent"]
        while current >= 0 and len(found) < levels:
            found.append(current)
            current = self.nodes[current]["parent"]
        return found

    def foreign(self, text: int, target: int) -> bool:
        """Tell whether a text lies inside another control's own container.

        Such text (a chosen value, a chip) labels that control, not its
        neighbors.
        """
        lineage = {target}
        current: int = self.nodes[target]["parent"]
        while current >= 0:
            lineage.add(current)
            current = self.nodes[current]["parent"]
        current = self.nodes[text]["parent"]
        for _ in range(3):
            if current < 0 or current in lineage:
                return False
            if self.controls[current]:
                return True
            current = self.nodes[current]["parent"]
        return False

    def _nearby(self, index: int) -> list[tuple[int, tuple[int, int, int, int]]]:
        """Return the texts that may label a control, with their boxes."""
        return [
            (text, box)
            for text in self.texts
            if (box := self.extents.get(text)) is not None
            and text != index
            and not self.foreign(text, index)
        ]

    def context(self, index: int) -> str:
        """Return a control's context from the texts around it.

        The label left of it (its row) and the text above it (its column); for
        check boxes and radio buttons the text right of them.
        """
        box = self.extents.get(index)
        if box is None:
            return ""
        nearby = self._nearby(index)
        row = self._row_label(index, box, nearby)
        column = self._column_label(box, nearby)
        if self.nodes[index]["role"] in TOGGLE_ROLES:
            # Check boxes and radio buttons are labeled by the text right
            # next to them ("[x] Bacon"); it wins over row and column text.
            right = self._right_label(box, nearby)
            if right is not None:
                row, column = right, None
        parts: list[str] = []
        for choice in (row, column):
            if choice is not None:
                label = self.nodes[choice]["name"] or self.nodes[choice]["value"]
                if label and label not in parts:
                    parts.append(label[:80])
        return SEPARATOR.join(parts)

    @staticmethod
    def _right_label(
        box: tuple[int, int, int, int],
        nearby: list[tuple[int, tuple[int, int, int, int]]],
    ) -> int | None:
        x, y, width, height = box
        cy = y + height / 2
        right, right_gap = None, max(40, 2 * height)
        for text, (ox, oy, _, oh) in nearby:
            if (
                abs((oy + oh / 2) - cy) <= max(height, oh) / 2
                and ox >= x + width - 2
                and ox - (x + width) < right_gap
            ):
                right, right_gap = text, ox - (x + width)
        return right

    def _row_label(
        self,
        index: int,
        box: tuple[int, int, int, int],
        nearby: list[tuple[int, tuple[int, int, int, int]]],
    ) -> int | None:
        """Return the nearest text left of a control on its line.

        Text within the control's own wrapper (a chosen chip, a unit prefix)
        only labels it when no label stands outside of it.
        """
        x, y, width, height = box
        cx, cy = x + width / 2, y + height / 2
        wrapper = set(self._ancestors(index, 2))
        rows: dict[bool, tuple[float, int]] = {}
        for text, (ox, oy, ow, oh) in nearby:
            if abs((oy + oh / 2) - cy) <= max(height, oh) / 2 and ox + ow <= cx:
                gap = cx - (ox + ow)
                inner = bool(wrapper.intersection(self._ancestors(text, 2)))
                if gap < rows.get(inner, (float("inf"), -1))[0]:
                    rows[inner] = (gap, text)
        best = rows.get(False) or rows.get(True)
        return best[1] if best is not None else None

    @staticmethod
    def _column_label(
        box: tuple[int, int, int, int],
        nearby: list[tuple[int, tuple[int, int, int, int]]],
    ) -> int | None:
        """Return the nearest text above a control in its column."""
        x, y, width, height = box
        cx, cy = x + width / 2, y + height / 2
        column, column_gap = None, max(3 * height, 60)
        for text, (ox, oy, ow, oh) in nearby:
            if (
                abs((ox + ow / 2) - cx) <= max(width, ow) / 2 + 4
                and oy + oh <= cy
                and cy - (oy + oh) < column_gap
            ):
                column, column_gap = text, cy - (oy + oh)
        return column


class ContextMixin(Desktop):
    """Derive the context shown next to controls from the surrounding tree."""

    @staticmethod
    def _interactive(node: dict[str, Any]) -> bool:
        states = node["states"]
        if node["role"] in INTERACTIVE_ROLES:
            return True
        if any(
            has_state(states, flag)
            for flag in ("focusable", "editable", "checkable", "expandable")
        ):
            return True
        return any(action.lower() not in IGNORED_ACTIONS for action in node["actions"])

    @staticmethod
    def _text_of(nodes: list[dict[str, Any]], index: int, *, last: bool = False) -> str:
        """Return the first (or last) visible text inside a subtree."""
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
        need = [index for index in range(len(nodes)) if self._own_context(nodes, index)]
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

    def _own_context(self, nodes: list[dict[str, Any]], index: int) -> bool:
        """Name a control by its labels or its table; True if it needs more."""
        node = nodes[index]
        if (
            node["name"]
            or node["role"] not in CONTEXT_ROLES
            or not self._interactive(node)
        ):
            return False
        if node["labels"]:
            node["name"] = ", ".join(node["labels"])
            return False
        if has_state(node["states"], "multi_line") or node["description"]:
            return False  # editors and documents; a description already labels it
        if any(self._text_of(nodes, child) for child in node["children"]):
            return False
        node["context"] = self._table_context(nodes, index)
        return not node["context"]

    @staticmethod
    def _label_texts(nodes: list[dict[str, Any]], need: list[int]) -> set[int]:
        """Texts near the controls that need a context (four levels up)."""
        texts: set[int] = set()
        for index in need[:200]:
            scope: int = index
            for _ in range(4):
                if nodes[scope]["parent"] < 0:
                    break
                scope = nodes[scope]["parent"]
            pending = [scope]
            found = 0
            while pending and found < 400:
                current = pending.pop()
                node = nodes[current]
                if node["role"] in LABEL_ROLES and (node["name"] or node["value"]):
                    texts.add(current)
                    found += 1
                pending.extend(node["children"])
        return texts

    def _layout(
        self, bus_name: str, nodes: list[dict[str, Any]], need: list[int]
    ) -> _Layout:
        """Read the boxes of the controls and the texts near them."""
        texts = self._label_texts(nodes, need)
        wanted = sorted(set(need[:200]) | texts)
        extents: dict[int, tuple[int, int, int, int]] = {}
        if self.atspi is not None and wanted:
            kind = self._coords(bus_name)
            results = self.atspi.many(
                [
                    Request(
                        bus_name,
                        nodes[i]["path"],
                        COMPONENT,
                        "GetExtents",
                        (kind,),
                        "(u)",
                    )
                    for i in wanted
                ]
            )
            for index, result in zip(wanted, results):
                if answered(result) and result[0][2] > 0 and result[0][3] > 0:
                    extents[index] = tuple(result[0])
        controls: list[int] = [0] * len(nodes)
        for position in range(len(nodes) - 1, -1, -1):
            item = nodes[position]
            own = int(item["role"] in CONTEXT_ROLES and self._interactive(item))
            children: list[int] = item["children"]
            controls[position] = own + sum(controls[c] for c in children)
        return _Layout(nodes, texts, extents, controls)

    def _spatial_contexts(
        self, bus_name: str, nodes: list[dict[str, Any]], need: list[int]
    ) -> None:
        """Use the label left of a control (its row) and the text above it (its column)."""
        layout = self._layout(bus_name, nodes, need)
        for index in need:
            node = nodes[index]
            context = layout.context(index)
            if not context and not node["value"]:
                context = self._preceding_text(nodes, index)
            node["context"] = context

    @staticmethod
    def _enclosing_cell(nodes: list[dict[str, Any]], index: int) -> int | None:
        """Return the table cell a control sits in (up to four levels up)."""
        cell: int = index
        for _ in range(4):
            cell = nodes[cell]["parent"]
            if cell < 0:
                return None
            if nodes[cell]["role"] in CELL_ROLES:
                return cell
        return None

    @staticmethod
    def _first_rows(nodes: list[dict[str, Any]], table: int) -> list[int]:
        """Return the first three rows of a table, in order."""
        rows: list[int] = []
        pending = list(nodes[table]["children"])
        while pending and len(rows) < 3:
            current = pending.pop(0)
            if nodes[current]["role"] in ROW_ROLES:
                rows.append(current)
            elif nodes[current]["role"] not in CELL_ROLES:
                pending[0:0] = nodes[current]["children"]
        return rows

    def _column_header(
        self, nodes: list[dict[str, Any]], row: int, column: int
    ) -> str | None:
        """Return the header text of a cell's column; None outside a table."""
        table: int = nodes[row]["parent"]
        for _ in range(3):
            if table < 0 or nodes[table]["role"] in TABLE_ROLES:
                break
            table = nodes[table]["parent"]
        if table < 0:
            return None
        rows = self._first_rows(nodes, table)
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
                return self._text_of(nodes, headers[column])
        return None

    def _table_context(self, nodes: list[dict[str, Any]], index: int) -> str:
        cell = self._enclosing_cell(nodes, index)
        if cell is None:
            return ""
        row: int = nodes[cell]["parent"]
        if row < 0 or nodes[row]["role"] not in ROW_ROLES:
            return ""
        cells = [
            c
            for c in nodes[row]["children"]
            if nodes[c]["role"] in CELL_ROLES | HEADER_ROLES | {"row header"}
        ]
        if cell not in cells:
            return ""
        parts: list[str] = []
        if cells[0] != cell:
            parts.append(self._text_of(nodes, cells[0]))
        header = self._column_header(nodes, row, cells.index(cell))
        if header is not None:
            parts.append(header)
        return SEPARATOR.join(part for part in parts if part)

    def _preceding_text(self, nodes: list[dict[str, Any]], index: int) -> str:
        current = index
        for _ in range(4):
            parent: int = nodes[current]["parent"]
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
