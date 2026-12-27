"""Signed releases as the project publishes them, on a server of the test."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import tarfile
from collections.abc import Callable, Mapping
from pathlib import Path

from aiohttp import web
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

FILES = {"install.sh": b"#!/bin/bash\n", "runner/src/main.py": b"print()\n"}


def tar_file(name: str, content: bytes = b"", **fields: object) -> tarfile.TarInfo:
    """Return an entry of an archive with these fields."""
    member = tarfile.TarInfo(name)
    member.size = len(content)
    member.mode = 0o755 if name.endswith(".sh") else 0o600
    for field, value in fields.items():
        setattr(member, field, value)
    return member


def pack(*members: tuple[tarfile.TarInfo, bytes]) -> bytes:
    """Return an archive of these entries."""
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as archive:
        for member, content in members:
            archive.addfile(member, io.BytesIO(content))
    return packed.getvalue()


def release_archive(version: str, files: Mapping[str, bytes] = FILES) -> bytes:
    """Return the archive of a release."""
    return pack(
        *(
            (tar_file(f"opencuria-{version}/{name}", content), content)
            for name, content in files.items()
        )
    )


class ReleaseHost:
    """The project's server: what is in ``files`` is what a request gets."""

    def __init__(self) -> None:
        self.key = Ed25519PrivateKey.generate()
        self.files: dict[str, bytes] = {}
        self.requests: list[str] = []
        #: Runs before each answer; may raise an ``aiohttp.web`` response.
        self.before: Callable[[str], None] = lambda _path: None

    def application(self) -> web.Application:
        """Return the server's application."""
        application = web.Application()
        application.router.add_get("/{path:.*}", self._answer)
        return application

    async def _answer(self, request: web.Request) -> web.Response:
        path = request.match_info["path"]
        self.requests.append(path)
        self.before(path)
        if path not in self.files:
            raise web.HTTPNotFound
        return web.Response(body=self.files[path])

    def point(self, channel: str, version: str, **fields: list[str]) -> None:
        """Publish the channel's pointer."""
        pointer = {"schema": 1, "channel": channel, "version": version, **fields}
        self.files[f"{channel}.json"] = json.dumps(pointer).encode()

    def publish(
        self, name: str, archive: bytes | None = None, **fields: object
    ) -> None:
        """Publish the signed release *name*; *fields* change its release.json."""
        archive = release_archive(name) if archive is None else archive
        file = f"opencuria-{name}.tar.gz"
        entry = {"sha256": hashlib.sha256(archive).hexdigest(), "size": len(archive)}
        document = {"schema": 1, "version": name, "files": {file: entry}, **fields}
        self.files[f"v{name}/{file}"] = archive
        self.files[f"v{name}/release.json"] = json.dumps(document).encode()
        self.sign(name)

    def sign(self, version: str) -> None:
        """Sign release.json as it is now."""
        signature = self.key.sign(self.files[f"v{version}/release.json"])
        self.files[f"v{version}/release.json.sig"] = base64.b64encode(signature) + b"\n"

    def write_keys(self, directory: Path) -> None:
        """Write the keys an installed version comes with: an older one and this."""
        directory.mkdir(parents=True)
        for name, key in (("1", Ed25519PrivateKey.generate()), ("2", self.key)):
            (directory / f"{name}.pem").write_bytes(
                key.public_key().public_bytes(
                    Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
                )
            )
