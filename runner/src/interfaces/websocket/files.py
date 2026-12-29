"""Workspace file access for the harness and the file explorer."""

from __future__ import annotations

import uuid
from functools import partial

import structlog

from src.generated import realtime_runner as protocol
from src.interfaces.file_transfers import (
    UploadChunk,
    UploadTarget,
    chunk_read,
)
from src.realtime import accept, conform, conform_ack, json_object
from src.services.files import FILE_UPLOAD_MAX_SIZE, FileManager

from .request_ledger import Reply
from .requests import (
    Envelope,
    Failure,
    RequestHandlers,
    envelope_of,
    request_id_of,
    text_of,
)

logger = structlog.get_logger(__name__)

#: Upload kind of harness file writes in the shared upload registry.
_HARNESS_WRITE = "harness-write"


class _PathEnvelope(Envelope):
    """The correlation fields of a request about one path."""

    path: str


def _echo(data: object) -> _PathEnvelope:
    """Return the envelope with the request's path."""
    raw = json_object(data) or {}
    return {
        **envelope_of(data),
        "path": text_of(raw.get("path"), "/workspace"),
    }


def _file_mode(announcement: protocol.HarnessWriteFileStart) -> int:
    """Return the upload's permission mode (default 0o644), at most 0o777."""
    mode = announcement.get("mode", 0o644)
    if mode < 0 or mode > 0o777:
        raise ValueError(f"Invalid file mode: {mode!r}")
    return mode


# Answers to requests that failed: the backend waits for each reply.


def _refuse_read(
    data: object, failure: Failure
) -> Reply[protocol.HarnessReadFileResult]:
    return Reply(protocol.HARNESS_READ_FILE_RESULT, {**_echo(data), **failure})


def _refuse_write(
    data: object, failure: Failure
) -> Reply[protocol.HarnessWriteFileResult]:
    return Reply(protocol.HARNESS_WRITE_FILE_RESULT, {**_echo(data), **failure})


def _refuse_listing(
    data: object, failure: Failure
) -> Reply[protocol.HarnessListResult]:
    return Reply(
        protocol.HARNESS_LIST_RESULT, {**_echo(data), "entries": [], **failure}
    )


def _refuse_files_list(
    data: object, failure: Failure
) -> Reply[protocol.FilesListResult]:
    return Reply(protocol.FILES_LIST_RESULT, {**_echo(data), "entries": [], **failure})


def _refuse_find(data: object, failure: Failure) -> Reply[protocol.FilesFindResult]:
    query = text_of((json_object(data) or {}).get("query"))
    return Reply(
        protocol.FILES_FIND_RESULT,
        {
            **envelope_of(data),
            "query": query,
            "paths": [],
            "truncated": False,
            **failure,
        },
    )


def _editor_refused(code: str, error: str) -> protocol.FilesEditorAck:
    """Answer an off-contract editor call."""
    return {"ok": False, "code": code, "message": error}


class FileHandlers(RequestHandlers):
    """Read, write, list and find workspace files on backend request."""

    def _register_file_handlers(self) -> None:
        """Register harness file transfers and file explorer events."""
        self._on_request(
            protocol.HARNESS_READ_FILE, self._on_harness_read_file, _refuse_read
        )
        # A write is repeated from its start on; its finish is the request.
        self._on_unchecked(
            protocol.HARNESS_WRITE_FILE_START, self._on_harness_write_start
        )
        self._on_unchecked(
            protocol.HARNESS_WRITE_FILE_CHUNK, self._on_harness_write_chunk
        )
        self._on_request(
            protocol.HARNESS_WRITE_FILE_FINISH,
            self._on_harness_write_finish,
            _refuse_write,
        )
        self._on_request(protocol.HARNESS_LIST, self._on_harness_list, _refuse_listing)
        self._on_request(protocol.FILES_LIST, self._on_files_list, _refuse_files_list)
        self._on_request(protocol.FILES_FIND, self._on_files_find, _refuse_find)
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

    async def _on_harness_read_file(
        self, data: protocol.HarnessReadFile
    ) -> Reply[protocol.HarnessReadFileResult]:
        echo = _echo(data)
        try:
            result = await self._service.files.read_file(
                uuid.UUID(echo["workspace_id"]),
                echo["path"],
                max_size=data.get("max_size"),
                allow_external=True,
            )
        except FileNotFoundError as exc:
            # Context file probes (AGENTS.md, CLAUDE.md) miss routinely.
            logger.debug("harness_read_file_missing", path=echo["path"])
            return _refuse_read(data, {"error": str(exc)})
        chunks, answer = chunk_read(
            {
                **echo,
                "size": result.get("size", 0),
                "truncated": result.get("truncated", False),
                "mime_type": result.get("mime_type", ""),
            },
            str(result.get("content", "")),
        )
        return Reply(
            protocol.HARNESS_READ_FILE_RESULT,
            answer,
            parts=[(protocol.HARNESS_READ_FILE_CHUNK, chunk) for chunk in chunks],
        )

    async def _on_harness_write_start(self, data: object) -> None:
        """Begin an upload, once more if its earlier parts got lost."""
        request_id = await self._new_request(data)
        if request_id is None:
            return
        try:
            start = accept(protocol.HARNESS_WRITE_FILE_START, data)
            self._uploads.prune()
            FileManager.normalize_file_path(
                start.get("path", "/workspace"), allow_external=True
            )
            self._uploads.start(
                _HARNESS_WRITE,
                request_id,
                target=UploadTarget(
                    workspace_id=str(uuid.UUID(start["workspace_id"])),
                    path=start.get("path", "/workspace"),
                    mode=_file_mode(start),
                ),
                total_chunks=self._uploads.parse_total_chunks(start["total_chunks"]),
                max_size=FILE_UPLOAD_MAX_SIZE,
            )
        except ValueError as exc:
            await self._abort_write(request_id, data, exc)

    async def _on_harness_write_chunk(self, data: object) -> None:
        """Take one part of an upload; without its start it is of no use."""
        request_id = request_id_of(data)
        if request_id is None or not self._uploads.pending(_HARNESS_WRITE, request_id):
            return
        try:
            chunk = accept(protocol.HARNESS_WRITE_FILE_CHUNK, data)
            self._uploads.append(
                _HARNESS_WRITE,
                request_id,
                UploadChunk(
                    workspace_id=str(uuid.UUID(chunk["workspace_id"])),
                    path=chunk.get("path", "/workspace"),
                    index=chunk["index"],
                    total_chunks=chunk["total_chunks"],
                    content=chunk["content"],
                ),
            )
        except ValueError as exc:
            await self._abort_write(request_id, data, exc)

    async def _on_harness_write_finish(
        self, data: protocol.HarnessWriteFileFinish
    ) -> Reply[protocol.HarnessWriteFileResult] | None:
        """Write the file of a complete upload.

        If a part of it got lost, the backend sends all of it again.
        """
        echo, request_id = _echo(data), data["request_id"]
        if not self._uploads.pending(_HARNESS_WRITE, request_id):
            return None
        workspace_id = uuid.UUID(echo["workspace_id"])
        try:
            upload = self._uploads.finish(
                _HARNESS_WRITE,
                request_id,
                workspace_id=str(workspace_id),
                path=echo["path"],
                announced=data.get("total_chunks"),
            )
        finally:
            self._uploads.discard(_HARNESS_WRITE, request_id)
        if upload is None:
            logger.info("harness_write_file_parts_lost", request_id=request_id)
            return None
        target, content = upload
        await self._service.files.write_file_content(
            workspace_id, echo["path"], content, mode=target.mode, allow_external=True
        )
        return Reply(protocol.HARNESS_WRITE_FILE_RESULT, {**echo, "ok": True})

    async def _abort_write(self, request_id: str, data: object, exc: Exception) -> None:
        """Drop an upload that cannot succeed and answer its request."""
        logger.warning(
            "harness_write_file_refused", request_id=request_id, error=str(exc)
        )
        self._uploads.discard(_HARNESS_WRITE, request_id)
        refused = _refuse_write(data, {"error": str(exc)})
        await self._answer(request_id, refused, partial(_refuse_write, data))

    async def _on_harness_list(
        self, data: protocol.HarnessList
    ) -> Reply[protocol.HarnessListResult]:
        echo = _echo(data)
        found = await self._service.files.list_files(
            uuid.UUID(echo["workspace_id"]), echo["path"], allow_external=True
        )
        entries: list[protocol.HarnessListEntry] = [
            {
                "name": entry.get("name", ""),
                "path": entry.get("path", ""),
                "is_dir": entry.get("type") == "directory",
                "size": entry.get("size", 0),
            }
            for entry in found
        ]
        return Reply(protocol.HARNESS_LIST_RESULT, {**echo, "entries": entries})

    async def _on_files_list(
        self, data: protocol.FilesList
    ) -> Reply[protocol.FilesListResult]:
        echo = _echo(data)
        entries = await self._service.files.list_files(
            uuid.UUID(echo["workspace_id"]), echo["path"]
        )
        event = protocol.FILES_LIST_RESULT
        return Reply(event, conform(event, {**echo, "entries": entries}))

    async def _on_files_find(
        self, data: protocol.FilesFind
    ) -> Reply[protocol.FilesFindResult]:
        result = await self._service.files.find_files(
            uuid.UUID(data["workspace_id"]),
            query=data["query"],
            limit=data.get("limit", 50),
        )
        return Reply(
            protocol.FILES_FIND_RESULT,
            {
                **envelope_of(data),
                "query": data["query"],
                "paths": result.get("paths", []),
                "truncated": result.get("truncated", False),
            },
        )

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
