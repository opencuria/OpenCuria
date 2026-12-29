"""The way to a release, its signature, its download and its archive."""

from __future__ import annotations

import tarfile
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer

from src.services import releases
from src.services.releases import (
    ReleaseDownload,
    ReleaseError,
    ReleasePointer,
    ReleaseServer,
    holds_release,
    is_signed,
    load_release_keys,
    next_version,
    released_version,
    unpack_release,
)
from src.versions import Version
from tests.support.releases import FILES, ReleaseHost, pack, release_archive, tar_file

_V = Version.parse


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> ReleaseHost:
    monkeypatch.setattr(releases, "_PAUSE", 0.0)
    return ReleaseHost()


@pytest.fixture
def keys(host: ReleaseHost, tmp_path: Path) -> list[releases.Ed25519PublicKey]:
    host.write_keys(tmp_path / "keys")
    return load_release_keys(tmp_path / "keys")


@pytest_asyncio.fixture
async def server(host: ReleaseHost) -> AsyncIterator[ReleaseServer]:
    async with TestServer(host.application()) as running:
        address = str(running.make_url("")).rstrip("/")
        yield ReleaseServer(pointers=address, files=f"{address}/")


# -- versions and the way to one ---------------------------------------------------


@pytest.mark.parametrize("text", ["1.44", "1.45-dev.7", "10.0"])
def test_versions_of_releases(text: str) -> None:
    assert str(released_version(text)) == text


@pytest.mark.parametrize(
    "text",
    ["", "1.44 ", "01.44", "1.44.1", "main", "0.0-local", "../1.44", "1.44\n", 1.44],
)
def test_anything_else_is_no_version_of_a_release(text: object) -> None:
    with pytest.raises(ValueError, match="not the version"):
        released_version(text)


def _pointer(
    stops: tuple[str, ...] = (), withdrawn: tuple[str, ...] = ()
) -> ReleasePointer:
    return ReleasePointer.model_validate(
        {"schema": 1, "version": "1.50", "stops": stops, "withdrawn": withdrawn}
    )


@pytest.mark.parametrize(
    ("stops", "target", "step"),
    [
        ((), "1.46", "1.46"),
        ((), "2.0", "2.0"),
        (("1.40", "1.43", "1.46", "1.47"), "1.46", "1.46"),
        (("1.45", "1.44"), "1.46", "1.44"),
        (("2.0",), "3.1", "2.0"),
    ],
)
def test_the_first_stop_on_the_way_comes_next(
    stops: tuple[str, ...], target: str, step: str
) -> None:
    assert next_version(_V("1.43"), _V(target), _pointer(stops)) == _V(step)


@pytest.mark.parametrize(
    ("pointer", "target", "reason"),
    [
        (_pointer(withdrawn=("1.46",)), "1.46", "1.46 was withdrawn"),
        (
            _pointer(("1.44",), ("1.44",)),
            "1.46",
            "requires 1.44 first, which was withdrawn",
        ),
        (_pointer(), "3.0", "3.0 skips a major version after 1.43"),
        (_pointer(("3.0",)), "3.1", "3.0 skips a major version after 1.43"),
    ],
)
def test_a_way_that_leads_nowhere_safe(
    pointer: ReleasePointer, target: str, reason: str
) -> None:
    with pytest.raises(ReleaseError, match=reason):
        next_version(_V("1.43"), _V(target), pointer)


# -- downloads ---------------------------------------------------------------------


async def test_a_pointer_belongs_to_the_channel_of_the_target(
    host: ReleaseHost, server: ReleaseServer
) -> None:
    host.point("main", "1.44", stops=["1.40"], withdrawn=["1.41"], later=["new"])
    host.point("dev", "1.45-dev.7")

    pointer = await server.pointer(_V("1.44"))

    assert (pointer.stops, pointer.withdrawn) == ((_V("1.40"),), (_V("1.41"),))
    assert (await server.pointer(_V("1.45-dev.3"))).version == _V("1.45-dev.7")


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (b"<html>", "does not understand"),
        (b'{"schema": 1, "version": "newest"}', "does not understand"),
        (b'{"schema": 1, "version": "1.44", "stops": ["x"]}', "does not understand"),
        (b'{"schema": 2, "version": "1.44"}', "needs a newer runner"),
        (b'{"schema": 1, "version": "1.45-dev.7"}', "one of another channel"),
        (
            b'{"schema": 1, "version": "1.46", "stops": ["1.45-dev.7"]}',
            "one of another channel",
        ),
        (b" " * (64 * 1024 + 1), "larger than expected"),
        (None, r"has no main.json \(status 404\)"),
    ],
)
async def test_a_pointer_nobody_can_follow(
    host: ReleaseHost, server: ReleaseServer, text: bytes | None, reason: str
) -> None:
    if text is not None:
        host.files["main.json"] = text
    with pytest.raises(ReleaseError, match=reason):
        await server.pointer(_V("1.44"))


async def test_a_bad_moment_is_tried_again(
    host: ReleaseHost, server: ReleaseServer
) -> None:
    host.point("main", "1.44")

    def fail_twice(_path: str) -> None:
        if len(host.requests) < 3:
            raise web.HTTPServiceUnavailable

    host.before = fail_twice
    assert (await server.pointer(_V("1.44"))).version == _V("1.44")

    host.before = lambda _path: (_ for _ in ()).throw(web.HTTPBadGateway())
    with pytest.raises(ReleaseError, match="could not be downloaded"):
        await server.pointer(_V("1.44"))
    assert len(host.requests) == 6


async def test_a_signed_release_is_downloaded(
    host: ReleaseHost,
    server: ReleaseServer,
    keys: list[releases.Ed25519PublicKey],
) -> None:
    host.publish("1.44", commit="abc")

    release = await server.download(_V("1.44"), keys)

    assert release.archive == host.files["v1.44/opencuria-1.44.tar.gz"]
    assert is_signed(release.document, release.signature, keys)


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        ("signature", "The signature of OpenCuria 1.44 is not valid"),
        ("document", "The signature of OpenCuria 1.44 is not valid"),
        ("other key", "The signature of OpenCuria 1.44 is not valid"),
        ("archive", "does not match the signed release"),
        ("longer archive", "larger than expected"),
        ("other version", "belong to 1.40"),
        ("no archive", "lists no usable archive"),
        ("huge archive", "lists no usable archive"),
        ("later layout", "needs a newer runner"),
    ],
)
async def test_a_release_that_is_not_right_is_refused(
    host: ReleaseHost,
    server: ReleaseServer,
    keys: list[releases.Ed25519PublicKey],
    damage: str,
    reason: str,
) -> None:
    host.publish("1.44")
    archive = "v1.44/opencuria-1.44.tar.gz"
    entry = {"sha256": "0" * 64, "size": 2**40}
    if damage == "signature":
        host.files["v1.44/release.json.sig"] = b"bm90IGEgc2lnbmF0dXJl\n"
    elif damage == "document":
        host.files["v1.44/release.json"] += b" "
    elif damage == "other key":
        host.key = ReleaseHost().key
        host.sign("1.44")
    elif damage == "archive":
        content = host.files[archive]
        host.files[archive] = content[:-1] + bytes([content[-1] ^ 1])
    elif damage == "longer archive":
        host.files[archive] += b"0"
    elif damage == "other version":
        host.publish("1.44", version="1.40")
    elif damage == "no archive":
        host.publish("1.44", files={})
    elif damage == "huge archive":
        host.publish("1.44", files={"opencuria-1.44.tar.gz": entry})
    else:
        host.publish("1.44", schema=2)
    with pytest.raises(ReleaseError, match=reason):
        await server.download(_V("1.44"), keys)


async def test_without_a_valid_signature_no_archive_is_requested(
    host: ReleaseHost, server: ReleaseServer
) -> None:
    host.publish("1.44")
    with pytest.raises(ReleaseError, match="not valid"):
        await server.download(_V("1.44"), [])
    assert host.requests == ["v1.44/release.json", "v1.44/release.json.sig"]


@pytest.mark.parametrize(
    "address", ["", "ftp://mirror", "https://user:secret@mirror", "https://a b"]
)
def test_addresses_of_this_host_that_lead_nowhere(address: str) -> None:
    with pytest.raises(ReleaseError, match="on this host is invalid"):
        ReleaseServer(pointers="https://mirror", files=address)


# -- archives ----------------------------------------------------------------------


def _download(archive: bytes) -> ReleaseDownload:
    return ReleaseDownload(_V("1.44"), b"{}", b"signature", archive)


def test_the_files_of_a_release_are_unpacked(tmp_path: Path) -> None:
    release = _download(release_archive("1.44"))

    unpack_release(release, tmp_path / "releases" / "1.44.partial")

    unpacked = tmp_path / "releases" / "1.44.partial"
    for name, content in FILES.items():
        assert (unpacked / name).read_bytes() == content
    modes = [
        (unpacked / name).stat().st_mode & 0o777
        for name in (".", "install.sh", "runner", "runner/src/main.py")
    ]
    assert modes == [0o755, 0o755, 0o755, 0o644]
    assert (unpacked / "release.json").read_bytes() == b"{}"
    assert (unpacked / "release.json.sig").read_bytes() == b"signature"


_INSTALLER = (tar_file("opencuria-1.44/install.sh", b"x"), b"x")


@pytest.mark.parametrize(
    "member",
    [
        tar_file("/etc/passwd"),
        tar_file("../outside"),
        tar_file("opencuria-1.44/../../outside"),
        tar_file("opencuria-1.44//etc/passwd"),
        tar_file("opencuria-1.40/file"),
        tar_file("opencuria-1.44", type=tarfile.REGTYPE),
        tar_file("opencuria-1.44/link", type=tarfile.SYMTYPE, linkname="/etc"),
        tar_file(
            "opencuria-1.44/link", type=tarfile.LNKTYPE, linkname="opencuria-1.44/x"
        ),
        tar_file("opencuria-1.44/pipe", type=tarfile.FIFOTYPE),
        tar_file("opencuria-1.44/disk", type=tarfile.BLKTYPE, devmajor=8),
        tar_file("opencuria-1.44/install.sh"),
        tar_file("opencuria-1.44/install.sh/below"),
    ],
    ids=lambda member: f"{member.name} {member.type.decode()}",
)
def test_an_archive_with_anything_else_is_refused(
    tmp_path: Path, member: tarfile.TarInfo
) -> None:
    release = _download(pack(_INSTALLER, (member, b"")))
    with pytest.raises(ReleaseError, match="is not a valid release archive"):
        unpack_release(release, tmp_path / "new" / "1.44.partial")
    assert [path.name for path in tmp_path.iterdir()] == ["new"]
    assert [path.name for path in (tmp_path / "new").iterdir()] == ["1.44.partial"]


@pytest.mark.parametrize(
    "archive",
    [b"", b"no archive", release_archive("1.44")[:60], release_archive("1.44", {})],
    ids=["nothing", "something else", "cut off", "without files"],
)
def test_half_an_archive_is_refused(tmp_path: Path, archive: bytes) -> None:
    with pytest.raises(ReleaseError, match="is not a valid release archive"):
        unpack_release(_download(archive), tmp_path / "1.44.partial")


@pytest.mark.parametrize("limit", ["_UNPACKED_LIMIT", "_MEMBER_LIMIT"])
def test_an_archive_that_grows_without_end_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    monkeypatch.setattr(releases, limit, 1)
    with pytest.raises(ReleaseError, match="too large"):
        unpack_release(_download(release_archive("1.44")), tmp_path / "1.44.partial")


def test_files_that_are_there_are_a_release_only_when_signed(
    host: ReleaseHost, keys: list[releases.Ed25519PublicKey], tmp_path: Path
) -> None:
    host.publish("1.44")
    directory = tmp_path / "1.44"
    document, signature = (
        host.files[f"v1.44/{name}"] for name in ("release.json", "release.json.sig")
    )
    assert not holds_release(directory, _V("1.44"), keys)
    unpack_release(
        ReleaseDownload(_V("1.44"), document, signature, release_archive("1.44")),
        directory,
    )
    assert holds_release(directory, _V("1.44"), keys)
    assert not holds_release(directory, _V("1.45"), keys)
    assert not holds_release(directory, _V("1.44"), [])
    (directory / "install.sh").unlink()
    assert not holds_release(directory, _V("1.44"), keys)
