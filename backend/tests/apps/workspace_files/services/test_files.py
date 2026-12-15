"""The workspace file service: links, Git sides, uploads and downloads.

Happy paths run the real guest commands locally (``file_world``); guest
answers the scripts never give come from :class:`ScriptedGuest`.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable
from dataclasses import replace
from typing import Any

import pytest
from asgiref.sync import sync_to_async

from apps.harness.access.base import ExecResult, StreamClosedError, WorkspaceByteStream
from apps.runners.exceptions import RunnerOfflineError
from apps.runners.models.workspaces import Workspace
from apps.workspace_files.services import files as file_services
from apps.workspace_files.services import tokens, transfers
from apps.workspace_files.services.files import GitFileSide, WorkspaceFileService
from apps.workspace_files.services.transfers import FileAccessError
from common.workspace_sharing import WorkspaceSharing
from tests.apps.workspace_files.conftest import FileWorld, png_bytes

pytestmark = pytest.mark.django_db(transaction=True)

OBJECT_ID = "ab" * 20


class ScriptedGuest:
    """A guest whose buffered commands answer with fixed results."""

    def __init__(self, *answers: ExecResult | BaseException) -> None:
        self.answers = list(answers)
        self.commands: list[list[str]] = []

    # The accessor interface takes a runner-side timeout: a plain method that
    # returns the awaitable, so no coroutine has a timeout (ASYNC109).
    def exec_wait(
        self, command: list[str], *, timeout: float | None = None
    ) -> Awaitable[ExecResult]:
        del timeout
        return self._answer(command)

    async def _answer(self, command: list[str]) -> ExecResult:
        self.commands.append(command)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def scripted(
    *answers: ExecResult | BaseException,
) -> tuple[WorkspaceFileService, ScriptedGuest]:
    guest = ScriptedGuest(*answers)

    async def factory(_workspace_id: str) -> Any:
        return guest

    return WorkspaceFileService(accessor_factory=factory), guest


def owner_of(world: FileWorld) -> dict[str, Any]:
    return {"user": world.owner, "organization_id": world.org.id}


async def links(
    world: FileWorld, *paths: str, service=None
) -> list[transfers.FileLink]:
    found = await (service or world.service).links(
        world.workspace.id, list(paths), **owner_of(world)
    )
    return found.files


def stat_answer(*entries: object) -> ExecResult:
    return ExecResult(0, json.dumps(list(entries)))


async def refusal(awaitable) -> FileAccessError:
    with pytest.raises(FileAccessError) as caught:
        await awaitable
    return caught.value


# -- Links ----------------------------------------------------------------


async def test_links_stat_each_valid_path_once_and_keep_the_request_order(file_world):
    (file_world.root / "a.txt").write_text("hello")
    (file_world.root / "docs").mkdir()
    found = await links(
        file_world,
        "/workspace/./a.txt",
        "../bad",
        "/workspace/a.txt",
        "/workspace/docs",
    )
    assert [(link.path, link.name, link.error) for link in found] == [
        ("/workspace/./a.txt", "a.txt", ""),
        ("../bad", "", "invalid_path"),
        ("/workspace/a.txt", "a.txt", ""),
        ("/workspace/docs", "docs", ""),
    ]
    (command,) = file_world.accessor.commands
    assert command[3:] == ["/workspace/a.txt", "/workspace/docs"]
    text = found[0]
    assert (text.type, text.size, text.kind, text.mime_type) == (
        "file",
        5,
        "text",
        "text/plain",
    )
    assert text.download_url == text.content_url + "&download=1"
    assert text.thumbnail_url == ""


async def test_links_of_only_invalid_paths_skip_the_guest(file_world):
    found = await links(file_world, "/etc/passwd", "relative")
    assert [link.error for link in found] == ["invalid_path", "invalid_path"]
    assert file_world.accessor.commands == []


@pytest.mark.parametrize("count", [0, file_services.MAX_LINK_PATHS + 1])
async def test_link_requests_are_bounded_before_any_lookup(file_world, count):
    error = await refusal(
        file_world.service.links(
            file_world.workspace.id,
            ["/workspace/a"] * count,
            user=file_world.stranger,
            organization_id=file_world.org.id,
        )
    )
    assert (error.status, error.code) == (400, "invalid_paths")
    assert file_world.accessor.commands == []


async def test_only_the_owner_gets_links(file_world):
    error = await refusal(
        file_world.service.links(
            file_world.workspace.id,
            ["/workspace/a"],
            user=file_world.stranger,
            organization_id=file_world.org.id,
        )
    )
    assert (error.status, error.code) == (404, "workspace_not_found")
    assert file_world.accessor.commands == []


@pytest.mark.parametrize(
    "answer",
    [
        ExecResult(1, "Traceback (most recent call last)"),
        ExecResult(0, "[]"),
        ExecResult(0, '{"type": "file"}'),
    ],
)
async def test_unusable_stat_answers_mean_the_workspace_did_not_answer(
    file_world, answer
):
    service, _ = scripted(answer)
    error = await refusal(links(file_world, "/workspace/a", service=service))
    assert (error.status, error.code) == (503, "workspace_unavailable")


async def test_guest_lookup_failures_map_to_refusals(file_world):
    service, _ = scripted(RunnerOfflineError("r-1"))
    error = await refusal(links(file_world, "/workspace/a", service=service))
    assert (error.status, error.code) == (503, "runner_offline")


async def test_each_kind_of_entry_gets_its_links(file_world):
    service, _ = scripted(
        stat_answer(
            {"type": "file", "size": 0, "mtime": 5},
            {"type": "file", "size": 10, "mtime": 6},
            {"type": "directory", "size": 4096, "mtime": 7},
            "garbage",
            {"error": "unsupported"},
            {"error": "made-up"},
        )
    )
    empty, video, folder, garbage, pipe, unknown = await links(
        file_world,
        "/workspace/empty.png",
        "/workspace/clip.mp4",
        "/workspace/docs",
        "/workspace/odd",
        "/workspace/pipe",
        "/workspace/new",
        service=service,
    )
    assert (empty.kind, empty.thumbnail_url) == ("image", "")
    assert empty.content_url.endswith("/empty.png?v=0-5")
    assert video.kind == "video"
    assert video.thumbnail_url.startswith("/workspace-files/thumbnail/")
    assert video.thumbnail_url.endswith("?v=10-6")
    assert (folder.type, folder.size, folder.content_url) == ("directory", 0, "")
    assert folder.mime_type == "application/gzip"
    assert folder.download_url.endswith("/docs.tar.gz?v=0-7&download=1")
    assert garbage.error == "file_unreadable"
    assert pipe.error == "unsupported_file"
    assert unknown.error == "file_unreadable"


async def test_read_links_carry_the_owner_scope(file_world):
    (file_world.root / "a.txt").write_text("x")
    (link,) = await links(file_world, "/workspace/a.txt")
    token = link.content_url.split("/")[3]
    claims = tokens.verify_token(token, "read")
    assert claims is not None
    assert (claims.user_id, claims.organization_id, claims.workspace_id) == (
        file_world.owner.id,
        str(file_world.org.id),
        str(file_world.workspace.id),
    )
    assert claims.path == "/workspace/a.txt"


# -- Git sides ------------------------------------------------------------


def git_side(revision: str, path: str = "img/logo.png") -> GitFileSide:
    return GitFileSide(repo_path="/workspace/repo", path=path, revision=revision)


async def git_link(world: FileWorld, side: GitFileSide, service) -> transfers.FileLink:
    found = await service.git_link(world.workspace.id, side, **owner_of(world))
    (link,) = found.files
    return link


@pytest.mark.parametrize(
    ("revision", "name"),
    [
        ("index", ":0:img/logo.png"),
        ("head", "HEAD:img/logo.png"),
        ("abc1234", "abc1234:img/logo.png"),
    ],
)
async def test_git_sides_link_the_blob_they_name(file_world, revision, name):
    service, guest = scripted(ExecResult(0, f"OK {OBJECT_ID} 12\n"))
    link = await git_link(file_world, git_side(revision), service)
    assert guest.commands[0][-2:] == ["/workspace/repo", name]
    assert (link.path, link.size, link.object_id) == (
        "/workspace/repo/img/logo.png",
        12,
        OBJECT_ID,
    )
    assert link.content_url.endswith(f"/logo.png?v={OBJECT_ID}")
    assert link.thumbnail_url == ""
    claims = tokens.verify_token(link.content_url.split("/")[3], "blob")
    assert claims is not None
    assert (claims.repo, claims.object_id) == ("/workspace/repo", OBJECT_ID)


async def test_the_worktree_side_is_the_file_on_disk(file_world):
    service, guest = scripted(stat_answer({"type": "file", "size": 3, "mtime": 9}))
    link = await git_link(file_world, git_side("worktree"), service)
    assert guest.commands[0][0] == "python3"
    assert (link.object_id, link.size) == ("", 3)


async def test_a_side_without_the_file_is_a_missing_link(file_world):
    service, _ = scripted(ExecResult(0, "ERR missing\n"))
    link = await git_link(file_world, git_side("head"), service)
    assert (link.error, link.content_url) == ("file_not_found", "")


@pytest.mark.parametrize(
    "answer",
    [
        ExecResult(0, "ERR unavailable\n"),
        ExecResult(0, "OK not-an-object 12\n"),
        ExecResult(0, f"OK {OBJECT_ID} big\n"),
        ExecResult(128, "fatal: not a git repository\n"),
    ],
)
async def test_unusable_git_answers_mean_the_workspace_did_not_answer(
    file_world, answer
):
    service, _ = scripted(answer)
    error = await refusal(git_link(file_world, git_side("head"), service))
    assert (error.status, error.code) == (503, "workspace_unavailable")


@pytest.mark.parametrize(
    "side",
    [
        GitFileSide(repo_path="/etc", path="a", revision="head"),
        GitFileSide(repo_path="/workspace/repo", path="../a", revision="head"),
        GitFileSide(repo_path="/workspace/repo", path="a", revision="main"),
    ],
)
async def test_invalid_git_sides_are_refused_before_the_guest(file_world, side):
    service, guest = scripted()
    error = await refusal(git_link(file_world, side, service))
    assert (error.status, error.code) == (400, "invalid_path")
    assert guest.commands == []


async def test_only_the_owner_gets_git_links(file_world):
    service, guest = scripted()
    error = await refusal(
        service.git_link(
            file_world.workspace.id,
            git_side("head"),
            user=file_world.stranger,
            organization_id=file_world.org.id,
        )
    )
    assert error.code == "workspace_not_found"
    assert guest.commands == []


# -- Uploads --------------------------------------------------------------


def target(**changes: Any) -> tokens.UploadTarget:
    base = tokens.UploadTarget("/workspace/in/../up", "a.txt", 3, "rename")
    return replace(base, **changes)


async def upload_claims(
    world: FileWorld, upload: tokens.UploadTarget
) -> tokens.FileLinkClaims:
    link = await world.service.create_upload(
        world.workspace.id, upload, **owner_of(world)
    )
    claims = tokens.verify_token(link.upload_url.rsplit("/", 1)[1], "upload")
    assert claims is not None
    return claims


async def body_of(*chunks: bytes) -> AsyncIterator[bytes]:
    for chunk in chunks:
        yield chunk


async def test_upload_links_carry_the_checked_target(file_world):
    link = await file_world.service.create_upload(
        file_world.workspace.id, target(), **owner_of(file_world)
    )
    assert link.max_bytes == transfers.FILE_TRANSFER_MAX_BYTES
    claims = await upload_claims(file_world, target(conflict="replace"))
    assert (claims.path, claims.filename, claims.size, claims.conflict) == (
        "/workspace/up",
        "a.txt",
        3,
        "replace",
    )


@pytest.mark.parametrize(
    ("changes", "status", "code"),
    [
        ({"directory": "/srv/up"}, 400, "invalid_path"),
        ({"filename": "../a"}, 400, "invalid_filename"),
        ({"size": -1}, 400, "invalid_size"),
        ({"size": transfers.FILE_TRANSFER_MAX_BYTES + 1}, 413, "file_too_large"),
        ({"conflict": "merge"}, 400, "invalid_conflict"),
    ],
)
async def test_upload_targets_are_checked_before_the_owner(
    file_world, changes, status, code
):
    error = await refusal(
        file_world.service.create_upload(
            file_world.workspace.id,
            target(**changes),
            user=file_world.stranger,
            organization_id=file_world.org.id,
        )
    )
    assert (error.status, error.code) == (status, code)


async def test_uploads_write_exactly_the_announced_bytes(file_world):
    claims = await upload_claims(file_world, target(size=6))
    result = await file_world.service.upload(
        claims, body_of(b"abc", b"def"), content_length=6
    )
    assert result.size == 6
    assert result.path == f"{file_world.root}/up/a.txt"
    assert (file_world.root / "up" / "a.txt").read_bytes() == b"abcdef"


@pytest.mark.parametrize(
    ("chunks", "content_length", "code"),
    [
        ((b"abc",), 4, "size_mismatch"),
        ((b"ab", b"cd"), None, "size_mismatch"),
        ((b"ab",), None, "upload_incomplete"),
    ],
)
async def test_bodies_that_differ_from_the_announced_size_write_nothing(
    file_world, chunks, content_length, code
):
    claims = await upload_claims(file_world, target())
    error = await refusal(
        file_world.service.upload(
            claims, body_of(*chunks), content_length=content_length
        )
    )
    assert (error.status, error.code) == (400, code)
    assert [path for path in file_world.root.rglob("*") if path.is_file()] == []


async def test_guest_refusals_of_uploads_name_the_reason(file_world):
    (file_world.root / "up").write_text("a file, not a folder")
    claims = await upload_claims(file_world, target())
    error = await refusal(
        file_world.service.upload(claims, body_of(b"abc"), content_length=3)
    )
    assert (error.status, error.code) == (409, "not_directory")


class RefusingGuest(WorkspaceByteStream):
    """A guest that stops reading its stdin at the first chunk, then answers."""

    def __init__(self) -> None:
        super().__init__("ws", "upload")
        self.sends = 0
        self.eof_sent = False
        self.answer = [b"ERR not_directory\n"]

    async def send(self, data: bytes) -> None:
        self.sends += 1
        raise StreamClosedError("guest exited")

    async def send_eof(self) -> None:
        self.eof_sent = True

    async def receive(self) -> bytes:
        return self.answer.pop(0) if self.answer else b""

    async def aclose(self) -> None:
        return None

    async def wait_closed(self) -> int | None:
        return 1


async def test_a_guest_that_stops_reading_gets_no_more_chunks_but_answers():
    guest = RefusingGuest()
    size = 3 * WorkspaceByteStream.MAX_CHUNK_SIZE

    answer = await file_services._send_upload(guest, body_of(b"x" * size), size)

    assert answer == b"ERR not_directory\n"
    assert guest.sends == 1
    assert not guest.eof_sent


async def test_upload_links_stop_working_for_former_owners(file_world):
    claims = await upload_claims(file_world, target())
    stranger_claims = replace(claims, user_id=file_world.stranger.id)
    error = await refusal(
        file_world.service.upload(stranger_claims, body_of(b"abc"), content_length=3)
    )
    assert (error.status, error.code) == (404, "file_not_found")
    assert file_world.accessor.streams == []


async def test_links_with_malformed_ids_are_invalid(file_world):
    claims = await upload_claims(file_world, target())
    error = await refusal(
        file_world.service.authorize(replace(claims, workspace_id="not-a-uuid"))
    )
    assert (error.status, error.code) == (404, "link_invalid")


# -- Downloads ------------------------------------------------------------


async def read_claims(world: FileWorld, path: str) -> tokens.FileLinkClaims:
    (link,) = await links(world, path)
    url = link.content_url or link.download_url
    claims = tokens.verify_token(url.split("/")[3], "read")
    assert claims is not None
    return claims


async def read_body(transfer: transfers.FileTransfer) -> bytes:
    assert transfer.body is not None
    try:
        return b"".join([chunk async for chunk in transfer.body])
    finally:
        await transfer.close()


async def test_content_streams_files_and_ranges_with_their_etag(file_world):
    path = file_world.root / "a.txt"
    path.write_bytes(b"0123456789")
    claims = await read_claims(file_world, "/workspace/a.txt")
    whole = await file_world.service.open_content(claims, byte_range=None)
    version = f"10-{int(path.stat().st_mtime)}"
    assert (whole.status, whole.etag, whole.filename) == (200, version, "a.txt")
    assert await read_body(whole) == b"0123456789"
    part = await file_world.service.open_content(claims, byte_range=(2, 4, None))
    assert (part.first, part.last, part.length) == (2, 4, 3)
    assert await read_body(part) == b"234"
    head = await file_world.service.open_content(claims, byte_range=None, head=True)
    assert head.body is None
    await head.close()
    same = await file_world.service.open_content(
        claims, byte_range=None, if_none_match=version
    )
    assert (same.status, same.etag, same.body) == (304, version, None)
    await same.close()


async def test_unsatisfiable_ranges_name_the_size(file_world):
    (file_world.root / "a.txt").write_bytes(b"0123456789")
    claims = await read_claims(file_world, "/workspace/a.txt")
    error = await refusal(
        file_world.service.open_content(claims, byte_range=(20, None, None))
    )
    assert (error.status, error.code, error.size) == (416, "range_not_satisfiable", 10)


async def test_folders_stream_as_archives_but_never_in_ranges(file_world):
    (file_world.root / "docs").mkdir()
    (file_world.root / "docs" / "a.txt").write_text("x")
    claims = await read_claims(file_world, "/workspace/docs")
    archive = await file_world.service.open_content(claims, byte_range=None)
    assert (archive.filename, archive.ranged) == ("docs.tar.gz", False)
    assert archive.media.content_type == "application/gzip"
    assert (await read_body(archive))[:2] == b"\x1f\x8b"
    error = await refusal(
        file_world.service.open_content(claims, byte_range=(0, 1, None))
    )
    assert (error.status, error.code) == (409, "is_directory")


async def test_transfer_slots_are_released_after_close_and_refusals(
    file_world, monkeypatch
):
    monkeypatch.setattr(transfers, "STREAMS_PER_WORKSPACE", 1)
    monkeypatch.setattr(transfers, "STREAM_WAIT_SECONDS", 0.05)
    (file_world.root / "a.png").write_bytes(png_bytes())
    claims = await read_claims(file_world, "/workspace/a.png")
    (file_world.root / "a.png").unlink()
    for _ in range(2):
        missing = await refusal(
            file_world.service.open_content(claims, byte_range=None)
        )
        assert missing.code == "file_not_found"
    (file_world.root / "a.png").write_bytes(png_bytes())
    first = await file_world.service.open_content(claims, byte_range=None)
    busy = await refusal(file_world.service.open_content(claims, byte_range=None))
    assert busy.code == "workspace_busy"
    await read_body(first)
    second = await file_world.service.open_content(claims, byte_range=None)
    assert await read_body(second) == png_bytes()


async def test_downloads_stop_working_for_former_owners(file_world):
    (file_world.root / "a.txt").write_text("secret")
    claims = await read_claims(file_world, "/workspace/a.txt")
    error = await refusal(
        file_world.service.open_content(
            replace(claims, user_id=file_world.stranger.id), byte_range=None
        )
    )
    assert error.code == "file_not_found"


async def share(world: FileWorld, sharing: WorkspaceSharing) -> None:
    await sync_to_async(Workspace.objects.filter(id=world.workspace.id).update)(
        sharing=sharing
    )


async def test_members_use_files_of_workspaces_shared_for_use(file_world):
    (file_world.root / "a.txt").write_text("shared")
    member = {"user": file_world.stranger, "organization_id": file_world.org.id}
    await share(file_world, WorkspaceSharing.PREVIEWS)
    refused = await refusal(
        file_world.service.links(
            file_world.workspace.id, ["/workspace/a.txt"], **member
        )
    )
    assert (refused.status, refused.code) == (404, "workspace_not_found")

    await share(file_world, WorkspaceSharing.USE)
    found = await file_world.service.links(
        file_world.workspace.id, ["/workspace/a.txt"], **member
    )
    (link,) = found.files
    url = link.content_url or link.download_url
    claims = tokens.verify_token(url.split("/")[3], "read")
    assert claims is not None
    assert claims.user_id == file_world.stranger.id
    assert (
        await read_body(await file_world.service.open_content(claims, byte_range=None))
        == b"shared"
    )

    # Revoking the share ends the member's links at their next request.
    await share(file_world, WorkspaceSharing.PREVIEWS)
    error = await refusal(file_world.service.open_content(claims, byte_range=None))
    assert (error.status, error.code) == (404, "file_not_found")
    owners = await read_claims(file_world, "/workspace/a.txt")
    assert (
        await read_body(await file_world.service.open_content(owners, byte_range=None))
        == b"shared"
    )
