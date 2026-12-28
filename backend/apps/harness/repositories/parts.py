"""Persistence for harness message parts (timeline, tool calls, steps)."""

from __future__ import annotations

import uuid
from typing import NotRequired, TypedDict, Unpack

from django.db.models import (
    Case,
    F,
    TextField,
    Value,
    When,
)
from django.db.models.functions import Concat
from django.utils import timezone

from apps.harness.json_types import JsonObject
from apps.harness.models.sessions import HarnessMessage, HarnessMessageRole, HarnessPart
from apps.harness.part_display import (
    TIMELINE_TEXT_PART_TYPES,
    TimelinePartRow,
    append_part_display,
    build_part_display,
)
from apps.harness.repositories.positions import atomic_with_retries, next_position
from common.write_fence import fenced_write, hold_write_fence

# Keep the reads, allocations and INSERTs of a copy bounded.
FORK_COPY_BATCH_SIZE = 50
# What the title column holds; models write longer descriptions of their calls.
_TITLE_LENGTH = 512


class PartFields(TypedDict):
    """Columns of a new part shell; only ``type`` is required.

    ``create`` applies the defaults.
    """

    #: Part type (required).
    type: str
    #: The id of a part that must not be created twice; absent: a new one.
    id: NotRequired[str | None]
    #: Part state; absent: "pending".
    state: NotRequired[str]
    #: Tool call id; absent: "".
    call_id: NotRequired[str]
    #: Part title, cut to what the column holds; absent: "".
    title: NotRequired[str]
    #: Tool arguments; absent or None: {}.
    input: NotRequired[JsonObject | None]
    #: Tool output text; absent: "".
    output: NotRequired[str]
    #: Part metadata (normalized by prepare_meta); absent: None.
    meta: NotRequired[JsonObject | None]


def _remap_tail(meta: JsonObject, message_id_map: dict[uuid.UUID, uuid.UUID]) -> None:
    """Point ``tail_start_id`` at the copied message, or drop it outside the prefix."""
    tail_raw = str(meta.get("tail_start_id", "") or "").strip()
    if not tail_raw:
        return
    try:
        target = message_id_map.get(uuid.UUID(tail_raw))
    except ValueError:
        target = None
    if target is None:
        meta.pop("tail_start_id", None)
    else:
        meta["tail_start_id"] = str(target)


def _part_copy(
    part: HarnessPart, message_id_map: dict[uuid.UUID, uuid.UUID], position: int
) -> HarnessPart:
    meta = HarnessPartRepository.prepare_meta(part.type, part.meta)
    _remap_tail(meta, message_id_map)
    if part.type == "subtask":
        meta["child_session_id"] = ""
    return HarnessPart(
        message_id=message_id_map[part.message_id],
        position=position,
        type=part.type,
        state=part.state,
        call_id=part.call_id or "",
        title=part.title or "",
        input=dict(part.input or {}),
        output=part.output or "",
        meta=meta,
        display=build_part_display(
            part_type=part.type,
            title=part.title or "",
            call_id=part.call_id or "",
            input_data=part.input or {},
            output=part.output or "",
            meta_data=meta,
        ),
    )


class HarnessPartRepository:
    """Data access for HarnessPart records."""

    model = HarnessPart

    @staticmethod
    def prepare_meta(part_type: str, meta: JsonObject | None) -> JsonObject:
        """Copy *meta*; patch parts never keep full file contents."""
        part_meta = dict(meta or {})
        if part_type == "patch":
            part_meta.pop("old_content", None)
            part_meta.pop("new_content", None)
        return part_meta

    @staticmethod
    def copy_for_messages(message_id_map: dict[uuid.UUID, uuid.UUID]) -> None:
        """Copy ordered parts and regenerate displays for a message prefix.

        The caller owns the destination transaction and message allocation.
        Read and write batches bound temporary part payloads; no part positions
        need querying because each destination message is new.
        """
        source_ids = list(message_id_map)
        pending: list[HarnessPart] = []
        for offset in range(0, len(source_ids), FORK_COPY_BATCH_SIZE):
            parts = (
                HarnessPart.objects.filter(
                    message_id__in=source_ids[offset : offset + FORK_COPY_BATCH_SIZE]
                )
                .order_by(
                    "message__position",
                    "message__created_at",
                    "message_id",
                    "position",
                    "created_at",
                    "id",
                )
                .iterator(chunk_size=FORK_COPY_BATCH_SIZE)
            )
            previous_message_id: uuid.UUID | None = None
            position = 0
            for part in parts:
                if part.message_id != previous_message_id:
                    previous_message_id = part.message_id
                    position = 0
                pending.append(_part_copy(part, message_id_map, position))
                position += 1
                if len(pending) == FORK_COPY_BATCH_SIZE:
                    HarnessPart.objects.bulk_create(
                        pending, batch_size=FORK_COPY_BATCH_SIZE
                    )
                    pending.clear()
        if pending:
            HarnessPart.objects.bulk_create(pending, batch_size=FORK_COPY_BATCH_SIZE)

    @staticmethod
    def _next_part_position(message_id: uuid.UUID) -> int:
        """Return max(position)+1 for *message_id* (0 when empty)."""
        return next_position(HarnessPart.objects.filter(message_id=message_id))

    @staticmethod
    def create(*, message_id: uuid.UUID, **fields: Unpack[PartFields]) -> HarnessPart:
        """Create a streamed part shell for an assistant message.

        ``position`` is allocated as ``max(position)+1`` inside a
        transaction; on unique-constraint races the allocation retries
        so concurrent writers never collide. A part whose ``id`` exists
        already is returned as it is.
        """
        part_id = fields.get("id")
        part_type = fields["type"]
        title = (fields.get("title") or "")[:_TITLE_LENGTH]
        call_id = fields.get("call_id") or ""
        input_data = fields.get("input") or {}
        output = fields.get("output") or ""
        part_meta = HarnessPartRepository.prepare_meta(part_type, fields.get("meta"))

        def insert() -> HarnessPart:
            hold_write_fence()
            if part_id and (stored := HarnessPartRepository.get_by_id(part_id)):
                return stored
            return HarnessPart.objects.create(
                id=uuid.UUID(part_id) if part_id else uuid.uuid4(),
                message_id=message_id,
                type=part_type,
                state=fields.get("state", "pending"),
                call_id=call_id,
                title=title,
                input=dict(input_data),
                output=output,
                meta=part_meta,
                display=build_part_display(
                    part_type=part_type,
                    title=title,
                    call_id=call_id,
                    input_data=input_data,
                    output=output,
                    meta_data=part_meta,
                ),
                position=HarnessPartRepository._next_part_position(message_id),
            )

        return atomic_with_retries(insert)

    @staticmethod
    def timeline_rows(
        session_id: uuid.UUID, positions: tuple[int, int] | None = None
    ) -> list[TimelinePartRow]:
        """Lightweight timeline parts of a session or of a message range.

        *positions* is an inclusive ``(first, last)`` message-position range.
        Large tool/patch/agent/reasoning bodies are never read; text output is
        projected conditionally in the same query.
        """
        query = HarnessPart.objects.filter(message__session_id=session_id)
        if positions is not None:
            query = query.filter(
                message__position__gte=positions[0],
                message__position__lte=positions[1],
            )
        rows = (
            query.annotate(
                message_position=F("message__position"),
                timeline_output=Case(
                    When(type__in=TIMELINE_TEXT_PART_TYPES, then=F("output")),
                    default=Value(""),
                    output_field=TextField(),
                ),
            )
            .values(
                "id",
                "message_id",
                "type",
                "state",
                "call_id",
                "title",
                "position",
                "display",
                "message_position",
                "timeline_output",
            )
            .order_by(
                "message__position",
                "message__created_at",
                "message__id",
                "position",
                "created_at",
                "id",
            )
        )
        return [TimelinePartRow(**row) for row in rows]

    @staticmethod
    def get_for_session(
        session_id: uuid.UUID, part_id: uuid.UUID
    ) -> HarnessPart | None:
        """Fetch a full part only when it belongs to the requested session."""
        part = HarnessPart.objects.filter(
            id=part_id, message__session_id=session_id
        ).first()
        if part is not None:
            part.message_position = (
                HarnessMessage.objects.filter(id=part.message_id)
                .values_list("position", flat=True)
                .first()
                or 0
            )
        return part

    @staticmethod
    def get_by_id(part_id: uuid.UUID | str) -> HarnessPart | None:
        """Fetch a single part by ID."""
        return HarnessPart.objects.filter(id=part_id).first()

    @staticmethod
    def get_position(part_id: uuid.UUID | str) -> int | None:
        """Return the immutable timeline position of a part (None when missing)."""
        return (
            HarnessPart.objects.filter(id=part_id)
            .values_list("position", flat=True)
            .first()
        )

    @staticmethod
    def find_by_call_id(
        message_id: uuid.UUID,
        call_id: str,
        *,
        part_type: str | None = None,
        part_id: uuid.UUID | str | None = None,
    ) -> HarnessPart | None:
        """Return the part of *message_id* bound to *call_id*.

        *part_type* and *part_id* narrow the match to one part type or row.
        """
        query = HarnessPart.objects.filter(message_id=message_id, call_id=call_id)
        if part_type is not None:
            query = query.filter(type=part_type)
        if part_id is not None:
            query = query.filter(id=part_id)
        return query.first()

    @staticmethod
    def get_latest_for_message(
        message_id: uuid.UUID, *, part_type: str
    ) -> HarnessPart | None:
        """Return the newest *part_type* part of one message."""
        return (
            HarnessPart.objects.filter(message_id=message_id, type=part_type)
            .order_by("-position", "-created_at", "-id")
            .first()
        )

    @staticmethod
    def get_latest_completed_compaction(
        session_id: uuid.UUID,
        *,
        exclude_message_ids: set[uuid.UUID],
    ) -> HarnessPart | None:
        """Read the last checkpoint without loading unrelated history payloads.

        A compaction without a summary is an engine's own (Codex): it replaces
        no message.
        """
        return (
            HarnessPart.objects.filter(
                message__session_id=session_id,
                message__role=HarnessMessageRole.ASSISTANT,
                type="compaction",
                state="completed",
            )
            .exclude(message_id__in=exclude_message_ids)
            .exclude(output="")
            .annotate(message_position=F("message__position"))
            .only("message_id", "output", "meta")
            .order_by(
                "-message__position",
                "-message__created_at",
                "-message__id",
                "-position",
                "-created_at",
                "-id",
            )
            .first()
        )

    @staticmethod
    def list_for_messages(message_ids: list[uuid.UUID]) -> list[HarnessPart]:
        """Return all parts of any of *message_ids*."""
        return list(HarnessPart.objects.filter(message_id__in=message_ids))

    @staticmethod
    def history_parts_by_message(
        message_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, list[HarnessPart]]:
        """Read ordered replay parts, including empty groups, for a message batch."""
        grouped: dict[uuid.UUID, list[HarnessPart]] = {
            message_id: [] for message_id in message_ids
        }
        parts = (
            HarnessPart.objects.filter(
                message_id__in=message_ids, type__in=("text", "steer", "tool")
            )
            .only(
                "message_id",
                "type",
                "state",
                "call_id",
                "title",
                "input",
                "output",
                "meta",
            )
            .order_by("message_id", "position", "created_at", "id")
        )
        for part in parts:
            grouped[part.message_id].append(part)
        return grouped

    @staticmethod
    def list_open_for_message(
        message_id: uuid.UUID, *, types: tuple[str, ...] | None = None
    ) -> list[HarnessPart]:
        """Return pending/running parts of one message, optionally by type."""
        query = HarnessPart.objects.filter(
            message_id=message_id, state__in=("pending", "running")
        )
        if types is not None:
            query = query.filter(type__in=types)
        return list(query)

    @staticmethod
    @fenced_write()
    def rebind_call_id(
        part: HarnessPart, call_id: str, *, meta: JsonObject | None = None
    ) -> HarnessPart:
        """Bind *part* to the engine's real *call_id* (optionally new ``meta``)."""
        part.call_id = call_id
        fields = ["call_id", "updated_at"]
        if meta is not None:
            part.meta = meta
            fields = ["call_id", "meta", "updated_at"]
        part.save(update_fields=fields)
        return part

    @staticmethod
    @fenced_write()
    def set_input(part: HarnessPart, input_data: JsonObject) -> HarnessPart:
        """Replace a part input payload and refresh its lightweight display."""
        part.input = dict(input_data or {})
        part.display = build_part_display(
            part_type=part.type,
            title=part.title,
            call_id=part.call_id,
            input_data=part.input,
            output=part.output,
            meta_data=part.meta,
        )
        part.save(update_fields=["input", "display", "updated_at"])
        return part

    @staticmethod
    @fenced_write()
    def append_output_by_id(part_id: uuid.UUID | str, delta: str) -> None:
        """Append a stream delta without loading the growing output column."""
        delta = delta or ""
        if not delta:
            return
        row = (
            HarnessPart.objects.filter(id=part_id)
            .values_list("display", "type")
            .first()
        )
        if row is None:
            return
        display, part_type = row
        next_display = append_part_display(display, part_type=part_type, delta=delta)
        HarnessPart.objects.filter(id=part_id).update(
            output=Concat(F("output"), Value(delta), output_field=TextField()),
            display=next_display,
            updated_at=timezone.now(),
        )

    @staticmethod
    @fenced_write()
    def append_output(part: HarnessPart, delta: str) -> HarnessPart:
        """Append a text/reasoning delta and its display, or change nothing."""
        shown = (part.output, part.display)
        part.output = f"{part.output or ''}{delta or ''}"
        # Reasoning summaries depend only on the final line. Advance that
        # bounded projection from the delta instead of scanning the full body
        # for every token (stream persistence itself remains append-only).
        part.display = append_part_display(
            part.display, part_type=part.type, delta=delta or ""
        )
        try:
            part.save(update_fields=["output", "display", "updated_at"])
        except BaseException:
            part.output, part.display = shown
            raise
        return part

    @staticmethod
    @fenced_write()
    def mark_state(
        part: HarnessPart,
        state: str,
        *,
        title: str | None = None,
        output: str | None = None,
        meta: JsonObject | None = None,
    ) -> HarnessPart:
        """Transition a part to *state* with optional field updates."""
        part.state = state
        fields = ["state", "updated_at"]
        if title is not None:
            part.title = title[:_TITLE_LENGTH]
            fields.append("title")
        if output is not None:
            part.output = output
            fields.append("output")
        if meta is not None:
            merged = dict(part.meta or {})
            merged.update(meta)
            if part.type == "patch":
                merged.pop("old_content", None)
                merged.pop("new_content", None)
            part.meta = merged
            fields.append("meta")
        if part.type == "patch":
            part.meta = dict(part.meta or {})
            part.meta.pop("old_content", None)
            part.meta.pop("new_content", None)
            if "meta" not in fields:
                fields.append("meta")
        part.display = build_part_display(
            part_type=part.type,
            title=part.title,
            call_id=part.call_id,
            input_data=part.input,
            output=part.output,
            meta_data=part.meta,
        )
        fields.append("display")
        part.save(update_fields=fields)
        return part
