"""ORM repository for engine state and opaque transcripts."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, NotRequired, TypedDict, Unpack

from django.db import IntegrityError, transaction
from django.db.models import F, Max
from django.utils import timezone

from apps.harness.json_types import JsonObject, is_object, parse_object
from apps.harness.models.engine_runs import (
    HarnessRun,
    HarnessRunStatus,
    HarnessTranscriptBatch,
)
from apps.harness.models.sessions import (
    HarnessMessage,
    HarnessPart,
    HarnessSession,
    HarnessSessionStatus,
)
from common.utils import decrypt_value, encrypt_value
from common.write_fence import fenced_write, hold_write_fence

_TRANSCRIPT_LOOKUP_BATCH_SIZE = 500
# Limit PostgreSQL's transient SQL buffers for encrypted payloads.
_TRANSCRIPT_INSERT_BATCH_SIZE = 100
_TRANSCRIPT_APPEND_ATTEMPTS = 5
_OPEN_RUN_STATES = (
    HarnessRunStatus.STARTING,
    HarnessRunStatus.RUNNING,
    HarnessRunStatus.CLOSING,
)
_TERMINAL_RUN_STATES = frozenset(
    {
        HarnessRunStatus.COMPLETED.value,
        HarnessRunStatus.INTERRUPTED.value,
        HarnessRunStatus.ERROR.value,
    }
)
_TEXT_PART_TYPES = ("text", "reasoning")


#: Resolves the provider a Codex conversation runs on from its model and
#: engine state (``engines.codex.catalog.codex_provider``).
CodexProviderResolver = Callable[[str, dict[str, Any] | None], str]


@dataclass(frozen=True)
class ExternalBinding:
    """An external engine's session id and state to bind to one owned run."""

    external_session_id: str
    engine_state: dict[str, Any]


@dataclass(frozen=True)
class OwnedCheckpoint:
    """One checkpoint generation an owned run writes for its session."""

    session_id: uuid.UUID
    run_id: uuid.UUID | str
    owner_token: uuid.UUID | str
    external_session_id: str
    subpath: str
    generation: str
    snapshot: JsonObject


class AssistantShell(TypedDict):
    """How an owned attempt's assistant turn looks when it stops."""

    #: Finish reason of the assistant turn (required).
    finish: str
    #: Error text shown on the turn; absent: "".
    error: NotRequired[str]
    #: Final assistant text; absent or None: unchanged.
    assistant_content: NotRequired[str | None]
    #: Engine metadata of the turn; absent or None: unchanged.
    engine_meta: NotRequired[dict[str, Any] | None]


class TurnOutcome(AssistantShell):
    """How an owned attempt ends: run status, assistant turn and session totals."""

    #: Final run status (required).
    status: str
    #: Token totals to add to the session; absent or None: none.
    session_usage: NotRequired[dict[str, int] | None]
    #: Cost to add with session_usage; absent or None: 0.0.
    session_cost: NotRequired[float]
    #: Unflushed text appended to the last part; absent: "".
    tail_remainder: NotRequired[str]
    #: Engine state keys to merge; absent or None: none.
    engine_state_updates: NotRequired[dict[str, Any] | None]


@dataclass(frozen=True)
class _PreparedEntry:
    canonical: str
    digest: str
    stable_uuid: str | None


@dataclass(frozen=True)
class _TranscriptKey:
    session_id: uuid.UUID
    external_id: str
    subpath: str


def _message_updates(shell: AssistantShell, moment: datetime) -> dict[str, object]:
    updates: dict[str, object] = {
        "finish": shell["finish"],
        "error": shell.get("error", ""),
        "completed_at": moment,
    }
    assistant_content = shell.get("assistant_content")
    if assistant_content is not None:
        updates["content"] = assistant_content
    engine_meta = shell.get("engine_meta")
    if engine_meta is not None:
        updates["engine_meta"] = dict(engine_meta)
    return updates


def _close_open_parts(
    message_id: uuid.UUID, moment: datetime, *, completed: bool
) -> None:
    """Complete text parts; tool parts end as errors unless the turn completed."""
    open_parts = HarnessPart.objects.filter(
        message_id=message_id, state__in=("pending", "running")
    )
    if completed:
        open_parts.update(state="completed", updated_at=moment)
        return
    open_parts.exclude(type__in=_TEXT_PART_TYPES).update(
        state="error", updated_at=moment
    )
    open_parts.filter(type__in=_TEXT_PART_TYPES).update(
        state="completed", updated_at=moment
    )


def _session_updates(
    session: HarnessSession, outcome: TurnOutcome, moment: datetime
) -> dict[str, object]:
    updates: dict[str, object] = {
        "status": HarnessSessionStatus.IDLE,
        "last_message_at": moment,
        "updated_at": moment,
    }
    session_usage = outcome.get("session_usage")
    if session_usage is not None:
        tokens = dict(session.tokens or {})
        for name in ("prompt", "completion", "total"):
            tokens[name] = int(tokens.get(name, 0)) + int(session_usage.get(name, 0))
        updates["tokens"] = tokens
        session_cost = outcome.get("session_cost") or 0.0
        updates["cost"] = float(session.cost or 0.0) + float(session_cost)
    engine_state_updates = outcome.get("engine_state_updates")
    if engine_state_updates:
        updates["engine_state"] = {
            **dict(session.engine_state or {}),
            **engine_state_updates,
        }
    return updates


def _append_tail(message_id: uuid.UUID, text: str) -> None:
    top = HarnessPart.objects.filter(message_id=message_id).aggregate(
        top=Max("position")
    )["top"]
    HarnessPart.objects.create(
        message_id=message_id,
        type="text",
        state="completed",
        output=text,
        meta={"step": None, "tail": True},
        position=(top or 0) + 1,
    )


def _entry_object(entry: object) -> JsonObject:
    """Accept only JSON objects as transcript entries."""
    if is_object(entry):
        return entry
    raise ValueError("transcript entry must be an object")


def _prepare_entries(entries: Sequence[object]) -> list[_PreparedEntry]:
    """Canonicalize entries; stable UUIDs become idempotency digests."""
    prepared: list[_PreparedEntry] = []
    for raw in entries:
        entry = _entry_object(raw)
        stable_uuid = entry.get("uuid")
        if stable_uuid is not None and (
            not isinstance(stable_uuid, str) or not stable_uuid.strip()
        ):
            raise ValueError("transcript entry uuid must be a non-empty string")
        canonical = json.dumps(
            entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        digest_source = (
            f"uuid:{stable_uuid}"
            if stable_uuid is not None
            else f"unkeyed:{uuid.uuid4()}"
        )
        digest = hashlib.sha256(digest_source.encode("utf-8")).hexdigest()
        prepared.append(_PreparedEntry(canonical, digest, stable_uuid))
    return prepared


def _lock_transcript_session(key: _TranscriptKey) -> HarnessSession:
    """Serialize writers on the session row and bind its external session id."""
    # The no-op UPDATE holds the row until commit, so concurrent batches of the
    # same session wait; unlike FOR UPDATE it lets others insert its messages.
    updated = HarnessSession.objects.filter(id=key.session_id).update(
        updated_at=F("updated_at")
    )
    if not updated:
        raise HarnessSession.DoesNotExist
    session = HarnessSession.objects.get(id=key.session_id)
    if session.external_session_id and session.external_session_id != key.external_id:
        raise ValueError("Claude session ID changed for this harness session")
    if not session.external_session_id:
        session.external_session_id = key.external_id
        session.save(update_fields=["external_session_id", "updated_at"])
    return session


def _existing_batches(
    key: _TranscriptKey, digests: list[str]
) -> dict[str, HarnessTranscriptBatch]:
    transcript = HarnessTranscriptBatch.objects.filter(
        session_id=key.session_id,
        external_session_id=key.external_id,
        subpath=key.subpath,
    )
    by_digest: dict[str, HarnessTranscriptBatch] = {}
    # Bound lookup parameters; retain the session's write lock.
    for offset in range(0, len(digests), _TRANSCRIPT_LOOKUP_BATCH_SIZE):
        batch = digests[offset : offset + _TRANSCRIPT_LOOKUP_BATCH_SIZE]
        by_digest.update(
            (row.digest, row) for row in transcript.filter(digest__in=batch).order_by()
        )
    return by_digest


def _append_batch(
    session: HarnessSession, key: _TranscriptKey, prepared: list[_PreparedEntry]
) -> list[HarnessTranscriptBatch]:
    """Insert the entries not stored yet, in order, for the locked *session*."""
    top = HarnessTranscriptBatch.objects.filter(
        session_id=session.id, external_session_id=key.external_id, subpath=key.subpath
    ).aggregate(top=Max("position"))["top"]
    position = int(top) + 1 if top is not None else 0
    keyed = list(dict.fromkeys(e.digest for e in prepared if e.stable_uuid is not None))
    by_digest = _existing_batches(key, keyed)
    persisted: list[HarnessTranscriptBatch] = []
    new_rows: list[HarnessTranscriptBatch] = []
    for entry in prepared:
        existing = (
            by_digest.get(entry.digest) if entry.stable_uuid is not None else None
        )
        if existing is not None:
            persisted.append(existing)
            continue
        row = HarnessTranscriptBatch(
            session=session,
            external_session_id=key.external_id,
            subpath=key.subpath,
            digest=entry.digest,
            payload_encrypted=encrypt_value(entry.canonical),
            position=position,
        )
        new_rows.append(row)
        persisted.append(row)
        by_digest[entry.digest] = row
        position += 1
    HarnessTranscriptBatch.objects.bulk_create(
        new_rows, batch_size=_TRANSCRIPT_INSERT_BATCH_SIZE
    )
    return persisted


class HarnessEngineRepository:
    """Persistence boundary for resumable Claude sessions and transcripts."""

    @staticmethod
    def settle_owned_shell(
        run_id: uuid.UUID,
        owner_token: uuid.UUID,
        *,
        now: datetime | None = None,
        **shell: Unpack[AssistantShell],
    ) -> bool:
        """Persist an owner-fenced assistant shell while the run remains unresolved."""
        moment = now or timezone.now()
        with transaction.atomic():
            attempt = (
                HarnessRun.objects.select_for_update()
                .filter(id=run_id, owner_token=owner_token, status__in=_OPEN_RUN_STATES)
                .first()
            )
            if attempt is None:
                return False
            HarnessMessage.objects.filter(id=attempt.assistant_message_id).update(
                **_message_updates(shell, moment)
            )
            _close_open_parts(attempt.assistant_message_id, moment, completed=False)
            return True

    @staticmethod
    def finalize_owned_turn(
        run_id: uuid.UUID,
        owner_token: uuid.UUID,
        *,
        now: datetime | None = None,
        **outcome: Unpack[TurnOutcome],
    ) -> bool:
        """Atomically finish an owned attempt, assistant turn and busy session."""
        status = outcome["status"]
        if status not in _TERMINAL_RUN_STATES:
            raise ValueError("status must be terminal")
        moment = now or timezone.now()
        with transaction.atomic():
            attempt = (
                HarnessRun.objects.select_for_update()
                .filter(id=run_id, owner_token=owner_token, status__in=_OPEN_RUN_STATES)
                .select_related("session")
                .first()
            )
            if attempt is None:
                return False
            changed = HarnessRun.objects.filter(
                id=attempt.id, owner_token=owner_token, status__in=_OPEN_RUN_STATES
            ).update(
                status=status,
                error="Engine run failed." if outcome.get("error") else "",
                heartbeat_at=moment,
                completed_at=moment,
            )
            if not changed:
                return False
            HarnessMessage.objects.filter(id=attempt.assistant_message_id).update(
                **_message_updates(outcome, moment)
            )
            HarnessSession.objects.filter(id=attempt.session_id).update(
                **_session_updates(attempt.session, outcome, moment)
            )
            tail = outcome.get("tail_remainder", "")
            if tail:
                _append_tail(attempt.assistant_message_id, tail)
            _close_open_parts(
                attempt.assistant_message_id,
                moment,
                completed=status == HarnessRunStatus.COMPLETED.value,
            )
            return True

    @staticmethod
    def bind_external_session_if_owner(
        run_id: uuid.UUID,
        owner_token: uuid.UUID,
        session_id: uuid.UUID,
        binding: ExternalBinding,
        *,
        codex_provider: CodexProviderResolver,
    ) -> bool:
        """Persist one external binding while this run still owns writes.

        *codex_provider* resolves the provider a Codex conversation is bound to;
        a binding never changes it. Without a thread, a Codex session begins a new
        one with the next message.
        """
        external_id = (binding.external_session_id or "").strip()
        if len(external_id) > 64:
            raise ValueError("external_session_id must be at most 64 characters")
        with transaction.atomic():
            run = (
                HarnessRun.objects.select_for_update()
                .filter(
                    id=run_id,
                    owner_token=owner_token,
                    status__in=_OPEN_RUN_STATES,
                )
                .first()
            )
            if run is None or run.session_id != session_id:
                return False
            session = HarnessSession.objects.select_for_update().get(id=session_id)
            if session.harness_id != "codex" and (
                not external_id or run.status == HarnessRunStatus.CLOSING.value
            ):
                if not external_id:
                    raise ValueError("external_session_id must be 1..64 characters")
                return False
            current = (session.external_session_id or "").strip()
            # Only Codex forgets its thread (see above); another never replaces it.
            if external_id and current and current != external_id:
                return False
            session.external_session_id = external_id
            previous = dict(session.engine_state or {})
            incoming = dict(binding.engine_state or {})
            if session.harness_id == "codex":
                provider_id = codex_provider(session.model, previous)
                if incoming.get("provider_id", provider_id) != provider_id:
                    raise ValueError("Codex conversation provider cannot be changed")
                incoming["provider_id"] = provider_id
            session.engine_state = {**previous, **incoming}
            session.save(
                update_fields=["external_session_id", "engine_state", "updated_at"]
            )
            HarnessRun.objects.filter(
                id=run_id,
                owner_token=owner_token,
                status__in=_OPEN_RUN_STATES,
            ).update(external_session_id=external_id)
            return True

    @staticmethod
    def append_transcript_entries(
        session_id: uuid.UUID,
        *,
        external_session_id: str,
        subpath: str,
        entries: Sequence[object],
    ) -> list[HarnessTranscriptBatch]:
        """Atomically append an encrypted transcript batch in SDK order.

        Stable UUIDs are idempotency keys; entries without UUIDs remain
        append-only as required by the SDK transcript store contract.
        """
        key = _TranscriptKey(
            session_id, (external_session_id or "").strip(), (subpath or "").strip()
        )
        if not key.external_id or len(key.external_id) > 64:
            raise ValueError("external_session_id must be 1..64 characters")
        if len(key.subpath) > 255:
            raise ValueError("subpath must be at most 255 characters")
        prepared = _prepare_entries(entries)
        if not prepared:
            return []
        for attempt in range(1, _TRANSCRIPT_APPEND_ATTEMPTS + 1):
            try:
                with transaction.atomic():
                    hold_write_fence()
                    return _append_batch(_lock_transcript_session(key), key, prepared)
            except IntegrityError:
                if attempt >= _TRANSCRIPT_APPEND_ATTEMPTS:
                    raise
        raise RuntimeError("Unable to allocate transcript position after retries")

    @staticmethod
    def replace_owned_checkpoint(checkpoint: OwnedCheckpoint) -> None:
        """Atomically replace one encrypted checkpoint under the durable owner.

        Lock order matches owner-fenced binding updates (run before session).
        The owner fence is checked under the run's row lock.
        Deletion, encryption and insertion share a transaction, so any failure
        preserves the previous generation. Domain snapshot validation belongs
        to the engine's store; this boundary validates persistence identifiers.
        A session without a thread stays unbound: only the binding that names the
        generation too makes the checkpoint usable.
        """
        uuid.UUID(str(checkpoint.generation))
        uuid.UUID(str(checkpoint.external_session_id))
        key = _TranscriptKey(
            checkpoint.session_id, checkpoint.external_session_id, checkpoint.subpath
        )
        entry: JsonObject = {
            "uuid": checkpoint.generation,
            "generation": checkpoint.generation,
            "snapshot": checkpoint.snapshot,
        }
        with transaction.atomic():
            live_owner = HarnessRun.objects.filter(
                id=checkpoint.run_id,
                owner_token=checkpoint.owner_token,
                session_id=checkpoint.session_id,
                status__in=_OPEN_RUN_STATES,
            )
            if not live_owner.select_for_update().exists():
                raise RuntimeError("Codex checkpoint ownership superseded")
            session = HarnessSession.objects.select_for_update().get(
                id=checkpoint.session_id
            )
            if session.external_session_id not in ("", checkpoint.external_session_id):
                raise ValueError("Codex checkpoint belongs to another thread")
            # Including one of a thread the session has forgotten since.
            HarnessEngineRepository.clear_transcript(
                checkpoint.session_id, subpath=checkpoint.subpath
            )
            _append_batch(session, key, _prepare_entries([entry]))

    @staticmethod
    def list_transcript_subpaths(
        session_id: uuid.UUID, *, external_session_id: str
    ) -> list[str]:
        """List distinct agent transcript paths for one mirrored SDK session."""
        return list(
            HarnessTranscriptBatch.objects.filter(
                session_id=session_id,
                external_session_id=(external_session_id or "").strip(),
            )
            .exclude(subpath="")
            .order_by("subpath")
            .values_list("subpath", flat=True)
            .distinct()
        )

    @staticmethod
    def get_session_engine_record(session_id: uuid.UUID) -> dict[str, Any]:
        """Return only the internal session identifier and current engine binding."""
        row = (
            HarnessSession.objects.filter(id=session_id)
            .values("id", "external_session_id", "updated_at")
            .first()
        )
        if row is None:
            raise HarnessSession.DoesNotExist
        return row

    @staticmethod
    def get_transcript_mtime(
        session_id: uuid.UUID, *, external_session_id: str
    ) -> int | None:
        """Return the latest real transcript batch write time in milliseconds."""
        latest = HarnessTranscriptBatch.objects.filter(
            session_id=session_id,
            external_session_id=(external_session_id or "").strip(),
        ).aggregate(latest=Max("created_at"))["latest"]
        return int(latest.timestamp() * 1000) if latest is not None else None

    @staticmethod
    def list_transcript_entries(
        session_id: uuid.UUID,
        *,
        external_session_id: str,
        subpath: str = "",
    ) -> list[JsonObject]:
        """Decrypt ordered transcript entries for an authorized session caller."""
        rows = HarnessTranscriptBatch.objects.filter(
            session_id=session_id,
            external_session_id=(external_session_id or "").strip(),
            subpath=(subpath or "").strip(),
        ).order_by("position", "created_at", "id")
        return [parse_object(decrypt_value(row.payload_encrypted)) for row in rows]

    @staticmethod
    @fenced_write()
    def clear_transcript(
        session_id: uuid.UUID,
        *,
        external_session_id: str | None = None,
        subpath: str | None = None,
    ) -> int:
        """Delete transcript rows for an engine session, optionally by path."""
        query = HarnessTranscriptBatch.objects.filter(session_id=session_id)
        if external_session_id is not None:
            query = query.filter(external_session_id=external_session_id)
        if subpath is not None:
            query = query.filter(subpath=subpath)
        count, _ = query.delete()
        return count
