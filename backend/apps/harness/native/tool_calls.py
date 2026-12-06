"""Tool calls assembled from streamed provider fragments.

Tool fragments are grouped by stream key (OpenCode ``finishAll``
equivalent: every slot with a name is finalized at step end). A usable
``index`` (neither missing, ``None`` nor ``""``) is the stream key verbatim:
numeric Chat/Bedrock indexes stay numeric, Responses ``item_id`` strings stay
strings (never cast to int); ``0``/``False`` are usable keys. Fragments
without a usable index are grouped by their call ``id`` so arguments of two
different call IDs are never concatenated into one string.

``call_id`` stability: the queued id is the real provider id when the first
fragment carries one, otherwise a unique provisional ``call-{step}-{n}`` (or
``call-{step}-{index}`` for indexed slots without an id). When the real id
arrives in a later fragment for the same slot the slot is rebound to it; the
queued provisional id is carried as ``queued_id`` so persistence can rebind
that exact row, and the final call uses the real id.

Final call order preserves provider positions: numeric stream keys (explicit
ordered blocks) sort numerically; all other keys (Responses ``item_id``,
synthetic ``call-{step}-{n}`` and ``{index}#{n}`` split keys) keep first-seen
observed order instead of lexicographic string sorting.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from apps.harness.json_types import is_object
from apps.harness.tools.invocation import PendingToolCall


def parse_arguments(raw: object) -> dict[str, Any]:
    """Parse raw tool arguments (JSON string or dict) into a dict."""
    if is_object(raw):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        return parsed if is_object(parsed) else {}
    return {}


@dataclass
class ToolSlot:
    """The fragments of one tool call accumulated so far."""

    order: int
    call_id: str = ""
    name: str = ""
    arguments: str = ""
    queued_id: str = ""


class ToolCallAssembler:
    """Group the tool-call fragments of one provider step into calls."""

    def __init__(self, step: int) -> None:
        self._step = step
        self._slots: dict[object, ToolSlot] = {}
        self._by_call_id: dict[str, object] = {}
        self._splits: dict[tuple[str, str], object] = {}
        self._next_slot = 0
        self._current: object | None = None

    def add(self, fragment: object) -> ToolSlot | None:
        """Merge one fragment; return its slot when it can be queued now.

        A slot is queued on its *first named fragment* (a nameless slot has no
        tool yet), with the provisional id when no real id is known yet.
        """
        if not is_object(fragment):
            return None
        fragment_id = str(fragment.get("id") or "")
        name = str(fragment.get("name") or "")
        raw_index = fragment.get("index")
        if raw_index is None or raw_index == "":
            key = self._key_without_index(fragment_id, name)
        else:
            key = self._key_for_index(raw_index, fragment_id)
        slot = self._slots.get(key)
        if slot is None:
            slot = self._slots[key] = ToolSlot(order=len(self._slots))
        if fragment_id and not slot.call_id:
            slot.call_id = fragment_id
        if name and not slot.name:
            slot.name = name
        arguments = fragment.get("arguments", "")
        if is_object(arguments):
            arguments = json.dumps(arguments)
        if arguments:
            slot.arguments += str(arguments)
        self._current = key
        if slot.name and not slot.queued_id:
            slot.queued_id = self._provisional_id(key, slot.call_id)
            return slot
        return None

    def calls(self) -> list[PendingToolCall]:
        """Return the named calls in provider order."""
        numeric = sorted(
            key
            for key in self._slots
            if isinstance(key, int) and not isinstance(key, bool)
        )
        numeric_keys = set(numeric)
        observed = [
            key
            for key, _ in sorted(self._slots.items(), key=lambda item: item[1].order)
            if key not in numeric_keys
        ]
        calls: list[PendingToolCall] = []
        for key in [*numeric, *observed]:
            slot = self._slots[key]
            if not slot.name:
                continue
            calls.append(
                PendingToolCall(
                    call_id=slot.call_id
                    or slot.queued_id
                    or self._provisional_id(key, ""),
                    name=slot.name,
                    arguments=parse_arguments(slot.arguments),
                    raw_arguments=slot.arguments,
                    queued_id=slot.queued_id,
                )
            )
        return calls

    def _provisional_id(self, key: object, slot_id: str) -> str:
        """Return the stable queued id of a slot."""
        if slot_id:
            return slot_id
        if isinstance(key, str):
            return key
        return f"call-{self._step}-{key}"

    def _new_key(self) -> str:
        key = f"call-{self._step}-{self._next_slot}"
        self._next_slot += 1
        return key

    def _key_without_index(self, fragment_id: str, name: str) -> object:
        """Key a fragment without stream index by call id or by continuation."""
        if fragment_id:
            # Same id continues its slot, a new id opens a new slot.
            existing = self._by_call_id.get(fragment_id)
            if existing is not None and existing in self._slots:
                return existing
            key = self._new_key()
            self._by_call_id[fragment_id] = key
            return key
        current = None if self._current is None else self._slots.get(self._current)
        if current is None:
            return self._new_key()
        # After a fully identified slot, or for a different tool name, an
        # id-less named fragment opens a fresh slot; anything else continues
        # the active slot so fragmented arguments stay concatenated.
        if name and (current.call_id or (current.name and current.name != name)):
            return self._new_key()
        return self._current

    def _key_for_index(self, raw_index: object, fragment_id: str) -> object:
        """Key an indexed fragment, keeping one slot per call id."""
        if not fragment_id:
            return raw_index
        known = self._by_call_id.get(fragment_id)
        if known is not None and known in self._slots and known != raw_index:
            # The call id already accumulates under a different key.
            return known
        slot = self._slots.get(raw_index)
        if slot is not None and slot.call_id and slot.call_id != fragment_id:
            # The provider reused the stream index for a new call id: split
            # into a side slot instead of concatenating two calls.
            pair = (str(raw_index), fragment_id)
            split = self._splits.get(pair)
            if split is None or split not in self._slots:
                split = f"{raw_index}#{self._next_slot}"
                self._next_slot += 1
                self._splits[pair] = split
                self._by_call_id[fragment_id] = split
            return split
        self._by_call_id[fragment_id] = raw_index
        return raw_index
