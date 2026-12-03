"""Workspace file access for the harness and the file explorer."""

from __future__ import annotations

import uuid
from typing import Any

import structlog

from src.generated import realtime_runner as protocol
from src.interfaces.file_transfers import UploadTarget, emit_chunked_read
from src.realtime import conform, json_object
from src.services.files import FILE_UPLOAD_MAX_SIZE, FileManager

from .connection import Connection

logger = structlog.get_logger(__name__)


def _file_request_echo(
    data: object, *, default_path: str = "/workspace"
) -> tuple[str, str, str]:
    """Return best-effort ``(workspace_id, request_id, path)`` echo fields.

    Never raises: malformed payloads echo raw strings so the error
    result stays correlatable. Callers must parse/validate inside
    their ``try`` and answer with a small structured error instead
    of letting ``uuid.UUID``/``KeyError`` escape unanswered. The
    workspace echo is always the raw string, never ``str()`` of an
    unparsed UUID object.
    """
    raw = json_object(data) or {}
    ws = raw.get("workspace_id", "")
    req = raw.get("request_id", "")
    path = raw.get("path", default_path)
    return (
        ws if isinstance(ws, str) else "",
        req if isinstance(req, str) else "",
        path if isinstance(path, str) else default_path,
    )


class FileHandlers(Connection):
    """Read, write, list and find workspace files on backend request."""

    def _register_file_handlers(self) -> None:
        """Register harness file transfers and file explorer events."""

        @self._on(protocol.HARNESS_READ_FILE)
        async def on_harness_read_file(data: dict[str, Any]) -> None:
            ws_echo, request_id, path = _file_request_echo(data)
            try:
                workspace_id = uuid.UUID(ws_echo)
                result = await self._service.files.read_file(
                    workspace_id,
                    path,
                    max_size=data.get("max_size"),
                    allow_external=True,
                )
                await emit_chunked_read(
                    self._emit,
                    {
                        "workspace_id": str(workspace_id),
                        "request_id": request_id,
                        "path": path,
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
                        "workspace_id": ws_echo,
                        "request_id": request_id,
                        "path": path,
                        "error": str(exc),
                    },
                )
                if isinstance(exc, FileNotFoundError):
                    # Context file probes (AGENTS.md, CLAUDE.md) miss routinely.
                    logger.debug("harness_read_file_missing", path=path)
                else:
                    logger.exception("harness_read_file_failed")

        @self._on(protocol.HARNESS_WRITE_FILE_START)
        async def on_harness_write_file_start(data: dict[str, Any]) -> None:
            ws_echo, request_id, path = _file_request_echo(data)
            try:
                workspace_id = uuid.UUID(ws_echo)
                total = self._uploads.parse_total_chunks(data.get("total_chunks", -1))
                if not request_id:
                    raise ValueError("request_id must not be empty")
                FileManager._file_path(path, allow_external=True)
                try:
                    mode = int(data.get("mode", 0o644))
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        f"Invalid file mode: {data.get('mode')!r}"
                    ) from exc
                if mode < 0 or mode > 0o777:
                    raise ValueError(f"Invalid file mode: {mode!r}")
                self._uploads.prune()
                self._uploads.start(
                    "harness-write",
                    request_id,
                    target=UploadTarget(
                        workspace_id=str(workspace_id), path=path, mode=mode
                    ),
                    total_chunks=total,
                    max_size=FILE_UPLOAD_MAX_SIZE,
                )
            except Exception as exc:
                await self._emit(
                    protocol.HARNESS_WRITE_FILE_RESULT,
                    {
                        "workspace_id": ws_echo,
                        "request_id": request_id,
                        "path": path,
                        "error": str(exc),
                    },
                )
                logger.exception("harness_write_file_start_failed")

        @self._on(protocol.HARNESS_WRITE_FILE_CHUNK)
        async def on_harness_write_file_chunk(data: dict[str, Any]) -> None:
            ws_echo, request_id, path = _file_request_echo(data)
            if not isinstance(request_id, str) or not request_id:
                logger.warning("harness_write_file_chunk_missing_request_id")
                return
            try:
                workspace_id = uuid.UUID(ws_echo)
                self._uploads.prune()
                self._uploads.append(
                    "harness-write",
                    request_id,
                    workspace_id=str(workspace_id),
                    path=path,
                    index=data.get("index", -1),
                    total_chunks=data.get("total_chunks", -1),
                    content=data.get("content", ""),
                )
            except Exception as exc:
                self._uploads.discard("harness-write", request_id)
                await self._emit(
                    protocol.HARNESS_WRITE_FILE_RESULT,
                    {
                        "workspace_id": ws_echo,
                        "request_id": request_id,
                        "path": path,
                        "error": str(exc),
                    },
                )
                logger.exception("harness_write_file_chunk_failed")

        @self._on(protocol.HARNESS_WRITE_FILE_FINISH)
        async def on_harness_write_file_finish(data: dict[str, Any]) -> None:
            ws_echo, request_id, path = _file_request_echo(data)
            if not isinstance(request_id, str) or not request_id:
                logger.warning("harness_write_file_finish_missing_request_id")
                return
            try:
                workspace_id = uuid.UUID(ws_echo)
                target, content = self._uploads.finish(
                    "harness-write",
                    request_id,
                    workspace_id=str(workspace_id),
                    path=path,
                    announcement=data,
                )
                await self._service.files.write_file_content(
                    workspace_id,
                    path,
                    content,
                    mode=target.mode,
                    allow_external=True,
                )
                await self._emit(
                    protocol.HARNESS_WRITE_FILE_RESULT,
                    {
                        "workspace_id": str(workspace_id),
                        "request_id": request_id,
                        "path": path,
                        "ok": True,
                    },
                )
            except Exception as exc:
                self._uploads.discard("harness-write", request_id)
                await self._emit(
                    protocol.HARNESS_WRITE_FILE_RESULT,
                    {
                        "workspace_id": ws_echo,
                        "request_id": request_id,
                        "path": path,
                        "error": str(exc),
                    },
                )
                logger.exception("harness_write_file_finish_failed")

        @self._on(protocol.HARNESS_LIST)
        async def on_harness_list(data: dict[str, Any]) -> None:
            ws_echo, request_id, path = _file_request_echo(data)
            try:
                workspace_id = uuid.UUID(ws_echo)
                raw_entries = await self._service.files.list_files(
                    workspace_id, path, allow_external=True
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
                        "request_id": request_id,
                        "path": path,
                        "entries": entries,
                    },
                )
            except Exception as exc:
                await self._emit(
                    protocol.HARNESS_LIST_RESULT,
                    {
                        "workspace_id": ws_echo,
                        "request_id": request_id,
                        "path": path,
                        "entries": [],
                        "error": str(exc),
                    },
                )
                logger.exception("harness_list_failed")

        @self._on(protocol.FILES_LIST)
        async def on_files_list(data: dict[str, Any]) -> None:
            ws_echo, request_id, path = _file_request_echo(data)
            try:
                workspace_id = uuid.UUID(ws_echo)
                entries = await self._service.files.list_files(workspace_id, path)
                listing: dict[str, object] = {
                    "workspace_id": str(workspace_id),
                    "request_id": request_id,
                    "path": path,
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
                        "workspace_id": ws_echo,
                        "request_id": request_id,
                        "path": path,
                        "entries": [],
                        "error": str(exc),
                    },
                )
                logger.exception("files_list_failed")

        @self._on(protocol.FILES_FIND)
        async def on_files_find(data: object) -> None:
            ws_echo, request_id, _path = _file_request_echo(data)
            raw = json_object(data) or {}
            query = raw.get("query", "")
            limit = raw.get("limit", 50)
            try:
                workspace_id = uuid.UUID(ws_echo)
                result = await self._service.files.find_files(
                    workspace_id, query=query, limit=limit
                )
                await self._emit(
                    protocol.FILES_FIND_RESULT,
                    {
                        "workspace_id": str(workspace_id),
                        "request_id": request_id,
                        "query": query,
                        "paths": result.get("paths", []),
                        "truncated": result.get("truncated", False),
                    },
                )
            except Exception as exc:
                await self._emit(
                    protocol.FILES_FIND_RESULT,
                    {
                        "workspace_id": ws_echo,
                        "request_id": request_id,
                        "query": query if isinstance(query, str) else "",
                        "paths": [],
                        "truncated": False,
                        "error": str(exc),
                    },
                )
                logger.exception("files_find_failed")

        @self._on(protocol.FILES_EDITOR_READ)
        async def on_editor_read(data: dict[str, Any]) -> dict:
            try:
                return await self._service.files.read_editor_file(
                    uuid.UUID(data["workspace_id"]), data["path"]
                )
            except Exception as exc:
                return {"ok": False, "code": "file_read_failed", "message": str(exc)}

        @self._on(protocol.FILES_EDITOR_WRITE)
        async def on_editor_write(data: dict[str, Any]) -> dict:
            try:
                return await self._service.files.save_editor_file(
                    uuid.UUID(data["workspace_id"]),
                    data["path"],
                    data["content"],
                    data["expected_revision"],
                )
            except Exception as exc:
                return {"ok": False, "code": "file_write_failed", "message": str(exc)}
