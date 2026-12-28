"""Signatures of releases: Ed25519 through openssl, checked as install.sh does.

The private key exists only as the CI secret ``RELEASE_SIGNING_KEY`` and with
whoever created it; openssl reads it from standard input, so it is in no file, no
argument and no log. ``release-keys/*.pem`` holds the public keys an installation
trusts, any of them suffices.
"""

from __future__ import annotations

import base64
import os
from collections.abc import Collection
from pathlib import Path

from release.tools import ReleaseError, run
from repo_rules.repository import REPO_ROOT

#: The directory with the public keys, in the repository and in every release.
KEYS = "release-keys"
#: The CI secret and the variable that holds the private key.
KEY_VARIABLE = "RELEASE_SIGNING_KEY"
_SIGNATURE_SIZE = 64


def trusted_keys(root: Path = REPO_ROOT) -> list[Path]:
    """Return the public keys in the directory of an installation or clone."""
    return sorted((root / KEYS).glob("*.pem"))


def signer(document: Path, signature: Path, keys: Collection[Path]) -> Path | None:
    """Return the one of *keys* that made *signature* for *document*, None without."""
    try:
        raw = base64.b64decode(signature.read_bytes().strip(), validate=True)
    except ValueError:
        return None
    if len(raw) != _SIGNATURE_SIZE:
        return None
    plain = signature.with_name(f"{signature.name}.raw")
    plain.write_bytes(raw)
    try:
        return next((key for key in keys if _verifies(document, plain, key)), None)
    finally:
        plain.unlink()


def _verifies(document: Path, signature: Path, key: Path) -> bool:
    argv = ["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(key), "-rawin"]
    try:
        run([*argv, "-in", str(document), "-sigfile", str(signature)])
    except ReleaseError:
        return False
    return True


def sign(document: Path, private_key: str, keys: Collection[Path]) -> Path:
    """Write ``<document>.sig`` and return it.

    Raises:
        ReleaseError: The private key is unusable or belongs to none of *keys*: no
            installation would accept the signature.
    """
    argv = ["openssl", "pkeyutl", "-sign", "-inkey", "/dev/stdin", "-rawin"]
    signature = document.with_name(f"{document.name}.sig")
    # A secret pasted without its last line break is still a PEM file.
    raw = run([*argv, "-in", str(document)], stdin=f"{private_key.strip()}\n".encode())
    signature.write_bytes(base64.b64encode(raw) + b"\n")
    if signer(document, signature, keys) is None:
        raise ReleaseError(
            f"The secret {KEY_VARIABLE} is not an Ed25519 key whose public key is in {KEYS}/"
        )
    return signature


def create_key(name: str, private_key: Path, root: Path = REPO_ROOT) -> Path:
    """Create a key pair and return the public key, written to ``release-keys/``.

    The private key goes to *private_key* only, readable by its owner alone.

    Raises:
        ReleaseError: A file exists already, or the private key would lie in the
            repository.
    """
    private_key = private_key.expanduser().resolve()
    public_key = root / KEYS / f"{name}.pem"
    if private_key.is_relative_to(root.resolve()):
        raise ReleaseError("The private key must not be inside the repository")
    if private_key.exists() or public_key.exists():
        raise ReleaseError(f"{private_key} or {public_key} exists already")
    secret = run(["openssl", "genpkey", "-algorithm", "ed25519"])
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    with os.fdopen(os.open(private_key, flags, 0o600), "wb") as file:
        file.write(secret)
    public_key.write_bytes(run(["openssl", "pkey", "-pubout"], stdin=secret))
    return public_key
