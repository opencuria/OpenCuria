"""The digests of the images that are known to be intact.

An image is large and hashed as a whole. The runner's next process, and with it
every update, must not do that again for all of them before it can start a
workspace. Another boot of the host does: only then is something read again.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

import structlog

from src.runtime.json_values import is_dict, is_json_array

from .storage import write_private_file

logger = structlog.get_logger(__name__)

_FILE = "image_digests.json"
_SCHEMA = 1
_BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


@dataclass(frozen=True)
class PublicationDigest:
    """A publication's SHA-256 as hashed for one file identity."""

    #: Device, inode, size and times: another file or content has another one.
    signature: tuple[int, ...]
    sha256: str
    #: Hashed after dropping the file's clean pages: the bytes storage holds.
    stored: bool


class VerifiedDigests:
    """Keeps the digests that matched the markers of their images, by path.

    It is a cache: one that is lost, damaged or cannot be written costs time.
    """

    def __init__(self, state_dir: str | Path) -> None:
        self._path = Path(state_dir).expanduser() / _FILE
        self._digests = self._read()

    def known(self) -> dict[str, PublicationDigest]:
        """Return what the runner's processes of this boot have verified."""
        return dict(self._digests)

    def keep(self, path: str, digest: PublicationDigest) -> None:
        """Remember the digest of the image at *path* unless that is known."""
        if self._digests.get(path) == digest:
            return
        present = {key: d for key, d in self._digests.items() if Path(key).exists()}
        self._digests = {**present, path: digest}
        document = {
            "schema": _SCHEMA,
            "boot_id": _BOOT_ID.read_text().strip(),
            "digests": {key: asdict(each) for key, each in self._digests.items()},
        }
        try:
            write_private_file(self._path, json.dumps(document) + "\n")
        except OSError:
            logger.warning("image_digests_not_written", exc_info=True)

    def _read(self) -> dict[str, PublicationDigest]:
        try:
            document: object = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            logger.warning("image_digests_unreadable", error=str(exc))
            return {}
        if not is_dict(document) or document.get("boot_id") != (
            _BOOT_ID.read_text().strip()
        ):
            return {}
        entries = document.get("digests")
        found = entries.items() if is_dict(entries) else ()
        return {
            str(path): digest
            for path, entry in found
            if (digest := _digest(entry)) is not None
        }


def _digest(entry: object) -> PublicationDigest | None:
    """Return one digest of the file; ``None`` if it is something else."""
    if not is_dict(entry):
        return None
    signature, sha256 = entry.get("signature"), entry.get("sha256")
    if not is_json_array(signature) or not isinstance(sha256, str):
        return None
    if not all(isinstance(part, int) for part in signature):
        return None
    return PublicationDigest(tuple(signature), sha256, entry.get("stored") is True)
