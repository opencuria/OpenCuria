"""Claude CLI installation, managed session directories and transcript restore."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import uuid
from typing import Any

from ...access.guest import GuestPlatform, guest_of
from ..catalog import CLAUDE_AGENT_SDK_VERSION, CLAUDE_CODE_CLI_VERSION
from .errors import ClaudeTranscriptError
from .runtime_state import (
    MAX_MANAGED_FILE_BYTES,
)

# A bounded total keeps every restored transcript file within the managed bound.
MAX_RESTORED_TRANSCRIPT_BYTES = MAX_MANAGED_FILE_BYTES


def claude_project_key(cwd: str, guest: GuestPlatform) -> str:
    """Return the project key the guest's Claude CLI derives from its cwd.

    The CLI keys transcripts by its own realpath cwd. On Linux that is the
    POSIX cwd, resolved like the SDK does. A native Windows CLI runs in
    ``C:\\workspace`` (``C--workspace``); the host cannot resolve that path,
    so the SDK's sanitizer is applied to the NFC-normalized native spelling.
    """
    try:
        from claude_agent_sdk import project_key_for_directory
        from claude_agent_sdk._internal.sessions import _sanitize_path
    except ImportError as exc:
        raise RuntimeError("claude-agent-sdk is not installed") from exc
    native = guest.to_native_path(cwd)
    if native == cwd:
        return project_key_for_directory(cwd)
    return _sanitize_path(unicodedata.normalize("NFC", native))


class ClaudeSessionFiles:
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
        try:
            from claude_agent_sdk import __version__
        except ImportError as exc:  # pragma: no cover - deployment dependency
            raise RuntimeError("claude-agent-sdk is not installed") from exc
        if __version__ != CLAUDE_AGENT_SDK_VERSION:
            raise RuntimeError(
                "Claude SDK version mismatch: "
                f"expected {CLAUDE_AGENT_SDK_VERSION}, got {__version__}"
            )
        return __version__

    async def _ensure_cli(self) -> str:
        """Provision the pinned Claude executable through the runner boundary."""
        ensure = self._artifact_ensurer or getattr(
            self.accessor, "ensure_runtime_artifact", None
        )
        if not callable(ensure):
            raise RuntimeError("Workspace accessor cannot provision Claude Code")
        try:
            workspace_id = uuid.UUID(str(self.accessor.workspace_id))
        except (ValueError, AttributeError):
            raise RuntimeError(
                "Claude runtime provisioning requires a workspace UUID"
            ) from None
        result = (
            await ensure(workspace_id, "claude-agent", CLAUDE_CODE_CLI_VERSION)
            if self._artifact_ensurer is not None
            else await ensure("claude-agent", CLAUDE_CODE_CLI_VERSION)
        )
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise RuntimeError("Claude Code runtime provisioning failed")
        path = str(result.get("path") or "")
        expected = guest_of(self.accessor).artifact_executable(
            f"/opt/opencuria/runtimes/claude-agent/{CLAUDE_CODE_CLI_VERSION}", "claude"
        )
        if path != expected:
            raise RuntimeError("Runner returned an invalid Claude Code runtime path")
        return path

    async def _restore_transcript(
        self, *, external_id: str, cwd: str, config_dir: str
    ) -> None:
        """Restore the authoritative mirror; never reuse missing local state."""
        if not external_id:
            return
        if self.session_store is None:
            raise ClaudeTranscriptError("is missing")
        from claude_agent_sdk._internal.session_store_validation import (
            _store_implements,
        )

        project_key = self._project_key
        if not re.fullmatch(r"[A-Za-z0-9-]{1,255}", project_key):
            raise ValueError("Claude SDK produced an unsafe project key")
        key = {"project_key": project_key, "session_id": external_id}
        entries = await self.session_store.load(key)
        if entries is None or entries == []:
            raise ClaudeTranscriptError("is missing")
        if not isinstance(entries, list):
            raise ValueError("Claude session store returned invalid transcript entries")
        transcript = self._jsonl_bytes(entries)
        project_dir = f"{config_dir}/projects/{project_key}"
        await self._runtime_state.ensure_managed_dir(project_dir)
        await self._runtime_state.write_managed_file(
            f"{project_dir}/{external_id}.jsonl", transcript
        )
        if not _store_implements(self.session_store, "list_subkeys"):
            return
        subpaths = await self.session_store.list_subkeys(key)
        if not isinstance(subpaths, list):
            raise ValueError("Claude session store returned invalid subpaths")
        session_dir = f"{project_dir}/{external_id}"
        total = len(transcript)
        for subpath in subpaths:
            if not isinstance(subpath, str) or not self._safe_subpath(subpath):
                continue
            entries = await self.session_store.load({**key, "subpath": subpath})
            if not isinstance(entries, list):
                continue
            metadata = [
                item
                for item in entries
                if isinstance(item, dict) and item.get("type") == "agent_metadata"
            ]
            transcript_entries = [
                item
                for item in entries
                if not (isinstance(item, dict) and item.get("type") == "agent_metadata")
            ]
            sub_transcript = self._jsonl_bytes(transcript_entries)
            total += len(sub_transcript)
            if total > MAX_RESTORED_TRANSCRIPT_BYTES:
                raise ClaudeTranscriptError("exceeds the restore limit")
            relative_dir, basename = subpath.rsplit("/", 1)
            remote_dir = f"{session_dir}/{relative_dir}"
            await self._runtime_state.ensure_managed_dir(remote_dir)
            if transcript_entries:
                await self._runtime_state.write_managed_file(
                    f"{remote_dir}/{basename}.jsonl", sub_transcript
                )
            if metadata:
                clean = {
                    name: value
                    for name, value in metadata[-1].items()
                    if name != "type"
                }
                raw = json.dumps(clean, ensure_ascii=False).encode()
                total += len(raw)
                if total > MAX_RESTORED_TRANSCRIPT_BYTES:
                    raise ClaudeTranscriptError("exceeds the restore limit")
                await self._runtime_state.write_managed_file(
                    f"{remote_dir}/{basename}.meta.json", raw
                )

    @staticmethod
    def _jsonl_bytes(entries: list[Any]) -> bytes:
        if not isinstance(entries, list):
            raise ValueError("Claude session store entries must be a list")
        rows: list[bytes] = []
        total = 0
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError("Claude session store entry must be an object")
            row = (
                json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode()
                + b"\n"
            )
            total += len(row)
            if total > MAX_RESTORED_TRANSCRIPT_BYTES:
                raise ClaudeTranscriptError("exceeds the restore limit")
            rows.append(row)
        return b"".join(rows)

    @staticmethod
    def _safe_subpath(value: str) -> bool:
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
