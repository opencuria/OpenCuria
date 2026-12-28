"""Claude Agent SDK transcript mirror backed by encrypted harness rows."""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from functools import partial
from typing import Any

from asgiref.sync import sync_to_async

from apps.harness.repositories.engine_transcripts import HarnessEngineRepository
from common.database_outages import outlast_outage

from .transcript_media import strip_transcript_media

_PROJECT_KEY_PATTERN = re.compile(r"^[A-Za-z0-9-]{1,255}$")
_SESSION_ID_PATTERN = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def is_safe_subpath(value: str) -> bool:
    """Accept the SDK's bounded, relative subagent transcript names."""
    if not value or len(value) > 255 or "\x00" in value:
        return False
    if value.startswith(("/", "\\")) or ":" in value:
        return False
    parts = re.split(r"[\\/]", value)
    return bool(
        parts[0] == "subagents"
        and all(part not in {"", ".", ".."} for part in parts)
        and all(re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", part) for part in parts)
    )


def _entry_rows(entries: object) -> list[dict[str, Any]]:
    """Return SDK transcript entries checked to be a list of JSON objects."""
    if not isinstance(entries, list):
        raise TypeError("Claude session store entries must be a list")
    rows: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise TypeError("Claude session store entries must be objects")
        rows.append(entry)
    return rows


class HarnessClaudeSessionStore:
    """Async SDK ``SessionStore`` adapter isolated to one harness session.

    The adapter binds the SDK's normalized project key for key consistency.
    Transcript rows are partitioned by the owning harness session and external
    session identifier; this repository does not claim project-key storage
    isolation. Session IDs and subpaths are never filesystem paths here.
    """

    def __init__(
        self,
        *,
        session_id: uuid.UUID,
        external_session_id: str | None = None,
        project_key: str = "",
        repository: type[HarnessEngineRepository] | None = None,
    ) -> None:
        self.session_id = uuid.UUID(str(session_id))
        self.external_session_id = (external_session_id or "").strip()
        self.project_key = (project_key or "").strip()
        if self.project_key and not _PROJECT_KEY_PATTERN.fullmatch(self.project_key):
            raise ValueError("Claude session store project_key is invalid")
        self.repository = repository or HarnessEngineRepository

    def bind_project_key(self, project_key: object) -> str:
        """Bind this one-session adapter to the first validated SDK project key."""
        if not isinstance(project_key, str) or not _PROJECT_KEY_PATTERN.fullmatch(
            project_key
        ):
            raise ValueError("Claude session store project_key is invalid")
        if self.project_key and project_key != self.project_key:
            raise ValueError(
                "Claude session store project_key does not match workspace"
            )
        if not self.project_key:
            self.project_key = project_key
        return self.project_key

    def _validate_key(self, key: Mapping[str, Any]) -> tuple[str, str, str]:
        """Validate and normalize an SDK transcript store key."""
        project_key = key.get("project_key")
        external_id = key.get("session_id")
        subpath = key.get("subpath", "")
        if not isinstance(project_key, str) or not _PROJECT_KEY_PATTERN.fullmatch(
            project_key
        ):
            raise ValueError("Claude session store project_key is invalid")
        if not isinstance(external_id, str) or not _SESSION_ID_PATTERN.fullmatch(
            external_id
        ):
            raise ValueError("Claude session store session_id must be a UUID")
        normalized_id = external_id.lower()
        if self.external_session_id and (
            normalized_id != self.external_session_id.lower()
        ):
            raise ValueError("Claude session store session_id does not match harness")
        if not isinstance(subpath, str) or (subpath and not is_safe_subpath(subpath)):
            raise ValueError("Claude session store subpath is invalid")
        self.bind_project_key(project_key)
        return project_key, normalized_id, subpath

    async def append(self, key: Mapping[str, Any], entries: object) -> None:
        """Encrypt and append one SDK batch without blocking the event loop.

        Inline media is replaced by a notice first: images stay in the
        workspace and never reach the encrypted transcript rows.
        """
        _, external_id, subpath = self._validate_key(key)
        rows = _entry_rows(entries)
        self.external_session_id = external_id
        append = sync_to_async(
            self.repository.append_transcript_entries, thread_sensitive=True
        )
        await outlast_outage(
            partial(
                append,
                self.session_id,
                external_session_id=external_id,
                subpath=subpath,
                entries=[strip_transcript_media(row) for row in rows],
            )
        )

    async def load(self, key: Mapping[str, Any]) -> list[dict[str, Any]] | None:
        """Load ordered, decrypted entries or None for a never-written key."""
        _, external_id, subpath = self._validate_key(key)
        read = sync_to_async(
            self.repository.list_transcript_entries, thread_sensitive=True
        )
        entries = await outlast_outage(
            partial(
                read,
                self.session_id,
                external_session_id=external_id,
                subpath=subpath,
            )
        )
        return entries or None

    async def list_subkeys(self, key: Mapping[str, Any]) -> list[str]:
        """List the session's stored agent transcript paths."""
        _, external_id, subpath = self._validate_key(key)
        if subpath:
            raise ValueError("Claude list_subkeys requires a main-session key")
        read = sync_to_async(
            self.repository.list_transcript_subpaths, thread_sensitive=True
        )
        return await outlast_outage(
            partial(read, self.session_id, external_session_id=external_id)
        )

    async def list_sessions(self, project_key: object) -> list[dict[str, Any]]:
        """Return this harness's one external session for SDK continue APIs."""
        if not isinstance(project_key, str) or not _PROJECT_KEY_PATTERN.fullmatch(
            project_key
        ):
            raise ValueError("Claude session store project_key is invalid")
        try:
            self.bind_project_key(project_key)
        except ValueError:
            return []
        record = await sync_to_async(
            self.repository.get_session_engine_record, thread_sensitive=True
        )(self.session_id)
        external_id = str(record.get("external_session_id") or "")
        if not external_id:
            return []
        if not _SESSION_ID_PATTERN.fullmatch(external_id):
            return []
        transcript_mtime = await sync_to_async(
            self.repository.get_transcript_mtime, thread_sensitive=True
        )(self.session_id, external_session_id=external_id)
        if transcript_mtime is None:
            return []
        return [{"session_id": external_id, "mtime": int(transcript_mtime)}]

    async def delete(self, key: Mapping[str, Any]) -> None:
        """Delete just this bound session transcript, cascading main entries."""
        _, external_id, subpath = self._validate_key(key)
        await sync_to_async(self.repository.clear_transcript, thread_sensitive=True)(
            self.session_id,
            external_session_id=external_id,
            subpath=subpath or None,
        )

    async def delete_session(self) -> int:
        """Delete all transcript subpaths belonging to this harness session."""
        return await sync_to_async(
            self.repository.clear_transcript, thread_sensitive=True
        )(self.session_id)
