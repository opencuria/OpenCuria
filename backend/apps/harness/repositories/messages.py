"""Persistence for harness messages, including forks and paged history."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import NotRequired, TypedDict, Unpack

from django.db import transaction
from django.db.models import (
    Case,
    F,
    Max,
    Prefetch,
    Q,
    Subquery,
    TextField,
    Value,
    When,
)
from django.db.models.functions import Coalesce, Concat
from django.utils import timezone

from apps.harness.json_types import JsonObject
from apps.harness.models.sessions import (
    HarnessMessage,
    HarnessMessageRole,
    HarnessPart,
    HarnessSession,
)
from apps.harness.part_display import TIMELINE_TEXT_PART_TYPES, TimelineMessageRow
from apps.harness.providers.base import Usage
from apps.harness.repositories.parts import FORK_COPY_BATCH_SIZE, HarnessPartRepository
from apps.harness.repositories.positions import atomic_with_retries, next_position
from common.write_fence import fenced_write, hold_write_fence


class MessageFields(TypedDict):
    """Optional columns of a new message shell; defaults are applied in ``create``."""

    #: Message text; absent or None: "".
    content: NotRequired[str]
    #: Model that answers; absent: "".
    model: NotRequired[str]
    #: Reasoning effort of the turn; absent: "".
    reasoning_effort: NotRequired[str]
    #: Provider of the model; absent: "".
    provider: NotRequired[str]
    #: Skills selected for the message; absent or None: [].
    skill_ids: NotRequired[list[str] | None]
    #: Ids under which the messages this one stands for were sent; absent: [].
    client_message_ids: NotRequired[list[str]]
    #: Instructions of those skills; absent: "".
    skill_context: NotRequired[str]
    #: Engine id; absent or "": "native".
    harness_id: NotRequired[str]
    #: Engine metadata; absent or None: {}.
    engine_meta: NotRequired[JsonObject | None]


def _ordered_messages(session_id: uuid.UUID) -> list[HarnessMessage]:
    return list(
        HarnessMessage.objects.filter(session_id=session_id).order_by(
            "position", "created_at", "id"
        )
    )


def _prefix(
    ordered: list[HarnessMessage], cutoff_message_id: uuid.UUID | None
) -> list[HarnessMessage]:
    """Cut *ordered* after the cutoff message; reject foreign cutoffs."""
    if cutoff_message_id is None:
        return ordered
    for index, row in enumerate(ordered):
        if row.id == cutoff_message_id:
            return ordered[: index + 1]
    raise ValueError(f"Message '{cutoff_message_id}' not in session")


def _message_copy(
    src: HarnessMessage, new_id: uuid.UUID, session_id: uuid.UUID, position: int
) -> HarnessMessage:
    return HarnessMessage(
        id=new_id,
        session_id=session_id,
        position=position,
        role=src.role,
        content=src.content or "",
        model=src.model or "",
        reasoning_effort=src.reasoning_effort or "",
        provider=src.provider or "",
        skill_ids=list(src.skill_ids or []),
        skill_context=src.skill_context or "",
        harness_id=src.harness_id or "native",
        engine_meta=dict(src.engine_meta or {}),
        cost=float(src.cost or 0.0),
        tokens=dict(src.tokens or {}),
        finish=src.finish or "",
        error=src.error or "",
        retry_at=src.retry_at,
        notice_dismissed_at=src.notice_dismissed_at,
        completed_at=src.completed_at,
    )


class HarnessMessageRepository:
    """Data access for HarnessMessage records."""

    model = HarnessMessage

    @staticmethod
    def _touch_last_message_at(
        session_id: uuid.UUID,
        when: datetime | None = None,
    ) -> None:
        """Record on the session that a completed user or assistant message landed."""
        HarnessSession.objects.filter(id=session_id).update(
            last_message_at=when or timezone.now()
        )

    @staticmethod
    def _next_message_position(session_id: uuid.UUID) -> int:
        """Return max(position)+1 for *session_id* (0 when empty)."""
        return next_position(HarnessMessage.objects.filter(session_id=session_id))

    @staticmethod
    @fenced_write()
    def create(
        *, session_id: uuid.UUID, role: str, **fields: Unpack[MessageFields]
    ) -> HarnessMessage:
        """Create a user or assistant message shell.

        ``position`` is allocated as ``max(position)+1`` inside a
        transaction; on unique-constraint races the allocation retries
        so concurrent writers never collide.
        """

        def insert() -> HarnessMessage:
            return HarnessMessage.objects.create(
                session_id=session_id,
                role=role,
                content=fields.get("content") or "",
                model=fields.get("model") or "",
                reasoning_effort=fields.get("reasoning_effort") or "",
                provider=fields.get("provider") or "",
                skill_ids=list(fields.get("skill_ids") or []),
                skill_context=fields.get("skill_context") or "",
                client_message_ids=list(fields.get("client_message_ids") or []),
                harness_id=(fields.get("harness_id") or "native").strip(),
                engine_meta=dict(fields.get("engine_meta") or {}),
                position=HarnessMessageRepository._next_message_position(session_id),
            )

        message = atomic_with_retries(insert)
        if role == HarnessMessageRole.USER.value:
            HarnessMessageRepository._touch_last_message_at(
                session_id, when=message.created_at
            )
        return message

    @staticmethod
    def list_for_session(session_id: uuid.UUID) -> list[HarnessMessage]:
        """Return all messages of a session in timeline order."""
        return list(
            HarnessMessage.objects.filter(session_id=session_id).order_by(
                "position", "created_at", "id"
            )
        )

    @staticmethod
    def list_for_history(
        session_id: uuid.UUID,
        *,
        from_position: int = 0,
        from_message_id: uuid.UUID | None = None,
        exclude_message_ids: set[uuid.UUID],
    ) -> list[HarnessMessage]:
        """Read replay headers and user text from the retained message suffix.

        The caller chooses the fallback. Resolve only session-scoped, eligible
        anchors in the body query, without loading the discarded prefix.
        """
        query = HarnessMessage.objects.filter(session_id=session_id).exclude(
            id__in=exclude_message_ids
        )
        start: int | Coalesce = from_position
        if from_message_id is not None:
            anchor = query.filter(id=from_message_id).order_by().values("position")[:1]
            start = Coalesce(Subquery(anchor), Value(from_position))
        return list(
            query.filter(position__gte=start)
            .annotate(
                history_content=Case(
                    When(role=HarnessMessageRole.USER, then=F("content")),
                    default=Value(""),
                    output_field=TextField(),
                )
            )
            .only("id", "role", "skill_context")
            .order_by("position", "created_at", "id")
        )

    @staticmethod
    def timeline_window(
        session_id: uuid.UUID,
        *,
        limit: int | None = None,
        before: int | None = None,
        since: int | None = None,
    ) -> tuple[list[TimelineMessageRow], int]:
        """Timeline rows in order, plus how many older messages exist.

        *since* (inclusive) and *before* (exclusive) bound the message
        position; *limit* keeps the newest rows of that range.
        """
        query = HarnessMessage.objects.filter(session_id=session_id)
        if since is not None:
            query = query.filter(position__gte=since)
        if before is not None:
            query = query.filter(position__lt=before)
        query = query.annotate(
            timeline_content=Case(
                When(role=HarnessMessageRole.USER, then=F("content")),
                default=Value(""),
                output_field=TextField(),
            )
        ).values(
            "id",
            "session_id",
            "role",
            "model",
            "reasoning_effort",
            "cost",
            "tokens",
            "finish",
            "error",
            "retry_at",
            "skill_ids",
            "client_message_ids",
            "harness_id",
            "notice_dismissed_at",
            "position",
            "created_at",
            "completed_at",
            "timeline_content",
        )
        if limit is None:
            rows = list(query.order_by("position", "created_at", "id"))
        else:
            rows = list(query.order_by("-position", "-created_at", "-id")[:limit])
            rows.reverse()
        older = HarnessMessage.objects.filter(session_id=session_id)
        if rows:
            older = older.filter(position__lt=rows[0]["position"])
        elif before is not None:
            older = older.filter(position__lt=before)
        elif since is not None:
            older = older.filter(position__lt=since)
        return [TimelineMessageRow(**row) for row in rows], older.count()

    @staticmethod
    def get_by_id(message_id: uuid.UUID) -> HarnessMessage | None:
        """Fetch a single message by ID."""
        return HarnessMessage.objects.filter(id=message_id).first()

    @staticmethod
    def get_required(message_id: uuid.UUID) -> HarnessMessage:
        """Fetch a fresh copy of a message that must exist.

        Raises:
            HarnessMessage.DoesNotExist: When the row is gone.
        """
        return HarnessMessage.objects.get(id=message_id)

    @staticmethod
    def refresh(message: HarnessMessage) -> HarnessMessage:
        """Reload *message* in place from the database."""
        message.refresh_from_db()
        return message

    @staticmethod
    def count_for_session(session_id: uuid.UUID, *, role: str | None = None) -> int:
        """Return how many messages, or *role* messages, *session_id* holds."""
        rows = HarnessMessage.objects.filter(session_id=session_id)
        return (rows.filter(role=role) if role else rows).count()

    @staticmethod
    def get_latest_assistant(
        session_id: uuid.UUID, *, exclude_id: uuid.UUID
    ) -> HarnessMessage | None:
        """Return the newest assistant message of a session except *exclude_id*."""
        return (
            HarnessMessage.objects.filter(
                session_id=session_id,
                role=HarnessMessageRole.ASSISTANT,
            )
            .exclude(id=exclude_id)
            .order_by("-position", "-created_at", "-id")
            .first()
        )

    @staticmethod
    def list_for_summary(
        session_id: uuid.UUID, assistant_id: uuid.UUID
    ) -> list[HarnessMessage]:
        """Load summary fields through a session-scoped assistant anchor.

        Missing, foreign or user anchors yield no rows. Assistant text is read
        exclusively from the ordered parts.
        """
        anchor = (
            HarnessMessage.objects.filter(
                id=assistant_id,
                session_id=session_id,
                role=HarnessMessageRole.ASSISTANT,
            )
            .order_by()
            .values("position")[:1]
        )
        parts = (
            HarnessPart.objects.annotate(
                summary_text=Case(
                    When(type__in=TIMELINE_TEXT_PART_TYPES, then=F("output")),
                    default=Value(""),
                    output_field=TextField(),
                ),
            )
            .only(
                "message_id", "type", "state", "call_id", "title", "display", "position"
            )
            .order_by("position", "created_at", "id")
        )
        return list(
            HarnessMessage.objects.filter(
                session_id=session_id, position__lte=Subquery(anchor)
            )
            .annotate(
                summary_content=Case(
                    When(role=HarnessMessageRole.USER, then=F("content")),
                    default=Value(""),
                    output_field=TextField(),
                )
            )
            .only("id", "role")
            .prefetch_related(
                Prefetch("parts", queryset=parts, to_attr="summary_parts")
            )
            .order_by("position", "created_at", "id")
        )

    @staticmethod
    def discard_edit_run(
        session_id: uuid.UUID,
        *,
        message_ids: list[uuid.UUID],
        last_message_at: datetime,
        updated_at: datetime,
    ) -> None:
        """Remove provisional edit shells when their run was not admitted."""
        with transaction.atomic():
            hold_write_fence()
            HarnessMessage.objects.filter(
                session_id=session_id, id__in=message_ids
            ).delete()
            HarnessSession.objects.filter(id=session_id).update(
                last_message_at=last_message_at, updated_at=updated_at
            )

    @staticmethod
    def copy_prefix(
        src_session_id: uuid.UUID,
        dst_session_id: uuid.UUID,
        cutoff_message_id: uuid.UUID | None,
    ) -> dict[uuid.UUID, uuid.UUID]:
        """Copy a message prefix to *dst_session_id*.

        Include the cutoff message; omit it to copy the full history.
        Unknown or foreign cutoffs are rejected.
        New UUIDs are generated; parts are copied in bounded batches with
        ``meta.tail_start_id`` remapped via the id map (dropped when outside
        the prefix) and subtask ``child_session_id`` cleared. Positions are
        reallocated sequentially to preserve chronological order. Destination
        writes are atomic and concurrent copies serialize on its session row.
        Returns the message ID map.
        """
        ordered = _prefix(_ordered_messages(src_session_id), cutoff_message_id)
        if not ordered:
            return {}
        id_map = {src.id: uuid.uuid4() for src in ordered}

        def copy() -> None:
            # Serialize copies without blocking appenders' FK checks.
            HarnessSession.objects.select_for_update(no_key=True).only("id").get(
                id=dst_session_id
            )
            start = HarnessMessageRepository._next_message_position(dst_session_id)
            last_user_at: datetime | None = None
            for offset in range(0, len(ordered), FORK_COPY_BATCH_SIZE):
                batch = [
                    _message_copy(
                        src, id_map[src.id], dst_session_id, start + offset + i
                    )
                    for i, src in enumerate(
                        ordered[offset : offset + FORK_COPY_BATCH_SIZE]
                    )
                ]
                HarnessMessage.objects.bulk_create(
                    batch, batch_size=FORK_COPY_BATCH_SIZE
                )
                last_user_at = next(
                    (
                        message.created_at
                        for message in reversed(batch)
                        if message.role == HarnessMessageRole.USER.value
                    ),
                    last_user_at,
                )
            HarnessPartRepository.copy_for_messages(id_map)
            if last_user_at is not None:
                HarnessMessageRepository._touch_last_message_at(
                    dst_session_id, when=last_user_at
                )

        # A concurrent ordinary message append can win a position race. Retry
        # the entire transaction, never a partially copied prefix.
        atomic_with_retries(copy)
        return id_map

    @staticmethod
    def latest_assistant_completed_at_by_session(
        session_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, datetime]:
        """Return the latest completed assistant message timestamp per session."""
        if not session_ids:
            return {}
        rows = (
            HarnessMessage.objects.filter(
                session_id__in=session_ids,
                role=HarnessMessageRole.ASSISTANT,
                completed_at__isnull=False,
            )
            .values("session_id")
            .annotate(latest=Max("completed_at"))
        )
        return {row["session_id"]: row["latest"] for row in rows}

    @staticmethod
    def append_content(
        message: HarnessMessage,
        delta: str,
        *,
        text_part_id: uuid.UUID | str | None = None,
    ) -> HarnessMessage:
        """Append text, committing its stream part and message together when given.

        Text deltas do not change the part's display, so mirroring them needs
        only two writes and one commit, without loading either part column.
        """
        previous_content = message.content
        try:
            with transaction.atomic():
                hold_write_fence()
                # Match turn finalization's message -> part row-lock order.
                message.content = f"{previous_content or ''}{delta or ''}"
                message.save(update_fields=["content"])
                if text_part_id is not None:
                    HarnessPart.objects.filter(
                        id=text_part_id, message_id=message.id, type="text"
                    ).update(
                        output=Concat(
                            F("output"), Value(delta or ""), output_field=TextField()
                        ),
                        updated_at=timezone.now(),
                    )
        except Exception:
            if text_part_id is not None:
                message.content = previous_content
            raise
        return message

    @staticmethod
    @fenced_write()
    def add_usage(
        message: HarnessMessage,
        *,
        cost: float = 0.0,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
    ) -> HarnessMessage:
        """Accumulate cost/tokens counters on a message."""
        tokens = dict(message.tokens or {})
        tokens["prompt"] = int(tokens.get("prompt", 0)) + prompt_tokens
        tokens["completion"] = int(tokens.get("completion", 0)) + (completion_tokens)
        tokens["total"] = int(tokens.get("total", 0)) + total_tokens
        message.tokens = tokens
        message.cost = float(message.cost or 0.0) + float(cost or 0.0)
        message.save(update_fields=["tokens", "cost"])
        return message

    @staticmethod
    def finish_step(
        message: HarnessMessage,
        *,
        usage: Usage,
        open_part_ids: list[str],
        meta: JsonObject,
        part_id: str | None = None,
    ) -> HarnessPart:
        """Count a step's usage, complete its parts and add its step-finish part.

        All of it is stored or nothing, and only once for each *part_id*.
        """
        counted = (message.tokens, message.cost)
        try:
            with fenced_write(), transaction.atomic():
                if part_id and (stored := HarnessPartRepository.get_by_id(part_id)):
                    message.refresh_from_db(fields=["tokens", "cost"])
                    return stored
                HarnessMessageRepository.add_usage(
                    message,
                    cost=usage.cost,
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    total_tokens=usage.total_tokens,
                )
                for open_id in open_part_ids:
                    if (part := HarnessPartRepository.get_by_id(open_id)) is not None:
                        HarnessPartRepository.mark_state(part, "completed")
                return HarnessPartRepository.create(
                    message_id=message.id,
                    type="step-finish",
                    id=part_id,
                    state="completed",
                    meta=meta,
                )
        except BaseException:
            message.tokens, message.cost = counted
            raise

    @staticmethod
    @fenced_write()
    def complete(
        message: HarnessMessage,
        *,
        finish: str = "",
        error: str = "",
    ) -> HarnessMessage:
        """Mark a message completed (finish reason or abort/error)."""
        message.finish = finish or message.finish
        message.error = error or ""
        message.completed_at = timezone.now()
        message.save(update_fields=["finish", "error", "completed_at"])
        HarnessMessageRepository._touch_last_message_at(
            message.session_id, when=message.completed_at
        )
        return message

    @staticmethod
    def dismiss_notice(message: HarnessMessage) -> HarnessMessage:
        """Mark the stopped/failed notice of *message* as dismissed."""
        message.notice_dismissed_at = timezone.now()
        message.save(update_fields=["notice_dismissed_at"])
        return message

    @staticmethod
    @fenced_write()
    def dismiss_prior_notices(
        session_id: uuid.UUID,
        *,
        exclude_ids: list[uuid.UUID] | None = None,
    ) -> int:
        """Dismiss stopped/failed notices of earlier messages in *session_id*.

        Targets assistant messages with an error payload
        (``error`` set or ``finish`` in ``aborted``/``error``) that are
        not dismissed yet. Returns the number of updated rows.
        """
        queryset = HarnessMessage.objects.filter(
            Q(session_id=session_id)
            & Q(role=HarnessMessageRole.ASSISTANT)
            & Q(notice_dismissed_at__isnull=True)
            & (~Q(error="") | Q(finish__in=("aborted", "error")))
        )
        if exclude_ids:
            queryset = queryset.exclude(id__in=list(exclude_ids))
        return queryset.update(notice_dismissed_at=timezone.now())
