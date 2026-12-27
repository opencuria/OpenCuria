"""Pinned Computer Use package specification and standalone guest installer."""

from __future__ import annotations

import contextlib
import ctypes
import fcntl
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Generator, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

VERSION = "0.3.17"
NODE_VERSION = "22.23.2"
NODE_PINS = {
    "linux-x64": (
        "d60acfe00a2932254bb0ad20e01b0d74397a0875595de719654b214f4b03f307",
        31058332,
    ),
    "linux-arm64": (
        "fff4078c5def658577f92c88db7db3bc0072924bfb93fe52c1e744a54e94abb8",
        30246708,
    ),
}
FILES = frozenset(
    {
        "server.js",
        "worker.js",
        # The Linux driver: entry point linux.py and its flat modules.
        "linux.py",
        "actions.py",
        "atspi.py",
        "common.py",
        "context.py",
        "desktop.py",
        "driver.py",
        "elements.py",
        "files.py",
        "input_events.py",
        "observation.py",
        "popups.py",
        "presentation.py",
        "tree.py",
        "windows.py",
        "manifest.json",
        "NOTICES.txt",
        "node",
        "opencuria-cua",
    }
)
#: Exit status when a fresh runtime fails verification or an invalid one
#: cannot be set aside (``spec.GUEST_EXIT_DAMAGED``; this file runs standalone).
EXIT_DAMAGED = 9
#: Name prefix of an invalid runtime renamed aside until it is deleted.
SET_ASIDE_PREFIX = ".cua-corrupt-"
STAGE_PREFIX = ".cua-stage-"
ASSET = (
    Path(__file__).parents[1] / "assets" / f"computer-use-{VERSION}.tar.gz"
    if "__file__" in globals()
    else Path("/nonexistent")
)


class InvalidInstallationError(ValueError):
    """How an installed runtime differs: reason, file and the file's hash."""

    def __init__(self, reason: str, name: str = "-", found: str = "-") -> None:
        """Report *reason*; *name* and *found* stay ``-`` when unknown."""
        super().__init__(f"Changed runtime installation ({reason})")
        self.reason, self.relative, self.found = reason, name, found


class DamagedInstallationError(RuntimeError):
    """Raised when the runtime cannot be replaced by an intact fresh copy."""


class PlatformPackage(TypedDict):
    """The pinned Node archive of one guest platform."""

    sha256: str
    size: int
    url: str


class ManifestEntry(TypedDict):
    """The artifact manifest entry of the Computer Use runtime."""

    version: str
    platforms: dict[str, PlatformPackage]


#: Bundle files the runner ships; ``node`` and the launcher come separately.
BUNDLE_FILES = frozenset(FILES - {"node", "opencuria-cua"})


def manifest_entry() -> ManifestEntry:
    """Return the official, immutable Node archives used by this package."""
    return {
        "version": VERSION,
        "platforms": {
            platform: {
                "sha256": digest,
                "size": size,
                "url": f"https://nodejs.org/dist/v{NODE_VERSION}/node-v{NODE_VERSION}-{platform}.tar.xz",
            }
            for platform, (digest, size) in NODE_PINS.items()
        },
    }


def sha_file(path: Path) -> str:
    """Hash regular files without following symbolic links."""
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Unsafe runtime file")
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        return digest.hexdigest()


def safe_directory(path: Path, *, create: bool = False) -> None:
    """Reject symbolic links in every directory component."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Unsafe runtime path")
    current = Path("/")
    for part in path.parts[1:]:
        current /= part
        if create:
            with contextlib.suppress(FileExistsError):
                current.mkdir(mode=0o755)
        if not stat.S_ISDIR(current.lstat().st_mode):
            raise ValueError("Unsafe runtime directory")


def _changed_file(path: Path, digest: str) -> InvalidInstallationError | None:
    """Return how one installed file differs from its single-link copy."""
    status = path.lstat()
    if not stat.S_ISREG(status.st_mode) or status.st_nlink != 1:
        return InvalidInstallationError("wrong_type", path.name)
    if status.st_mode & 0o222:
        return InvalidInstallationError("wrong_mode", path.name)
    found = sha_file(path)
    if found == digest:
        return None
    return InvalidInstallationError("hash_mismatch", path.name, found)


def verify(root: Path, hashes: dict[str, str]) -> None:
    """Verify the complete immutable installed runtime before starting it.

    Differences of *root* itself raise :class:`InvalidInstallationError`; unsafe
    parent directories raise a plain ``ValueError``.
    """
    safe_directory(root.parent)
    mode = root.lstat().st_mode
    if not stat.S_ISDIR(mode):
        raise InvalidInstallationError("wrong_type")
    names = frozenset(p.name for p in root.iterdir())
    if FILES - names:
        raise InvalidInstallationError("missing_file", min(FILES - names))
    if names - FILES:
        raise InvalidInstallationError("extra_file")
    if mode & 0o222:
        raise InvalidInstallationError("wrong_mode")
    for name in sorted(hashes):
        changed = _changed_file(root / name, hashes[name])
        if changed is not None:
            raise changed


def _plain_file(member: tarfile.TarInfo) -> bool:
    """Whether a bundle member is a non-empty regular file without PAX data."""
    return member.isfile() and not member.pax_headers and member.size >= 1


def inspect_bundle(path: Path) -> dict[str, str]:
    """Validate fixed bundle files, rejecting extra or linked entries."""
    hashes: dict[str, str] = {}
    total = 0
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            total += member.size
            unexpected = member.name not in BUNDLE_FILES or member.name in hashes
            if unexpected or not _plain_file(member) or total > 4 * 1024 * 1024:
                raise ValueError("Invalid Computer Use bundle")
            stream = archive.extractfile(member)
            if stream is None:
                raise ValueError("Invalid Computer Use bundle")
            hashes[member.name] = hashlib.sha256(stream.read()).hexdigest()
    if frozenset(hashes) != BUNDLE_FILES:
        raise ValueError("Incomplete Computer Use bundle")
    return hashes


def node_member(archive: tarfile.TarFile, platform: str) -> tarfile.TarInfo:
    """Select the official interpreter, never extracting archive paths."""
    name = f"node-v{NODE_VERSION}-{platform}/bin/node"
    matches: list[tarfile.TarInfo] = []
    for index, member in enumerate(archive):
        if index > 10000:
            raise ValueError("Oversized Node archive")
        if member.name == name:
            matches.append(member)
    if (
        len(matches) != 1
        or not matches[0].isfile()
        or not 1 <= matches[0].size <= 150 * 1024 * 1024
    ):
        raise ValueError("Invalid Node interpreter")
    return matches[0]


def launcher(root: Path) -> bytes:
    """Use absolute interpreter/script paths independent of PATH and cwd."""
    return (
        f'#!/bin/sh\nexec "{root}/node" --max-old-space-size=256 '
        f'"{root}/server.js" "$@"\n'
    ).encode()


def desktop_bridges_available() -> bool:
    """Check native bridge packages on supported Debian/Ubuntu guests."""
    if not shutil.which("gdbus"):
        return False
    result = subprocess.run(
        [
            "/usr/bin/dpkg-query",
            "-W",
            "-f=${Status}\\n",
            "libatk-adaptor",
            "libgail-common",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return result.returncode == 0 and result.stdout.splitlines() == [
        "install ok installed",
        "install ok installed",
    ]


@dataclass(frozen=True)
class _GuestRequest:
    """An install or verify request, as the runner sends it in argv."""

    action: str
    root: Path
    node_source: Path
    bundle_source: Path
    platform: str
    bundle_digest: str
    hashes: dict[str, str]


def _guest_request(argv: list[str]) -> _GuestRequest:
    """Parse and validate the runner's installer arguments."""
    (
        action,
        root_name,
        node_source,
        bundle_source,
        platform,
        bundle_digest,
        encoded_hashes,
    ) = argv
    if action not in {"install", "verify"} or platform not in NODE_PINS:
        raise ValueError("Unapproved Computer Use runtime")
    hashes = json.loads(encoded_hashes)
    if frozenset(hashes) != FILES or any(
        len(v) != 64 or set(v) - set("0123456789abcdef") for v in hashes.values()
    ):
        raise ValueError("Invalid runtime hashes")
    return _GuestRequest(
        action,
        Path(root_name),
        Path(node_source),
        Path(bundle_source),
        platform,
        bundle_digest,
        hashes,
    )


def _extract(
    archive: tarfile.TarFile, member: str | tarfile.TarInfo, dst: Path
) -> None:
    """Copy one archive member into a new file *dst*."""
    source = archive.extractfile(member)
    if source is None:
        raise ValueError("Changed runtime package")
    with source as src, dst.open("xb") as out:
        shutil.copyfileobj(src, out)


def _fill_stage(stage: Path, final: Path, request: _GuestRequest) -> None:
    """Stage the verified interpreter, bundle and launcher read-only."""
    if (
        sha_file(request.node_source) != NODE_PINS[request.platform][0]
        or sha_file(request.bundle_source) != request.bundle_digest
        or inspect_bundle(request.bundle_source)
        != {k: request.hashes[k] for k in BUNDLE_FILES}
    ):
        raise ValueError("Changed runtime package")
    with tarfile.open(request.node_source, "r:xz") as archive:
        _extract(archive, node_member(archive, request.platform), stage / "node")
    with tarfile.open(request.bundle_source, "r:gz") as archive:
        for name in BUNDLE_FILES:
            _extract(archive, name, stage / name)
    (stage / "opencuria-cua").write_bytes(launcher(final))
    for path in stage.iterdir():
        path.chmod(0o555 if path.name in {"node", "opencuria-cua"} else 0o444)
        with path.open("rb") as stream:
            os.fsync(stream.fileno())
    stage.chmod(0o555)
    verify(stage, request.hashes)


def _move(source: Path, destination: Path) -> None:
    """Rename with renameat2(RENAME_NOREPLACE): never replace *destination*."""
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(source), -100, os.fsencode(destination), 1) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def _publish(stage: Path, final: Path) -> None:
    """Rename the stage into place without replacing an existing tree.

    Publication is serialized by the guest lock; renameat2(RENAME_NOREPLACE)
    also refuses a tree that appeared meanwhile.
    """
    if os.path.lexists(final):
        raise ValueError("Runtime installation already exists")
    try:
        _move(stage, final)
    except FileExistsError:
        raise ValueError("Runtime installation already exists") from None
    parent_fd = os.open(final.parent, os.O_DIRECTORY)
    try:
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)


def _bridges_importable() -> bool:
    """Whether the guest Python can import the desktop driver's libraries."""
    check = subprocess.run(
        [
            "/usr/bin/python3",
            "-c",
            (
                "import Xlib, PIL, structlog, gi; gi.require_version('Atspi', '2.0'); "
                "from gi.repository import Atspi"
            ),
        ],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return check.returncode == 0


def _install_desktop_packages() -> None:
    """Install missing desktop dependencies from distribution packages."""
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
    subprocess.run(
        ["/usr/bin/apt-get", "update", "-qq"],
        env=env,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=300,
    )
    subprocess.run(
        [
            "/usr/bin/apt-get",
            "install",
            "-y",
            "--no-install-recommends",
            "python3-xlib",
            "python3-pil",
            "python3-structlog",
            "python3-gi",
            "gir1.2-atspi-2.0",
            "at-spi2-core",
            "libatk-adaptor",
            "libgail-common",
            "libglib2.0-bin",
            "xclip",
        ],
        env=env,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=300,
    )


def _run_node(final: Path) -> None:
    """Run the installed Node from the verified runtime root.

    The working directory names the runtime, so argv holds no runtime path.
    """
    subprocess.run(
        ["./node", "--version"],
        cwd=final,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=10,
    )


def _check_runtime(*, install: bool) -> None:
    """Require the desktop bridges and clipboard of the verified runtime."""
    importable = _bridges_importable()
    if install and (not importable or not desktop_bridges_available()):
        _install_desktop_packages()
        importable = _bridges_importable()
    if not importable:
        raise RuntimeError("Desktop driver libraries are not importable")
    if not desktop_bridges_available():
        raise ValueError("Missing accessibility bridge dependencies")
    if not shutil.which("xclip"):
        raise ValueError("Missing clipboard helper")


def _invalid(final: Path, hashes: dict[str, str]) -> InvalidInstallationError | None:
    """Return why the published runtime is unusable, or None when it is intact."""
    try:
        verify(final, hashes)
    except InvalidInstallationError as problem:
        return problem
    try:
        _run_node(final)
    except (OSError, subprocess.SubprocessError):
        return InvalidInstallationError("version_mismatch", "node")
    return None


def _discard(path: Path) -> None:
    """Delete a runtime tree with read-only directories; links stay unfollowed."""
    if stat.S_ISDIR(path.lstat().st_mode):
        # os.walk never yields a directory reached through a symbolic link.
        for directory, _dirs, _files in os.walk(path):
            os.chmod(directory, 0o700)
        shutil.rmtree(path)
    else:
        path.unlink()


def _discard_all(paths: Iterable[Path]) -> None:
    """Delete these runtimes; one that cannot go yet stays for the next run."""
    for path in paths:
        with contextlib.suppress(OSError):
            _discard(path)


@contextlib.contextmanager
def _set_aside(
    final: Path, problem: InvalidInstallationError
) -> Generator[None, None, None]:
    """Report an invalid runtime, then keep it moved aside for the block.

    Running programs keep their files; the set-aside copy is deleted when the
    block ends.
    """
    report = (problem.reason, problem.relative, problem.found)
    sys.stdout.write("invalid " + " ".join(report) + "\n")
    aside = final.with_name(SET_ASIDE_PREFIX + os.urandom(16).hex())
    try:
        _move(final, aside)
    except OSError as exc:
        raise DamagedInstallationError("Invalid runtime cannot be set aside") from exc
    try:
        yield
    finally:
        _discard_all([aside])


def _install(request: _GuestRequest, parent: Path, final: Path) -> None:
    """Keep an intact runtime, else publish one verified fresh copy.

    An invalid runtime is set aside first and deleted once the attempt ends,
    like anything an earlier attempt left behind: a set-aside copy it could not
    delete, or its unfinished copy after a power loss or a kill. A fresh copy
    that fails verification raises :class:`DamagedInstallationError`; there is
    no second attempt.
    """
    for prefix in (SET_ASIDE_PREFIX, STAGE_PREFIX):
        _discard_all(sorted(parent.glob(prefix + "*")))
    if not os.path.lexists(final):
        _publish_fresh_copy(request, parent, final)
        return
    problem = _invalid(final, request.hashes)
    if problem is not None:
        with _set_aside(final, problem):
            _publish_fresh_copy(request, parent, final)


def _publish_fresh_copy(request: _GuestRequest, parent: Path, final: Path) -> None:
    """Publish and reverify one fresh copy where no runtime is."""
    stage = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX, dir=parent))
    try:
        _fill_stage(stage, final, request)
        _publish(stage, final)
    except InvalidInstallationError as exc:
        _discard(stage)
        raise DamagedInstallationError("Fresh runtime failed verification") from exc
    except BaseException:
        _discard(stage)
        raise
    if _invalid(final, request.hashes) is not None:
        raise DamagedInstallationError("Fresh runtime failed verification")


def guest_main() -> None:
    """Install or replace under a guest lock, atomically publish, and reverify."""
    request = _guest_request(sys.argv[1:])
    install = request.action == "install"
    safe_directory(request.root, create=install)
    parent = request.root / "computer-use"
    safe_directory(parent, create=install)
    final = parent / VERSION
    fd = os.open(
        parent / ".install-lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    try:
        lock = os.fstat(fd)
        if not stat.S_ISREG(lock.st_mode) or lock.st_nlink != 1:
            raise ValueError("Unsafe runtime lock")
        fcntl.flock(fd, fcntl.LOCK_EX)
        if install:
            _install(request, parent, final)
        else:
            verify(final, request.hashes)
            _run_node(final)
        _check_runtime(install=install)
        sys.stdout.write(VERSION + "\n")
    finally:
        if install:
            request.node_source.unlink(missing_ok=True)
            request.bundle_source.unlink(missing_ok=True)
        os.close(fd)


if __name__ == "__main__":
    try:
        guest_main()
    except DamagedInstallationError as exc:
        raise SystemExit(EXIT_DAMAGED) from exc
    except Exception as exc:
        # Exit status only: guest failures must not expose environment data.
        raise SystemExit(4) from exc
