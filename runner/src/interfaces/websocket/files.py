"""Workspace file access for the harness and the file explorer."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import structlog

from src.generated import realtime_runner as protocol
from src.interfaces.file_transfers import (
    UploadChunk,
    UploadTarget,
    emit_chunked_read,
)
from src.realtime import conform, conform_ack, json_object
from src.services.files import FILE_UPLOAD_MAX_SIZE, FileManager

from .connection import Connection

logger = structlog.get_logger(__name__)

#: Upload kind of harness file writes in the shared upload registry.
_HARNESS_WRITE = "harness-write"


@dataclass(frozen=True)
class _FileEcho:
    """Best-effort ``workspace_id``, ``request_id`` and ``path`` echo fields.

    Malformed payloads echo raw strings so the error result stays
    correlatable. Handlers parse and validate inside their ``try`` and answer
    with a small structured error instead of letting ``uuid.UUID`` or
    ``KeyError`` escape unanswered. The workspace echo is always the raw
    string, never ``str()`` of an unparsed UUID object.
    """

    workspace_id: str
    request_id: str
    path: str

    @classmethod
    def of(cls, data: object, *, default_path: str = "/workspace") -> _FileEcho:
        """Read the echo fields of *data*; never raises."""
        raw = json_object(data) or {}
        workspace_id = raw.get("workspace_id", "")
        request_id = raw.get("request_id", "")
        path = raw.get("path", default_path)
        return cls(
            workspace_id if isinstance(workspace_id, str) else "",
            request_id if isinstance(request_id, str) else "",
            path if isinstance(path, str) else default_path,
        )

    def write_failure(self, exc: Exception) -> protocol.HarnessWriteFileResult:
        """Return the error result of a harness file write."""
        return {
            "workspace_id": self.workspace_id,
            "request_id": self.request_id,
            "path": self.path,
            "error": str(exc),
        }


def _file_mode(announcement: Mapping[str, Any]) -> int:
    """Return the upload's permission mode (default 0o644), at most 0o777."""
    try:
        mode = int(announcement.get("mode", 0o644))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid file mode: {announcement.get('mode')!r}") from exc
    if mode < 0 or mode > 0o777:
        raise ValueError(f"Invalid file mode: {mode!r}")
    return mode


def _editor_refused(code: str, error: str) -> protocol.FilesEditorAck:
    """Answer an off-contract editor call."""
    return {"ok": False, "code": code, "message": error}


class FileHandlers(Connection):
    """Read, write, list and find workspace files on backend request."""

    def _register_file_handlers(self) -> None:
        """Register harness file transfers and file explorer events."""
        self._on(
            protocol.HARNESS_READ_FILE, self._on_harness_read_file, self._refuse_read
        )
        self._on(
            protocol.HARNESS_WRITE_FILE_START,
            self._on_harness_write_start,
            self._refuse_write_start,
        )
        self._on(
            protocol.HARNESS_WRITE_FILE_CHUNK,
            self._on_harness_write_chunk,
            self._refuse_write_part,
        )
        self._on(
            protocol.HARNESS_WRITE_FILE_FINISH,
            self._on_harness_write_finish,
            self._refuse_write_part,
        )
        self._on(protocol.HARNESS_LIST, self._on_harness_list, self._refuse_listing)
        self._on(protocol.FILES_LIST, self._on_files_list, self._refuse_files_list)
        self._on(protocol.FILES_FIND, self._on_files_find, self._refuse_find)
        self._on_call(
            protocol.FILES_EDITOR_READ,
            self._on_editor_read,
            lambda _data, error: _editor_refused("file_read_failed", error),
        )
        self._on_call(
            protocol.FILES_EDITOR_WRITE,
            self._on_editor_write,
            lambda _data, error: _editor_refused("file_write_failed", error),
        )

    # Answers to off-contract requests: the backend waits for each reply.

    async def _refuse_read(self, data: object, error: str) -> None:
        echo = _FileEcho.of(data)
        await self._emit(
            protocol.HARNESS_READ_FILE_RESULT,
            {
                "workspace_id": echo.workspace_id,
                "request_id": echo.request_id,
                "path": echo.path,
                "error": error,
            },
        )

    async def _refuse_write_start(self, data: object, error: str) -> None:
        await self._emit(
            protocol.HARNESS_WRITE_FILE_RESULT,
            _FileEcho.of(data).write_failure(ValueError(error)),
        )

    async def _refuse_write_part(self, data: object, error: str) -> None:
        echo = _FileEcho.of(data)
        if echo.request_id:
            await self._abort_write(echo, ValueError(error))

    async def _refuse_listing(self, data: object, error: str) -> None:
        echo = _FileEcho.of(data)
        await self._emit(
            protocol.HARNESS_LIST_RESULT,
            {
                "workspace_id": echo.workspace_id,
                "request_id": echo.request_id,
                "path": echo.path,
                "entries": [],
                "error": error,
            },
        )

    async def _refuse_files_list(self, data: object, error: str) -> None:
        echo = _FileEcho.of(data)
        await self._emit(
            protocol.FILES_LIST_RESULT,
            {
                "workspace_id": echo.workspace_id,
                "request_id": echo.request_id,
                "path": echo.path,
                "entries": [],
                "error": error,
            },
        )

    async def _refuse_find(self, data: object, error: str) -> None:
        echo = _FileEcho.of(data)
        query = (json_object(data) or {}).get("query", "")
        await self._emit(
            protocol.FILES_FIND_RESULT,
            {
                "workspace_id": echo.workspace_id,
                "request_id": echo.request_id,
                "query": query if isinstance(query, str) else "",
                "paths": [],
                "truncated": False,
                "error": error,
            },
        )

    async def _on_harness_read_file(self, data: protocol.HarnessReadFile) -> None:
        echo = _FileEcho.of(data)
        try:
            workspace_id = uuid.UUID(echo.workspace_id)
            result = await self._service.files.read_file(
                workspace_id,
                echo.path,
                max_size=data.get("max_size"),
                allow_external=True,
            )
            await emit_chunked_read(
                self._emit,
                {
                    "workspace_id": str(workspace_id),
                    "request_id": echo.request_id,
                    "path": echo.path,
                    "size": result.get("size", 0),
                    "truncated": result.get("truncated", False),
                    "mime_type": result.get("mime_type", ""),
                },
                str(result.get("content", "")),
            )
        except Exception as exc:
            await self._emit(
                protocol.HARNESS_READ_FILE_RESULT,
                {
                    "workspace_id": echo.workspace_id,
                    "request_id": echo.request_id,
                    "path": echo.path,
                    "error": str(exc),
                },
            )
            if isinstance(exc, FileNotFoundError):
                # Context file probes (AGENTS.md, CLAUDE.md) miss routinely.
                logger.debug("harness_read_file_missing", path=echo.path)
            else:
                logger.exception("harness_read_file_failed")

    async def _on_harness_write_start(
        self, data: protocol.HarnessWriteFileStart
    ) -> None:
        echo = _FileEcho.of(data)
        try:
            workspace_id = uuid.UUID(echo.workspace_id)
            total = self._uploads.parse_total_chunks(data["total_chunks"])
            if not echo.request_id:
                raise ValueError("request_id must not be empty")
            FileManager.normalize_file_path(echo.path, allow_external=True)
            mode = _file_mode(data)
            self._uploads.prune()
            self._uploads.start(
                _HARNESS_WRITE,
                echo.request_id,
                target=UploadTarget(
                    workspace_id=str(workspace_id), path=echo.path, mode=mode
                ),
                total_chunks=total,
                max_size=FILE_UPLOAD_MAX_SIZE,
            )
        except Exception as exc:
            await self._emit(
                protocol.HARNESS_WRITE_FILE_RESULT, echo.write_failure(exc)
            )
            logger.exception("harness_write_file_start_failed")

    async def _on_harness_write_chunk(
        self, data: protocol.HarnessWriteFileChunk
    ) -> None:
        echo = _FileEcho.of(data)
        if not echo.request_id:
            logger.warning("harness_write_file_chunk_missing_request_id")
            return
        try:
            workspace_id = uuid.UUID(echo.workspace_id)
            self._uploads.prune()
            self._uploads.append(
                _HARNESS_WRITE,
                echo.request_id,
                UploadChunk(
                    workspace_id=str(workspace_id),
                    path=echo.path,
                    index=data["index"],
                    total_chunks=data["total_chunks"],
                    content=data["content"],
                ),
            )
        except Exception as exc:
            await self._abort_write(echo, exc)
            logger.exception("harness_write_file_chunk_failed")

    async def _on_harness_write_finish(
        self, data: protocol.HarnessWriteFileFinish
    ) -> None:
        echo = _FileEcho.of(data)
        if not echo.request_id:
            logger.warning("harness_write_file_finish_missing_request_id")
            return
        try:
            workspace_id = uuid.UUID(echo.workspace_id)
            target, content = self._uploads.finish(
                _HARNESS_WRITE,
                echo.request_id,
                workspace_id=str(workspace_id),
                path=echo.path,
                announcement=data,
            )
            await self._service.files.write_file_content(
                workspace_id,
                echo.path,
                content,
                mode=target.mode,
                allow_external=True,
            )
            await self._emit(
                protocol.HARNESS_WRITE_FILE_RESULT,
                {
                    "workspace_id": str(workspace_id),
                    "request_id": echo.request_id,
                    "path": echo.path,
                    "ok": True,
                },
            )
        except Exception as exc:
            await self._abort_write(echo, exc)
            logger.exception("harness_write_file_finish_failed")

    async def _abort_write(self, echo: _FileEcho, exc: Exception) -> None:
        """Drop a failed upload and answer its request with the error."""
        self._uploads.discard(_HARNESS_WRITE, echo.request_id)
        await self._emit(protocol.HARNESS_WRITE_FILE_RESULT, echo.write_failure(exc))

    async def _on_harness_list(self, data: protocol.HarnessList) -> None:
        echo = _FileEcho.of(data)
        try:
            workspace_id = uuid.UUID(echo.workspace_id)
            raw_entries = await self._service.files.list_files(
                workspace_id, echo.path, allow_external=True
            )
            entries: list[protocol.HarnessListEntry] = [
                {
                    "name": entry.get("name", ""),
                    "path": entry.get("path", ""),
                    "is_dir": entry.get("type") == "directory",
                    "size": entry.get("size", 0),
                }
                for entry in raw_entries
            ]
            await self._emit(
                protocol.HARNESS_LIST_RESULT,
                {
                    "workspace_id": str(workspace_id),
                    "request_id": echo.request_id,
                    "path": echo.path,
                    "entries": entries,
                },
            )
        except Exception as exc:
            await self._emit(
                protocol.HARNESS_LIST_RESULT,
                {
                    "workspace_id": echo.workspace_id,
                    "request_id": echo.request_id,
                    "path": echo.path,
                    "entries": [],
                    "error": str(exc),
                },
            )
            logger.exception("harness_list_failed")

    async def _on_files_list(self, data: protocol.FilesList) -> None:
        echo = _FileEcho.of(data)
        try:
            workspace_id = uuid.UUID(echo.workspace_id)
            entries = await self._service.files.list_files(workspace_id, echo.path)
            listing: dict[str, object] = {
                "workspace_id": str(workspace_id),
                "request_id": echo.request_id,
                "path": echo.path,
                "entries": entries,
            }
            await self._emit(
                protocol.FILES_LIST_RESULT,
                conform(protocol.FILES_LIST_RESULT, listing),
            )
        except Exception as exc:
            await self._emit(
                protocol.FILES_LIST_RESULT,
                {
                    "workspace_id": echo.workspace_id,
                    "request_id": echo.request_id,
                    "path": echo.path,
                    "entries": [],
                    "error": str(exc),
                },
            )
            logger.exception("files_list_failed")

    async def _on_files_find(self, data: protocol.FilesFind) -> None:
        echo = _FileEcho.of(data)
        query = data["query"]
        limit = data.get("limit", 50)
        try:
            workspace_id = uuid.UUID(echo.workspace_id)
            result = await self._service.files.find_files(
                workspace_id, query=query, limit=limit
            )
            await self._emit(
                protocol.FILES_FIND_RESULT,
                {
                    "workspace_id": str(workspace_id),
                    "request_id": echo.request_id,
                    "query": query,
                    "paths": result.get("paths", []),
                    "truncated": result.get("truncated", False),
                },
            )
        except Exception as exc:
            await self._emit(
                protocol.FILES_FIND_RESULT,
                {
                    "workspace_id": echo.workspace_id,
                    "request_id": echo.request_id,
                    "query": query,
                    "paths": [],
                    "truncated": False,
                    "error": str(exc),
                },
            )
            logger.exception("files_find_failed")

    async def _on_editor_read(
        self, data: protocol.FilesEditorRead
    ) -> protocol.FilesEditorAck:
        try:
            read = await self._service.files.read_editor_file(
                uuid.UUID(data["workspace_id"]), data["path"]
            )
            return conform_ack(protocol.FILES_EDITOR_READ, read)
        except Exception as exc:
            logger.exception("files_editor_read_failed")
            return {"ok": False, "code": "file_read_failed", "message": str(exc)}

    async def _on_editor_write(
        self, data: protocol.FilesEditorWrite
    ) -> protocol.FilesEditorAck:
        try:
            saved = await self._service.files.save_editor_file(
                uuid.UUID(data["workspace_id"]),
                data["path"],
                data["content"],
                data["expected_revision"],
            )
            return conform_ack(protocol.FILES_EDITOR_WRITE, saved)
        except Exception as exc:
            logger.exception("files_editor_write_failed")
            return {"ok": False, "code": "file_write_failed", "message": str(exc)}
