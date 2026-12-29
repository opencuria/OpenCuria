"""Signed releases of OpenCuria: the way to one, its download and its check.

Nothing that comes from the network is trusted: the pointer only chooses among
releases, and a release counts once one of the keys of the version that runs
now signed it. A ``ReleaseError`` tells an administrator who does not see this
host why there is no release to install; it names neither paths nor secrets.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import os
import re
import stat
import tarfile
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, TypeAlias, TypeVar

import aiohttp
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from src.versions import Version

#: What this runner understands of pointers and releases.
_SCHEMA = 1
_POINTER_LIMIT = 64 * 1024
_DOCUMENT_LIMIT = 256 * 1024
_SIGNATURE_LIMIT = 1024
#: The archive holds sources, a few megabytes; it is checked before it is unpacked.
_ARCHIVE_LIMIT = 64 * 1024 * 1024
_UNPACKED_LIMIT = 512 * 1024 * 1024
_MEMBER_LIMIT = 20_000
_ATTEMPTS = 3
_PAUSE = 2.0
_TIMEOUT = aiohttp.ClientTimeout(total=900, sock_connect=30, sock_read=60)
_ADDRESS = re.compile(r"https?://[A-Za-z0-9.:/_-]+")

DOCUMENT = "release.json"
SIGNATURE = "release.json.sig"

M = TypeVar("M", bound=BaseModel)


class ReleaseError(Exception):
    """Why a release cannot be installed here, for an administrator."""


def released_version(text: object) -> Version:
    """Read the version of a release; raise ``ValueError`` for anything else."""
    version = Version.parse(str(text))
    if version.is_development or str(version) != text:
        raise ValueError("not the version of a release")
    return version


_Released: TypeAlias = Annotated[Version, BeforeValidator(released_version)]


class _Document(BaseModel):
    """A document of the project; what a later version adds is ignored."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    layout: int = Field(alias="schema")
    version: _Released


class ReleasePointer(_Document):
    """The newest release of a channel, the stops on the way and what to avoid."""

    stops: tuple[_Released, ...] = ()
    withdrawn: tuple[_Released, ...] = ()


class _ReleaseFile(BaseModel):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(gt=0)


class _Release(_Document):
    files: dict[str, _ReleaseFile]


@dataclass(frozen=True)
class ReleaseDownload:
    """A release whose signature and archive are checked."""

    version: Version
    document: bytes
    signature: bytes
    archive: bytes


def _read(model: type[M], text: bytes, name: str) -> M:
    try:
        document = model.model_validate_json(text)
    except ValidationError as exc:
        raise ReleaseError(f"This runner does not understand the {name}") from exc
    return document


def next_version(
    installed: Version, target: Version, pointer: ReleasePointer
) -> Version:
    """Return the version to install next on the way to the newer *target*.

    That is the first stop in between, else the target. Nobody passes through a
    withdrawn version or leaves out a major one.
    """
    if target in pointer.withdrawn:
        raise ReleaseError(f"OpenCuria {target} was withdrawn")
    step = min(
        (stop for stop in pointer.stops if installed < stop < target), default=target
    )
    if step in pointer.withdrawn:
        raise ReleaseError(
            f"Updating to {target} requires {step} first, which was withdrawn"
        )
    if step.major > installed.major + 1:
        raise ReleaseError(
            f"{step} skips a major version after {installed}, and no stop is named"
        )
    return step


def load_release_keys(directory: Path) -> list[Ed25519PublicKey]:
    """Return the keys with which the project signs its releases."""
    keys = [load_pem_public_key(path.read_bytes()) for path in directory.glob("*.pem")]
    return [key for key in keys if isinstance(key, Ed25519PublicKey)]


def is_signed(
    document: bytes, signature: bytes, keys: Sequence[Ed25519PublicKey]
) -> bool:
    """Whether one of *keys* signed exactly these bytes."""
    try:
        raw = base64.b64decode(b"".join(signature.split()), validate=True)
    except ValueError:
        return False
    for key in keys:
        try:
            key.verify(raw, document)
        except InvalidSignature:
            continue
        return True
    return False


def holds_release(
    directory: Path, version: Version, keys: Sequence[Ed25519PublicKey]
) -> bool:
    """Whether *directory* is the signed release *version*, put there complete."""
    try:
        document = (directory / DOCUMENT).read_bytes()
        signature = (directory / SIGNATURE).read_bytes()
    except OSError:
        return False
    return (
        (directory / "install.sh").is_file()
        and is_signed(document, signature, keys)
        and _read(_Release, document, "release").version == version
    )


class ReleaseServer:
    """The downloads, from the addresses in this host's own settings."""

    def __init__(self, *, pointers: str, files: str) -> None:
        for address in (pointers, files):
            if not _ADDRESS.fullmatch(address):
                raise ReleaseError(
                    "The address of the releases on this host is invalid"
                )
        self._pointers = pointers.rstrip("/")
        self._files = files.rstrip("/")

    async def pointer(self, target: Version) -> ReleasePointer:
        """Return the pointer of the channel that *target* belongs to."""
        channel = "main" if target.preview is None else "dev"
        async with _session() as session:
            text = await _fetch(
                session, f"{self._pointers}/{channel}.json", _POINTER_LIMIT
            )
        pointer = _read(ReleasePointer, text, "list of releases")
        if pointer.layout != _SCHEMA:
            raise ReleaseError("The list of releases needs a newer runner")
        named = (pointer.version, *pointer.stops)
        if channel == "main" and any(version.preview is not None for version in named):
            raise ReleaseError("The list of releases names one of another channel")
        return pointer

    async def download(
        self, version: Version, keys: Sequence[Ed25519PublicKey]
    ) -> ReleaseDownload:
        """Return the release *version* once its signature and archive are right."""
        address = f"{self._files}/v{version}"
        async with _session() as session:
            document = await _fetch(session, f"{address}/{DOCUMENT}", _DOCUMENT_LIMIT)
            signature = await _fetch(
                session, f"{address}/{SIGNATURE}", _SIGNATURE_LIMIT
            )
            if not is_signed(document, signature, keys):
                raise ReleaseError(f"The signature of OpenCuria {version} is not valid")
            release = _read(_Release, document, f"release {version}")
            if release.layout != _SCHEMA:
                raise ReleaseError(f"The release {version} needs a newer runner")
            if release.version != version:
                raise ReleaseError(
                    f"The files of OpenCuria {version} belong to {release.version}"
                )
            name = f"opencuria-{version}.tar.gz"
            entry = release.files.get(name)
            if entry is None or entry.size > _ARCHIVE_LIMIT:
                raise ReleaseError(f"The release {version} lists no usable archive")
            archive = await _fetch(session, f"{address}/{name}", entry.size)
        if hashlib.sha256(archive).hexdigest() != entry.sha256:
            raise ReleaseError(
                f"The archive of OpenCuria {version} does not match the signed release"
            )
        return ReleaseDownload(version, document, signature, archive)


def _session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(timeout=_TIMEOUT, trust_env=True)


async def _fetch(session: aiohttp.ClientSession, url: str, limit: int) -> bytes:
    """Return what *url* holds, at most *limit* bytes; a bad moment is tried again."""
    name = url.rsplit("/", 1)[-1]
    for attempt in range(1, _ATTEMPTS + 1):
        try:
            return await _get(session, url, limit)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            if isinstance(exc, aiohttp.ClientResponseError) and exc.status < 500:
                raise ReleaseError(
                    f"The release server has no {name} (status {exc.status})"
                ) from exc
            if attempt == _ATTEMPTS:
                raise ReleaseError(
                    f"{name} could not be downloaded ({type(exc).__name__})"
                ) from exc
        await asyncio.sleep(_PAUSE * attempt)
    raise AssertionError("unreachable")


async def _get(session: aiohttp.ClientSession, url: str, limit: int) -> bytes:
    body = bytearray()
    async with session.get(url, raise_for_status=True) as response:
        passed = [hop.url.scheme for hop in (*response.history, response)]
        if url.startswith("https:") and set(passed) != {"https"}:
            raise ReleaseError("The release server redirected away from HTTPS")
        async for chunk in response.content.iter_chunked(64 * 1024):
            body += chunk
            if len(body) > limit:
                raise ReleaseError(f"{url.rsplit('/', 1)[-1]} is larger than expected")
    return bytes(body)


def unpack_release(release: ReleaseDownload, directory: Path) -> None:
    """Write the files of *release* into the new *directory*, onto the disk (blocking).

    Only plain files and directories below the release's own top directory: no
    links, no devices, no path that leads elsewhere, nothing twice.
    """
    directory.parent.mkdir(exist_ok=True)
    directory.mkdir()
    directory.chmod(0o755)
    top = f"opencuria-{release.version}"
    unpacked = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(release.archive), mode="r:gz") as archive:
            for count, member in enumerate(archive, start=1):
                unpacked += max(member.size, 0)
                if count > _MEMBER_LIMIT or unpacked > _UNPACKED_LIMIT:
                    raise ReleaseError(f"The archive of {release.version} is too large")
                _write_member(archive, member, top, directory)
    except (tarfile.TarError, zlib.error, EOFError, FileExistsError) as exc:
        raise _damaged(release.version) from exc
    if not (directory / "install.sh").is_file():
        raise _damaged(release.version)
    (directory / DOCUMENT).write_bytes(release.document)
    (directory / SIGNATURE).write_bytes(release.signature)
    os.sync()


def _damaged(version: Version) -> ReleaseError:
    return ReleaseError(
        f"The archive of OpenCuria {version} is not a valid release archive"
    )


def _write_member(
    archive: tarfile.TarFile, member: tarfile.TarInfo, top: str, directory: Path
) -> None:
    parts = member.name.split("/")
    if parts[0] != top or any(part in ("", ".", "..") for part in parts):
        raise tarfile.TarError("a path outside of the release")
    path = directory.joinpath(*parts[1:])
    _make_directories(path if member.isdir() else path.parent, directory)
    if member.isdir():
        return
    source = archive.extractfile(member) if member.isreg() else None
    if source is None:
        raise tarfile.TarError("neither a file nor a directory")
    mode = 0o755 if member.mode & stat.S_IXUSR else 0o644
    with source, path.open("xb") as target:
        while chunk := source.read(1024 * 1024):
            target.write(chunk)
        os.fchmod(target.fileno(), mode)


def _make_directories(path: Path, below: Path) -> None:
    """Create what is missing of *path*, readable whatever the runner's umask says."""
    if path == below or path.is_dir():
        return
    _make_directories(path.parent, below)
    path.mkdir()
    path.chmod(0o755)
