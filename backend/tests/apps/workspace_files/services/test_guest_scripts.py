"""Guest commands that stat, stream, archive and write workspace files.

The commands run locally with ``/workspace`` mapped to a temporary folder
(``LocalAccessor``), so each answer line is the real script's.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import tarfile
from pathlib import Path

import pytest

from apps.workspace_files.services import guest_scripts
from apps.workspace_files.services.guest_scripts import ReadWindow
from tests.apps.workspace_files.conftest import LocalAccessor, run_in_guest

MAXIMUM = 1024


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "workspace"
    folder.mkdir()
    return folder


async def guest(
    root: Path, argv: list[str], stdin: bytes = b"", *, hide_ffmpeg: bool = False
) -> tuple[str, bytes]:
    """Run a guest command; return its header line and the payload after it."""
    stream = await LocalAccessor(root, hide_ffmpeg=hide_ffmpeg)._open(argv)
    if stdin:
        await stream.send(stdin)
    await stream.send_eof()
    output = b""
    while chunk := await stream.receive():
        output += chunk
    await stream.aclose()
    header, _, payload = output.partition(b"\n")
    return header.decode(), payload


def window(
    first: int | None = None,
    last: int | None = None,
    suffix: int | None = None,
    *,
    maximum: int = MAXIMUM,
    etag: str = "",
    if_range: str = "",
) -> ReadWindow:
    return ReadWindow(
        first, last, suffix, maximum=maximum, etag=etag, if_range=if_range
    )


async def read(
    root: Path, path: str, view: ReadWindow | None = None
) -> tuple[str, bytes]:
    return await guest(root, guest_scripts.read_command(path, view or window()))


def mtime(path: Path) -> int:
    return int(path.stat().st_mtime)


# -- Stat -----------------------------------------------------------------


def test_stat_describes_files_folders_and_refusals(root):
    (root / "a.txt").write_text("hello")
    (root / "docs").mkdir()
    (root / "outside").symlink_to("/etc")
    os.mkfifo(root / "pipe")
    output = run_in_guest(
        root,
        *guest_scripts.stat_command(
            [
                "/workspace/a.txt",
                "/workspace/docs",
                "/workspace/missing",
                "/workspace/outside",
                "/workspace/pipe",
                "/workspace/a.txt/child",
            ]
        ),
    )
    entries = json.loads(output)
    assert entries == [
        {"type": "file", "size": 5, "mtime": mtime(root / "a.txt")},
        {
            "type": "directory",
            "size": (root / "docs").stat().st_size,
            "mtime": mtime(root / "docs"),
        },
        {"error": "missing"},
        {"error": "outside"},
        {"error": "unsupported"},
        {"error": "missing"},
    ]


# -- Read -----------------------------------------------------------------


async def test_read_streams_a_whole_file_after_its_header(root):
    (root / "a.txt").write_bytes(b"0123456789")
    header, payload = await read(root, "/workspace/a.txt")
    assert header == f"OK 10 {mtime(root / 'a.txt')} 0 9"
    assert payload == b"0123456789"


@pytest.mark.parametrize(
    ("view", "first", "last", "expected"),
    [
        (window(2, 5), 2, 5, b"2345"),
        (window(7), 7, 9, b"789"),
        (window(8, 50), 8, 9, b"89"),
        (window(suffix=3), 7, 9, b"789"),
        (window(suffix=30), 0, 9, b"0123456789"),
    ],
)
async def test_read_streams_byte_ranges(root, view, first, last, expected):
    (root / "a.txt").write_bytes(b"0123456789")
    header, payload = await read(root, "/workspace/a.txt", view)
    assert header == f"OK 10 {mtime(root / 'a.txt')} {first} {last}"
    assert payload == expected


@pytest.mark.parametrize("view", [window(10), window(suffix=0)])
async def test_unsatisfiable_ranges_name_the_size(root, view):
    (root / "a.txt").write_bytes(b"0123456789")
    assert await read(root, "/workspace/a.txt", view) == ("RANGE 10", b"")


async def test_a_matching_etag_answers_not_modified(root):
    (root / "a.txt").write_bytes(b"abc")
    version = f"3-{mtime(root / 'a.txt')}"
    assert await read(root, "/workspace/a.txt", window(etag=version)) == (
        f"NOTMOD 3 {mtime(root / 'a.txt')}",
        b"",
    )
    assert (await read(root, "/workspace/a.txt", window(etag="3-1")))[1] == b"abc"


async def test_a_range_of_another_version_selects_the_whole_file(root):
    (root / "a.txt").write_bytes(b"abc")
    version = f"3-{mtime(root / 'a.txt')}"
    for held, first in ((version, 1), ("9-1", 0)):
        for view in (window(1, if_range=held), window(suffix=2, if_range=held)):
            assert await read(root, "/workspace/a.txt", view) == (
                f"OK 3 {mtime(root / 'a.txt')} {first} 2",
                b"abc"[first:],
            )
    beyond = window(7, if_range="9-1")
    assert (await read(root, "/workspace/a.txt", beyond))[1] == b"abc"


async def test_an_empty_file_has_a_header_and_no_payload(root):
    (root / "empty").write_bytes(b"")
    assert await read(root, "/workspace/empty") == (
        f"OK 0 {mtime(root / 'empty')} 0 -1",
        b"",
    )


async def test_read_refuses_large_files_folders_and_paths_outside(root):
    (root / "big").write_bytes(b"x" * 11)
    (root / "docs").mkdir()
    (root / "escape").symlink_to("/etc/hostname")
    assert await read(root, "/workspace/big", window(maximum=10)) == (
        "ERR too_large 11",
        b"",
    )
    assert await read(root, "/workspace/docs") == ("ERR directory", b"")
    assert await read(root, "/workspace/escape") == ("ERR outside", b"")
    assert await read(root, "/workspace/missing") == ("ERR missing", b"")


# -- Archive --------------------------------------------------------------


async def test_archive_packs_a_folder_with_its_exact_size(root):
    (root / "project" / "src").mkdir(parents=True)
    (root / "project" / "src" / "main.py").write_text("print('hi')\n")
    header, payload = await guest(
        root, guest_scripts.archive_command("/workspace/project", 1024 * 1024)
    )
    words = header.split()
    assert words[0] == "OK"
    assert int(words[1]) == len(payload)
    assert words[3:] == ["0", str(len(payload) - 1)]
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(payload))) as archive:
        assert "project/src/main.py" in archive.getnames()


async def test_archive_refuses_files_and_archives_above_the_limit(root):
    (root / "a.txt").write_text("x")
    (root / "big").mkdir()
    (root / "big" / "noise.bin").write_bytes(os.urandom(4096))
    assert await guest(
        root, guest_scripts.archive_command("/workspace/a.txt", 1024)
    ) == (
        "ERR unsupported",
        b"",
    )
    # The file-size limit (blocks of 512 bytes) stops tar at 1536 bytes.
    assert await guest(root, guest_scripts.archive_command("/workspace/big", 1024)) == (
        "ERR too_large 1536",
        b"",
    )


# -- Write ----------------------------------------------------------------


async def write(
    root: Path, directory: str, name: str, data: bytes, *, conflict: str = "rename"
) -> tuple[str, bytes]:
    return await guest(
        root, guest_scripts.write_command(directory, name, len(data), conflict), data
    )


async def test_writes_create_folders_and_rename_on_conflict(root):
    assert await write(root, "/workspace/new/dir", "a.txt", b"one") == (
        "OK 3",
        f"{root}/new/dir/a.txt\n".encode(),
    )
    assert (await write(root, "/workspace/new/dir", "a.txt", b"two"))[1] == (
        f"{root}/new/dir/a_1.txt\n".encode()
    )
    assert (await write(root, "/workspace/new/dir", "README", b"x"))[1].endswith(
        b"/README\n"
    )
    assert (await write(root, "/workspace/new/dir", "README", b"y"))[1].endswith(
        b"/README_1\n"
    )
    assert (root / "new" / "dir" / "a.txt").read_bytes() == b"one"
    assert (root / "new" / "dir" / "a_1.txt").read_bytes() == b"two"
    assert oct((root / "new" / "dir" / "a.txt").stat().st_mode)[-3:] == "644"


async def test_the_same_file_sent_again_stays_one_file(root):
    (root / "a.txt").write_bytes(b"old")
    first = await write(root, "/workspace", "a.txt", b"new")
    assert first == ("OK 3", f"{root}/a_1.txt\n".encode())
    assert await write(root, "/workspace", "a.txt", b"new") == first
    assert sorted(path.name for path in root.iterdir()) == ["a.txt", "a_1.txt"]


async def test_folders_and_links_of_the_name_are_kept(root):
    (root / "docs").mkdir()
    (root / "docs_1").symlink_to("docs")
    (root / "docs_2").symlink_to("target")
    (root / "target").write_bytes(b"x")
    assert await write(root, "/workspace", "docs", b"x") == (
        "OK 1",
        f"{root}/docs_3\n".encode(),
    )
    assert list((root / "docs").iterdir()) == []


async def test_replace_overwrites_but_never_a_folder(root):
    (root / "a.txt").write_bytes(b"old")
    (root / "docs").mkdir()
    assert (await write(root, "/workspace", "a.txt", b"new", conflict="replace"))[
        0
    ] == "OK 3"
    assert (root / "a.txt").read_bytes() == b"new"
    assert await write(root, "/workspace", "docs", b"x", conflict="replace") == (
        "ERR is_directory",
        b"",
    )


async def test_a_short_upload_leaves_no_file_behind(root):
    command = guest_scripts.write_command("/workspace", "a.txt", 10, "rename")
    assert await guest(root, command, b"short") == ("ERR incomplete 5", b"")
    assert list(root.iterdir()) == []


async def test_writes_outside_the_workspace_or_below_a_file_are_refused(root):
    (root / "file").write_text("x")
    assert await write(root, "/workspace/../elsewhere", "a.txt", b"x") == (
        "ERR outside",
        b"",
    )
    assert await write(root, "/workspace/file", "a.txt", b"x") == (
        "ERR not_directory",
        b"",
    )
    assert sorted(path.name for path in root.iterdir()) == ["file"]


# -- Git ------------------------------------------------------------------


@pytest.fixture
def repo(root: Path) -> dict[str, str]:
    folder = root / "repo"
    (folder / "src").mkdir(parents=True)
    git = ["git", "-C", "/workspace/repo", "-c", "user.name=T", "-c", "user.email=t@x"]
    run_in_guest(root, *git, "init", "-q")
    (folder / "src" / "a.txt").write_bytes(b"0123456789")
    run_in_guest(root, *git, "add", ".")
    run_in_guest(root, *git, "commit", "-q", "-m", "a")
    return {
        name: run_in_guest(root, *git, "rev-parse", f"HEAD:{name}")
        for name in ("src/a.txt", "src")
    }


async def test_git_stat_names_the_blob_and_its_size(root, repo):
    oid = repo["src/a.txt"]
    stat = guest_scripts.git_stat_command
    assert await guest(root, stat("/workspace/repo", "HEAD:src/a.txt")) == (
        f"OK {oid} 10",
        b"",
    )
    assert (await guest(root, stat("/workspace/repo", ":0:src/a.txt")))[
        0
    ] == f"OK {oid} 10"
    assert await guest(root, stat("/workspace/repo", "HEAD:src/none")) == (
        "ERR missing",
        b"",
    )
    assert await guest(root, stat("/workspace/repo", "HEAD:src")) == (
        "ERR unsupported",
        b"",
    )
    assert await guest(root, stat("/workspace/nope", "HEAD:a")) == ("ERR missing", b"")
    (root / "escape").symlink_to("/etc")
    assert await guest(root, stat("/workspace/escape", "HEAD:a")) == (
        "ERR outside",
        b"",
    )


async def test_git_read_streams_blobs_ranges_and_not_modified(root, repo):
    oid = repo["src/a.txt"]
    read_blob = guest_scripts.git_read_command
    assert await guest(root, read_blob("/workspace/repo", oid, window())) == (
        "OK 10 0 0 9",
        b"0123456789",
    )
    assert await guest(root, read_blob("/workspace/repo", oid, window(3, 4))) == (
        "OK 10 0 3 4",
        b"34",
    )
    assert await guest(root, read_blob("/workspace/repo", oid, window(etag=oid))) == (
        "NOTMOD 10 0",
        b"",
    )
    for held, rest in ((oid, b"789"), ("0" * 40, b"0123456789")):
        view = window(7, if_range=held)
        assert (await guest(root, read_blob("/workspace/repo", oid, view)))[1] == rest
    assert await guest(root, read_blob("/workspace/repo", oid, window(maximum=5))) == (
        "ERR too_large 10",
        b"",
    )
    tree = repo["src"]
    assert await guest(root, read_blob("/workspace/repo", tree, window())) == (
        "ERR missing",
        b"",
    )


# -- Thumbnails -----------------------------------------------------------


async def test_thumbnails_of_folders_and_without_ffmpeg_are_refused(root):
    (root / "docs").mkdir()
    (root / "a.png").write_bytes(b"not really")
    thumbnail = guest_scripts.thumbnail_command
    assert await guest(root, thumbnail("/workspace/docs", 64)) == (
        "ERR unsupported",
        b"",
    )
    assert await guest(root, thumbnail("/workspace/a.png", 64), hide_ffmpeg=True) == (
        "ERR no_ffmpeg",
        b"",
    )


def test_thumbnail_arguments_encode_edge_and_seek():
    assert guest_scripts.thumbnail_command("/workspace/v.mp4", 64, 1.5)[-3:] == [
        "/workspace/v.mp4",
        "64",
        "1.5",
    ]
    assert guest_scripts.thumbnail_command("/workspace/a.png", 64)[-1] == "-"


def test_read_windows_encode_absent_numbers_as_dashes():
    assert window().args() == ["-", "-", "-", str(MAXIMUM), "-", "-"]
    assert window(0, 9, etag="1-2", if_range="3-4").args() == [
        "0",
        "9",
        "-",
        str(MAXIMUM),
        "1-2",
        "3-4",
    ]
