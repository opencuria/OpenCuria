"""Claude CLI installation, managed session directories and transcript restore."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import uuid
from collections.abc import Sequence
from typing import Any

from claude_agent_sdk import __version__ as sdk_version
from claude_agent_sdk import project_key_for_directory
from claude_agent_sdk.types import SessionKey, SessionStore

from apps.harness.access.guest import GuestPlatform, guest_of
from apps.harness.engines.catalog import (
    CLAUDE_AGENT_SDK_VERSION,
    CLAUDE_CODE_CLI_VERSION,
)

from .engine_base import ClaudeEngineBase
from .errors import ClaudeTranscriptError
from .runtime_state import (
    MAX_RESTORED_TRANSCRIPT_BYTES,
)
from .sdk_internals import sanitize_project_path
from .session_store import is_safe_subpath
from .transcript import Entry, json_line, without_deferral


def claude_project_key(cwd: str, guest: GuestPlatform) -> str:
    r"""Return the project key the guest's Claude CLI derives from its cwd.

    The CLI keys transcripts by its own realpath cwd. On Linux that is the
    POSIX cwd, resolved like the SDK does. A native Windows CLI runs in
    ``C:\workspace`` (``C--workspace``); the host cannot resolve that path,
    so the SDK's sanitizer is applied to the NFC-normalized native spelling.
    """
    native = guest.to_native_path(cwd)
    if native == cwd:
        return project_key_for_directory(cwd)
    return sanitize_project_path(unicodedata.normalize("NFC", native))


def _implements(store: SessionStore, method: str) -> bool:
    """Return whether *store* overrides *method* of the SDK protocol.

    The protocol's own optional methods raise ``NotImplementedError``.
    """
    if getattr(store, method, None) is None:
        return False
    return getattr(type(store), method, None) is not getattr(SessionStore, method, None)


class ClaudeSessionFiles(ClaudeEngineBase):
    """CLI installation and transcript restore for :class:`ClaudeEngine`."""

    @staticmethod
    def _bounded_session_dir(session_id: str) -> str:
        """Return a deterministic, traversal-safe state directory component."""
        candidate = (session_id or "").strip()
        if not candidate:
            raise ValueError("Claude engine requires a harness session id")
        try:
            return str(uuid.UUID(candidate))
        except ValueError:
            digest = hashlib.sha256(candidate.encode("utf-8")).hexdigest()[:12]
            slug = re.sub(r"[^A-Za-z0-9_-]", "-", candidate).strip("-")[:40]
            return f"{slug or 'session'}-{digest}"

    @staticmethod
    def _sdk_version() -> str:
        """Return the installed SDK version, rejecting a mismatched runtime."""
        if sdk_version != CLAUDE_AGENT_SDK_VERSION:
            raise RuntimeError(
                "Claude SDK version mismatch: "
                f"expected {CLAUDE_AGENT_SDK_VERSION}, got {sdk_version}"
            )
        return sdk_version

    async def _ensure_cli(self) -> str:
        """Provision the pinned Claude executable through the runner boundary."""
        try:
            workspace_id = uuid.UUID(str(self.accessor.workspace_id))
        except (ValueError, AttributeError):
            raise RuntimeError(
                "Claude runtime provisioning requires a workspace UUID"
            ) from None
        result = await self._provision_cli(workspace_id)
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise RuntimeError("Claude Code runtime provisioning failed")
        path = str(result.get("path") or "")
        expected = guest_of(self.accessor).artifact_executable(
            f"/opt/opencuria/runtimes/claude-agent/{CLAUDE_CODE_CLI_VERSION}", "claude"
        )
        if path != expected:
            raise RuntimeError("Runner returned an invalid Claude Code runtime path")
        return path

    async def _provision_cli(self, workspace_id: uuid.UUID) -> object:
        """Ask the injected ensurer, else the accessor, for the CLI artifact."""
        if self._artifact_ensurer is not None:
            return await self._artifact_ensurer(
                workspace_id, "claude-agent", CLAUDE_CODE_CLI_VERSION
            )
        ensure = getattr(self.accessor, "ensure_runtime_artifact", None)
        if ensure is None:
            raise RuntimeError("Workspace accessor cannot provision Claude Code")
        provisioned: object = await ensure("claude-agent", CLAUDE_CODE_CLI_VERSION)
        return provisioned

    async def _restore_transcript(self, *, external_id: str, config_dir: str) -> None:
        """Restore the authoritative mirror; never reuse missing local state."""
        if not external_id:
            return
        store = self.session_store
        if store is None:
            raise ClaudeTranscriptError("is missing")
        project_key = self._project_key
        if not re.fullmatch(r"[A-Za-z0-9-]{1,255}", project_key):
            raise ValueError("Claude SDK produced an unsafe project key")
        key: SessionKey = {"project_key": project_key, "session_id": external_id}
        entries = await store.load(key)
        if entries is None or entries == []:
            raise ClaudeTranscriptError("is missing")
        rows: Sequence[Entry] = _store_entries(entries, "transcript entries")
        self._begun_entries = len(rows)
        if self._resumed is None:
            rows = without_deferral(rows)
        transcript = self._jsonl_bytes(rows)
        project_dir = f"{config_dir}/projects/{project_key}"
        await self._runtime_state.ensure_managed_dir(project_dir)
        await self._runtime_state.write_managed_file(
            f"{project_dir}/{external_id}.jsonl", transcript
        )
        total = len(transcript)
        for subpath in await self._subpaths(store, key):
            total = await self._restore_subagent(
                store,
                {**key, "subpath": subpath},
                f"{project_dir}/{external_id}",
                total,
            )
        self._transcript_grew(total)

    @staticmethod
    async def _subpaths(store: SessionStore, key: SessionKey) -> list[str]:
        """Return where the store keeps the conversation's subagent transcripts."""
        if not _implements(store, "list_subkeys"):
            return []
        subpaths = await store.list_subkeys(
            {"project_key": key["project_key"], "session_id": key["session_id"]}
        )
        return [
            subpath
            for subpath in _store_list(subpaths, "subpaths")
            if isinstance(subpath, str) and is_safe_subpath(subpath)
        ]

    async def _restore_subagent(
        self, store: SessionStore, key: SessionKey, session_dir: str, total: int
    ) -> int:
        """Restore one subagent transcript and its metadata; return the new total."""
        entries: object = await store.load(key)
        if not isinstance(entries, list):
            return total
        rows = _store_entries(entries, "subagent entries")
        metadata = [item for item in rows if _is_agent_metadata(item)]
        transcript_entries = [item for item in rows if not _is_agent_metadata(item)]
        sub_transcript = self._jsonl_bytes(transcript_entries)
        total += len(sub_transcript)
        if total > MAX_RESTORED_TRANSCRIPT_BYTES:
            raise ClaudeTranscriptError("exceeds the restore limit")
        relative_dir, basename = key.get("subpath", "").rsplit("/", 1)
        remote_dir = f"{session_dir}/{relative_dir}"
        await self._runtime_state.ensure_managed_dir(remote_dir)
        if transcript_entries:
            await self._runtime_state.write_managed_file(
                f"{remote_dir}/{basename}.jsonl", sub_transcript
            )
        last = metadata[-1] if metadata else None
        if last is None:
            return total
        clean = {name: value for name, value in last.items() if name != "type"}
        raw = json.dumps(clean, ensure_ascii=False).encode()
        total += len(raw)
        if total > MAX_RESTORED_TRANSCRIPT_BYTES:
            raise ClaudeTranscriptError("exceeds the restore limit")
        await self._runtime_state.write_managed_file(
            f"{remote_dir}/{basename}.meta.json", raw
        )
        return total

    @staticmethod
    def _jsonl_bytes(entries: Sequence[Entry]) -> bytes:
        """Serialize transcript entries as bounded JSON lines."""
        rows: list[bytes] = []
        total = 0
        for entry in entries:
            row = json_line(entry)
            total += len(row)
            if total > MAX_RESTORED_TRANSCRIPT_BYTES:
                raise ClaudeTranscriptError("exceeds the restore limit")
            rows.append(row)
        return b"".join(rows)


def _store_list(value: object, what: str) -> list[object]:
    """Return a session store result checked to be a list.

    Session stores are pluggable SDK adapters, so their results are checked.
    """
    if not isinstance(value, list):
        raise TypeError(f"Claude session store returned invalid {what}")
    return list(value)


def _store_entries(value: object, what: str) -> list[dict[str, Any]]:
    """Return a session store result checked to be a list of JSON objects."""
    entries: list[dict[str, Any]] = []
    for entry in _store_list(value, what):
        if not isinstance(entry, dict):
            raise TypeError("Claude session store entry must be an object")
        entries.append(entry)
    return entries


def _is_agent_metadata(item: Entry) -> bool:
    """Return whether a stored subagent entry is its metadata record."""
    return item.get("type") == "agent_metadata"
