"""Stream workspace files between clients and the guest over HTTP.

Clients ask for signed links (:meth:`WorkspaceFileService.links`) or an upload
link (:meth:`WorkspaceFileService.create_upload`) over the authenticated REST
API, then transfer bytes through :mod:`.http`. Bytes travel as one runner
process stream per request (:mod:`.guest_scripts`), so neither the backend nor
the client ever holds a whole file: transfers are bounded by
:data:`.transfers.FILE_TRANSFER_MAX_BYTES`, not by memory. Files as a Git index
or commit has them (:meth:`WorkspaceFileService.git_link`) stream the same way.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import posixpath
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import structlog
from asgiref.sync import sync_to_async

from apps.accounts.models import User
from apps.harness.access.base import StreamClosedError, WorkspaceByteStream
from apps.runners.domain.git_validation import (
    validate_file_revision,
    validate_repo_path,
)
from apps.workspace_files.media_types import ARCHIVE_TYPE, MediaType, media_type
from apps.workspace_files.services import guest_scripts, tokens, transfers
from apps.workspace_files.services.thumbnails import ThumbnailRenderer
from apps.workspace_files.services.transfers import (
    GUEST_ERRORS,
    AccessorFactory,
    FileAccessError,
    FileLink,
    FileLinks,
    FileTransfer,
    GuestAnswer,
    GuestStreams,
    RunnerServiceFactory,
    UploadLink,
    UploadResult,
    bounded_body,
    chunk_size,
    clean_filename,
    clean_workspace_path,
    content_url,
    default_runner_service,
    guest_error,
    map_access_errors,
    read_all,
    thumbnail_url,
    too_large,
    upload_url,
)
from common.database_outages import DATABASE_AWAY
from common.workspace_sharing import WorkspaceAccess

log = structlog.get_logger(__name__)

#: Paths per link request (one guest call for all of them).
MAX_LINK_PATHS = 100
STAT_TIMEOUT = 20.0
#: Guest metadata of one path (``type``, ``size``, ``mtime``) or ``error``.
StatEntry = dict[str, object]


@dataclass(frozen=True)
class GitFileSide:
    """One side of a file in a Git repository of the workspace.

    ``revision`` is ``worktree``, ``index``, ``head`` or a commit hash.
    """

    repo_path: str
    path: str
    revision: str


class WorkspaceFileService:
    """Links, downloads, uploads and previews of workspace files."""

    def __init__(
        self,
        *,
        accessor_factory: AccessorFactory | None = None,
        runner_service: RunnerServiceFactory | None = None,
    ) -> None:
        self._runner_service = runner_service or default_runner_service
        self.streams = GuestStreams(
            accessor_factory=accessor_factory, runner_service=runner_service
        )
        self.thumbnails = ThumbnailRenderer(self.streams)

    # -- Authorization ------------------------------------------------------

    async def _authorize_user(
        self, workspace_id: uuid.UUID, *, user: User, organization_id: uuid.UUID
    ) -> None:
        """Require that *user* may use the workspace in the active organization."""
        access = self._runner_service().workspace_access
        try:
            await sync_to_async(access.get_workspace_for_user)(
                workspace_id,
                user=user,
                organization_id=organization_id,
                access=WorkspaceAccess.USE,
            )
        except Exception as exc:
            raise map_access_errors(exc) from exc

    async def authorize(self, claims: tokens.FileLinkClaims) -> None:
        """Re-check a link's user on every request (revocation is immediate)."""
        try:
            workspace_id = uuid.UUID(claims.workspace_id)
            organization_id = uuid.UUID(claims.organization_id)
        except ValueError as exc:
            raise FileAccessError(404, "link_invalid", "This link is invalid.") from exc
        access = self._runner_service().workspace_access
        try:
            allowed = await sync_to_async(access.has_active_access)(
                claims.user_id,
                workspace_id,
                organization_id=organization_id,
                access=WorkspaceAccess.USE,
            )
        except DATABASE_AWAY as exc:
            log.warning(
                "workspace_files_database_away", exc_info=True, secret_safe=True
            )
            raise map_access_errors(exc) from exc
        if not allowed:
            raise FileAccessError(404, "file_not_found", "The file does not exist.")

    # -- Links --------------------------------------------------------------

    async def links(
        self,
        workspace_id: uuid.UUID,
        paths: list[str],
        *,
        user: User,
        organization_id: uuid.UUID,
    ) -> FileLinks:
        """Stat *paths* in one guest call and sign a read link for each."""
        if not paths or len(paths) > MAX_LINK_PATHS:
            raise FileAccessError(
                400, "invalid_paths", f"Request 1 to {MAX_LINK_PATHS} paths."
            )
        await self._authorize_user(
            workspace_id, user=user, organization_id=organization_id
        )
        valid: list[str] = []
        for path in paths:
            with contextlib.suppress(FileAccessError):
                valid.append(clean_workspace_path(path))
        valid = list(dict.fromkeys(valid))
        entries: dict[str, object] = {}
        if valid:
            entries = await self._stat(workspace_id, valid)
        expires_at = tokens.read_link_expiry()
        scope = _scope(user, organization_id, workspace_id)
        files: list[FileLink] = []
        for path in paths:
            try:
                clean = clean_workspace_path(path)
            except FileAccessError:
                files.append(FileLink(path=str(path), name="", error="invalid_path"))
                continue
            files.append(
                _link(entries.get(clean), clean, scope, expires_at, requested=str(path))
            )
        return FileLinks(files=files, expires_at=expires_at)

    async def git_link(
        self,
        workspace_id: uuid.UUID,
        side: GitFileSide,
        *,
        user: User,
        organization_id: uuid.UUID,
    ) -> FileLinks:
        """Sign a link to one side of a file in a Git repository.

        ``worktree`` is the file on disk (see :meth:`links`). ``index``,
        ``head`` and commits resolve to a Git blob whose link names that
        immutable object. A side without the file links ``file_not_found``.
        """
        try:
            repo = clean_workspace_path(validate_repo_path(side.repo_path))
            target = validate_file_revision(side.path, side.revision)
        except ValueError as exc:
            raise FileAccessError(400, "invalid_path", str(exc)) from exc
        file_path = clean_workspace_path(posixpath.join(repo, target.path))
        if target.revision == "worktree":
            return await self.links(
                workspace_id, [file_path], user=user, organization_id=organization_id
            )
        await self._authorize_user(
            workspace_id, user=user, organization_id=organization_id
        )
        # Stage 0 keeps a file named like "1:x" from naming a merge stage.
        prefix = {"index": ":0:", "head": "HEAD:"}.get(
            target.revision, f"{target.revision}:"
        )
        entry = await self._stat_blob(workspace_id, repo, prefix + target.path)
        expires_at = tokens.read_link_expiry()
        link = _link(
            entry,
            file_path,
            _scope(user, organization_id, workspace_id),
            expires_at,
            requested=file_path,
        )
        return FileLinks(files=[link], expires_at=expires_at)

    async def _stat_blob(
        self, workspace_id: uuid.UUID, repo: str, name: str
    ) -> StatEntry:
        """Return a stat entry for the Git blob *name* of *repo*."""
        accessor = await self.streams.accessor(str(workspace_id))
        try:
            result = await accessor.exec_wait(
                guest_scripts.git_stat_command(repo, name), timeout=STAT_TIMEOUT
            )
        except Exception as exc:
            raise map_access_errors(exc) from exc
        words = result.stdout.split()
        if (
            len(words) == 3
            and words[0] == "OK"
            and tokens.is_object_id(words[1])
            and words[2].isdigit()
        ):
            return {
                "type": "file",
                "size": int(words[2]),
                "mtime": 0,
                "repo": repo,
                "object_id": words[1],
            }
        if len(words) == 2 and words[0] == "ERR" and words[1] != "unavailable":
            return {"error": words[1]}
        log.warning(
            "workspace_files_git_stat_failed",
            workspace_id=str(workspace_id),
            exit_code=result.exit_code,
        )
        raise FileAccessError(
            503, "workspace_unavailable", "The workspace did not answer."
        )

    async def _stat(
        self, workspace_id: uuid.UUID, paths: list[str]
    ) -> dict[str, object]:
        """Return guest metadata per path in one guest call."""
        accessor = await self.streams.accessor(str(workspace_id))
        try:
            result = await accessor.exec_wait(
                guest_scripts.stat_command(paths), timeout=STAT_TIMEOUT
            )
        except Exception as exc:
            raise map_access_errors(exc) from exc
        try:
            entries = json.loads(result.stdout)
            if not isinstance(entries, list) or len(entries) != len(paths):
                raise ValueError("entry count")
        except (ValueError, TypeError) as exc:
            log.warning(
                "workspace_files_stat_failed",
                workspace_id=str(workspace_id),
                exit_code=result.exit_code,
            )
            raise FileAccessError(
                503, "workspace_unavailable", "The workspace did not answer."
            ) from exc
        return dict(zip(paths, entries, strict=True))

    # -- Uploads ------------------------------------------------------------

    async def create_upload(
        self,
        workspace_id: uuid.UUID,
        target: tokens.UploadTarget,
        *,
        user: User,
        organization_id: uuid.UUID,
    ) -> UploadLink:
        """Sign an upload of exactly ``target.size`` bytes into the workspace."""
        checked = _checked_upload(target)
        await self._authorize_user(
            workspace_id, user=user, organization_id=organization_id
        )
        token, expires_at = tokens.issue_upload_token(
            _scope(user, organization_id, workspace_id), checked
        )
        return UploadLink(
            upload_url=upload_url(token),
            expires_at=expires_at,
            max_bytes=transfers.FILE_TRANSFER_MAX_BYTES,
        )

    async def upload(
        self,
        claims: tokens.FileLinkClaims,
        body: AsyncIterator[bytes],
        *,
        content_length: int | None,
    ) -> UploadResult:
        """Write the request body into the workspace (all or nothing)."""
        if content_length is not None and content_length != claims.size:
            raise FileAccessError(
                400, "size_mismatch", "The body size differs from the announced size."
            )
        await self.authorize(claims)
        command = guest_scripts.write_command(
            claims.path, claims.filename, claims.size, claims.conflict
        )
        async with self.streams.transfer_slot(claims.workspace_id):
            stream = await self.streams.open(claims.workspace_id, command)
            try:
                output = await _send_upload(stream, body, claims.size)
            except BaseException:
                # End stdin instead of killing the guest: it sees a short
                # upload and removes its temporary file itself.
                with contextlib.suppress(Exception):
                    await stream.send_eof()
                    await asyncio.wait_for(stream.wait_closed(), 5)
                raise
            finally:
                await stream.aclose()
        status, _, rest = output.decode("utf-8", "replace").partition("\n")
        words = status.split()
        if len(words) == 2 and words[0] == "OK" and rest.strip():
            log.info(
                "workspace_file_uploaded",
                workspace_id=claims.workspace_id,
                size=claims.size,
            )
            return UploadResult(path=rest.rstrip("\n"), size=int(words[1]))
        raise guest_error(words)

    # -- Downloads ----------------------------------------------------------

    async def open_content(
        self,
        claims: tokens.FileLinkClaims,
        *,
        byte_range: tuple[int | None, int | None, int | None] | None,
        if_none_match: str = "",
        if_range: str = "",
        head: bool = False,
    ) -> FileTransfer:
        """Open the linked file (or one range of it) as a streaming response.

        Directories stream as a ``.tar.gz`` archive, always the whole one; blob
        links the Git object they name. The caller must call
        :attr:`FileTransfer.close` after the body, also on errors.
        """
        await self.authorize(claims)
        name = posixpath.basename(claims.path) or "workspace"
        window = guest_scripts.ReadWindow(
            *(byte_range or (None, None, None)),
            maximum=transfers.FILE_TRANSFER_MAX_BYTES,
            etag=if_none_match,
            if_range=if_range,
        )
        if claims.operation == "blob":
            command = guest_scripts.git_read_command(
                claims.repo, claims.object_id, window
            )
        else:
            command = guest_scripts.read_command(claims.path, window)
        slot = self.streams.transfer_slot(claims.workspace_id)
        await slot.__aenter__()
        try:
            answer = await self.streams.open_with_header(claims.workspace_id, command)
            if answer.words[:2] == ["ERR", "directory"] and claims.operation == "read":
                await answer.stream.aclose()
                answer = await self.streams.open_with_header(
                    claims.workspace_id,
                    guest_scripts.archive_command(
                        claims.path, transfers.FILE_TRANSFER_MAX_BYTES
                    ),
                )
                transfer = await _transfer(
                    answer, ARCHIVE_TYPE, f"{name}.tar.gz", head=head
                )
                transfer.ranged = False
            else:
                transfer = await _transfer(
                    answer, media_type(name), name, head=head, etag=claims.object_id
                )
        except BaseException:
            await slot.__aexit__(None, None, None)
            raise
        inner_close = transfer.close

        async def close() -> None:
            try:
                await inner_close()
            finally:
                await slot.__aexit__(None, None, None)

        transfer.close = close
        return transfer

    async def thumbnail(self, claims: tokens.FileLinkClaims, version: str) -> bytes:
        """Return a small blurred JPEG of an image or video (cached)."""
        await self.authorize(claims)
        return await self.thumbnails.render(claims, version)


def _scope(
    user: User, organization_id: uuid.UUID, workspace_id: uuid.UUID
) -> tokens.LinkScope:
    return tokens.LinkScope(
        user_id=user.id,
        organization_id=str(organization_id),
        workspace_id=str(workspace_id),
    )


def _link(
    entry: object,
    path: str,
    scope: tokens.LinkScope,
    expires_at: int,
    *,
    requested: str,
) -> FileLink:
    """Describe one stat entry and sign the links that stream it."""
    name = posixpath.basename(path) or "workspace"
    if not isinstance(entry, dict) or entry.get("error"):
        error = entry.get("error") if isinstance(entry, dict) else "unreadable"
        code = GUEST_ERRORS.get(str(error), GUEST_ERRORS["unreadable"])[1]
        return FileLink(path=requested, name=name, error=code)
    kind_of_entry = "directory" if entry.get("type") == "directory" else "file"
    size = int(entry.get("size") or 0) if kind_of_entry == "file" else 0
    modified_at = int(entry.get("mtime") or 0)
    object_id = str(entry.get("object_id") or "")
    if object_id:
        token = tokens.issue_blob_token(
            scope,
            path=path,
            repo=str(entry["repo"]),
            object_id=object_id,
            expires_at=expires_at,
        )
        version = object_id
    else:
        token = tokens.issue_read_token(scope, path=path, expires_at=expires_at)
        version = f"{size}-{modified_at}"
    if kind_of_entry == "directory":
        archive = f"{name}.tar.gz"
        return FileLink(
            path=requested,
            name=name,
            type="directory",
            modified_at=modified_at,
            kind="binary",
            mime_type=ARCHIVE_TYPE.content_type,
            download_url=content_url(token, archive, version) + "&download=1",
        )
    media = media_type(name)
    url = content_url(token, name, version)
    return FileLink(
        path=requested,
        name=name,
        type="file",
        size=size,
        modified_at=modified_at,
        kind=media.kind,
        mime_type=media.content_type.split(";")[0],
        content_url=url,
        download_url=url + "&download=1",
        thumbnail_url=(
            thumbnail_url(token, version)
            if media.kind in ("image", "video") and size > 0 and not object_id
            else ""
        ),
        object_id=object_id,
    )


async def _transfer(
    answer: GuestAnswer,
    media: MediaType,
    filename: str,
    *,
    head: bool,
    etag: str = "",
) -> FileTransfer:
    """Turn a guest header into a response and its body iterator.

    The ETag is ``<size>-<mtime>`` unless the caller knows a better one
    (a blob's object id).
    """
    stream, words, leftover = answer
    tag = words[0] if words else ""
    if tag == "NOTMOD" and len(words) == 3:
        size, modified_at = int(words[1]), int(words[2])
        await stream.aclose()
        return FileTransfer(
            304,
            media,
            filename,
            size=size,
            etag=etag or f"{size}-{modified_at}",
            modified_at=modified_at,
        )
    if tag == "RANGE" and len(words) == 2:
        await stream.aclose()
        raise FileAccessError(
            416,
            "range_not_satisfiable",
            "Range not satisfiable.",
            size=int(words[1]),
        )
    if tag != "OK" or len(words) != 5:
        await stream.aclose()
        raise guest_error(words)
    size, modified_at, first, last = (int(word) for word in words[1:])
    transfer = FileTransfer(
        200,
        media,
        filename,
        size=size,
        first=first,
        last=last,
        etag=etag or f"{size}-{modified_at}",
        modified_at=modified_at,
        close=stream.aclose,
    )
    if not head:
        transfer.body = bounded_body(stream, leftover, transfer.length)
    return transfer


def _checked_upload(target: tokens.UploadTarget) -> tokens.UploadTarget:
    """Return *target* with a clean directory and name, or refuse it."""
    directory = clean_workspace_path(target.directory)
    filename = clean_filename(target.filename)
    if target.size < 0:
        raise FileAccessError(400, "invalid_size", "The size is invalid.")
    if target.size > transfers.FILE_TRANSFER_MAX_BYTES:
        raise too_large(target.size)
    if target.conflict not in ("rename", "replace"):
        raise FileAccessError(400, "invalid_conflict", "Unknown conflict policy.")
    return tokens.UploadTarget(directory, filename, target.size, target.conflict)


class _GuestWriter:
    """Send an upload body in full chunks; a refusing guest stops the sends."""

    def __init__(self, stream: WorkspaceByteStream) -> None:
        self.stream = stream
        self.closed = False
        self.pending = bytearray()

    async def write(self, chunk: bytes) -> None:
        """Queue *chunk* and send every full chunk."""
        self.pending += chunk
        await self._flush(final=False)

    async def finish(self) -> None:
        """Send the rest and end the guest's stdin."""
        await self._flush(final=True)
        if not self.closed:
            with contextlib.suppress(StreamClosedError):
                await self.stream.send_eof()

    async def _flush(self, *, final: bool) -> None:
        # Each send is one runner round trip: send full chunks.
        size = chunk_size()
        while self.pending and (final or len(self.pending) >= size):
            piece = bytes(self.pending[:size])
            del self.pending[:size]
            if self.closed:
                continue
            try:
                await self.stream.send(piece)
            except StreamClosedError:
                self.closed = True  # The guest refused; its answer follows.


async def _send_upload(
    stream: WorkspaceByteStream, body: AsyncIterator[bytes], size: int
) -> bytes:
    """Send exactly *size* body bytes to the guest and return its answer."""
    writer = _GuestWriter(stream)
    received = 0
    async for chunk in body:
        received += len(chunk)
        if received > size:
            raise FileAccessError(
                400, "size_mismatch", "The body is larger than announced."
            )
        await writer.write(chunk)
    if received != size:
        raise FileAccessError(400, "upload_incomplete", "The upload ended early.")
    await writer.finish()
    return await read_all(stream, limit=8192)


@functools.cache
def get_workspace_file_service() -> WorkspaceFileService:
    """Return the process-wide service (it owns the transfer budgets)."""
    return WorkspaceFileService()
