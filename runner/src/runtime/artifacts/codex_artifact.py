"""Strict standalone Codex package layout and guest installer (stdlib only)."""

from __future__ import annotations

import contextlib
import ctypes
import errno
import fcntl
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Generator, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, TypedDict

VERSION = "0.179.0"
RELEASE_URL = f"https://github.com/openai/codex/releases/download/rust-v{VERSION}/"
DIRECTORIES = frozenset({"bin", "codex-path", "codex-resources"})
RENAME_NOREPLACE = 1
#: Exit status when a fresh package fails verification or an invalid one
#: cannot be set aside (``spec.GUEST_EXIT_DAMAGED``; this file runs standalone).
EXIT_DAMAGED = 9
#: Name prefix of an invalid installation renamed aside until it is deleted.
SET_ASIDE_PREFIX = ".codex-corrupt-"
STAGE_PREFIX = ".codex-stage-"
_MIB = 1024 * 1024


class InvalidInstallationError(ValueError):
    """An installed tree that differs from the pinned package, and why."""

    def __init__(self, reason: str, relative: str = "-", found: str = "-") -> None:
        """Keep the reason, the package file it concerns and that file's hash."""
        super().__init__("Invalid installed Codex package: " + reason)
        self.reason = reason
        self.relative = relative
        self.found = found


class DamagedInstallationError(RuntimeError):
    """A fresh copy failed verification, or an invalid one could not move."""


class PlatformPackage(TypedDict):
    """The pinned download of one guest platform."""

    url: str
    sha256: str
    size: int


class ManifestEntry(TypedDict):
    """The artifact manifest entry of a native runtime."""

    version: str
    platforms: dict[str, PlatformPackage]


@dataclass(frozen=True)
class CodexTarget:
    """One official app-server package: pinned bytes, exact layout and limits."""

    sha256: str
    size: int
    max_archive_size: int
    max_package_size: int
    resources: frozenset[str]
    executable_suffix: str = ""

    @property
    def entrypoint(self) -> str:
        """Package-relative app-server executable."""
        return "bin/codex-app-server" + self.executable_suffix

    @property
    def exec_server(self) -> str:
        """Package-relative exec-server executable."""
        return "bin/codex-exec-server" + self.executable_suffix

    @property
    def files(self) -> frozenset[str]:
        """Every regular file of the package; nothing else is accepted."""
        suffix = self.executable_suffix
        return frozenset(
            {
                self.entrypoint,
                self.exec_server,
                "bin/codex-code-mode-host" + suffix,
                "codex-package.json",
                "codex-path/rg" + suffix,
                *(f"codex-resources/{name}" for name in self.resources),
            }
        )


# Official release assets. Limits sit just above the measured sizes (Windows:
# 165,673,616 B archive, 478,407,435 B of files; its sandbox helpers replace bwrap).
TARGETS = {
    "x86_64-unknown-linux-musl": CodexTarget(
        sha256="eb6161821238c5ca8f70887c413956303a52f711fb2fb2751b4d6af684a25c88",
        size=149908332,
        max_archive_size=150 * _MIB,
        max_package_size=400 * _MIB,
        resources=frozenset({"bwrap"}),
    ),
    "aarch64-unknown-linux-musl": CodexTarget(
        sha256="c63a80d00ff7705cbda229c9859544c0b0635ab7c25f09c70c0161989f76c4d7",
        size=151541589,
        max_archive_size=150 * _MIB,
        max_package_size=400 * _MIB,
        resources=frozenset({"bwrap"}),
    ),
    "x86_64-pc-windows-msvc": CodexTarget(
        sha256="8894c99c9868dc92f0d4e2420381958a33a8bc06ff3e1a1449e54f24dfab483d",
        size=165673616,
        max_archive_size=168 * _MIB,
        max_package_size=480 * _MIB,
        resources=frozenset(
            {"codex-command-runner.exe", "codex-windows-sandbox-setup.exe"}
        ),
        executable_suffix=".exe",
    ),
}
# Both Linux libc variants use the official static musl package.
PLATFORM_TARGETS = {
    "linux-x64": "x86_64-unknown-linux-musl",
    "linux-x64-musl": "x86_64-unknown-linux-musl",
    "linux-arm64": "aarch64-unknown-linux-musl",
    "linux-arm64-musl": "aarch64-unknown-linux-musl",
    "win32-x64": "x86_64-pc-windows-msvc",
}


def target_spec(target: str) -> CodexTarget:
    """Return the pinned package description of an approved target."""
    try:
        return TARGETS[target]
    except (KeyError, TypeError):
        raise ValueError("Unsupported Codex target") from None


def target_for_platform(platform: str) -> str:
    """Map a guest platform key to its official package target."""
    try:
        return PLATFORM_TARGETS[platform]
    except (KeyError, TypeError):
        raise ValueError("Unsupported Codex platform") from None


def package_url(target: str) -> str:
    """Return the fixed release asset URL of a target package."""
    target_spec(target)
    return RELEASE_URL + f"codex-app-server-package-{target}.tar.gz"


def archive_size_limits() -> dict[str, int]:
    """Approved package URLs and their compressed size limits."""
    return {package_url(t): spec.max_archive_size for t, spec in TARGETS.items()}


def package_metadata(target: str) -> dict[str, object]:
    """Return the exact ``codex-package.json`` an official target package carries."""
    spec = target_spec(target)
    return {
        "layoutVersion": 1,
        "version": VERSION,
        "target": target,
        "variant": "codex-app-server",
        "entrypoint": spec.entrypoint,
        "execServer": spec.exec_server,
        "resourcesDir": "codex-resources",
        "pathDir": "codex-path",
    }


def manifest_entry() -> ManifestEntry:
    """Return the pinned official standalone app-server package specification."""
    platforms: dict[str, PlatformPackage] = {}
    for platform, target in PLATFORM_TARGETS.items():
        spec = TARGETS[target]
        platforms[platform] = {
            "url": package_url(target),
            "sha256": spec.sha256,
            "size": spec.size,
        }
    return {"version": VERSION, "platforms": platforms}


def cygwin_runtime() -> bool:
    """Windows guests run this module in MSYS2 (Cygwin) Python on NTFS."""
    return sys.platform in {"cygwin", "msys"}


def version_environment(target: str, home: str) -> dict[str, str]:
    """Minimal ``--version`` environment; profile and config stay in ``home``."""
    env = {"HOME": home, "CODEX_HOME": home, "PATH": "/usr/bin:/bin"}
    if target_spec(target).executable_suffix == ".exe":
        # Native Windows programs resolve profile and temp directories from
        # these. The Cygwin runtime converts the paths and adds SYSTEMROOT and
        # WINDIR itself.
        for name in ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
            env[name] = home
    return env


def sha_file(path: Path) -> str:
    """Hash a file without buffering its contents."""
    with path.open("rb") as source:
        digest = hashlib.sha256()
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
        return digest.hexdigest()


class _BoundedPackageStream(io.RawIOBase):
    """Bound all decompressed TAR bytes, including metadata and padding."""

    def __init__(self, stream: gzip.GzipFile, limit: int) -> None:
        super().__init__()
        self.stream = stream
        self.limit = limit
        self.received = 0

    def read(self, size: int = -1, /) -> bytes:
        """Return at most *size* (1 MiB) decompressed bytes within the limit."""
        # TAR payload reads are streamed; oversized PAX/header allocations fail.
        if size < 0 or size > _MIB:
            raise ValueError("Oversized Codex archive metadata")
        data = self.stream.read(size)
        self.received += len(data)
        if self.received > self.limit + _MIB:
            raise ValueError("Codex archive exceeds decompression limit")
        return data


def _hash_member(stream: IO[bytes], *, keep: bool) -> tuple[str, bytes]:
    """Hash one archive member; also return its bytes when *keep* is set."""
    digest = hashlib.sha256()
    kept = bytearray()
    for block in iter(lambda: stream.read(_MIB), b""):
        digest.update(block)
        if keep:
            kept.extend(block)
    return digest.hexdigest(), bytes(kept)


def _check_member(member: tarfile.TarInfo, found: set[str], spec: CodexTarget) -> bool:
    """Reject unexpected entries; return whether *member* is a package file."""
    name = member.name
    if (
        name in found
        or set(member.pax_headers) - {"mtime"}
        or member.sparse is not None
    ):
        raise ValueError("Unexpected Codex archive entry")
    found.add(name)
    if name in DIRECTORIES and member.isdir() and member.size == 0:
        return False
    if name not in spec.files or not member.isfile() or member.size <= 0:
        raise ValueError("Unexpected Codex archive entry")
    if name == "codex-package.json" and member.size > 4096:
        raise ValueError("Invalid Codex package metadata")
    return True


def inspect_package(path: Path, target: str) -> dict[str, str]:
    """Validate every archive entry and hash all payload bytes before execution."""
    spec = target_spec(target)
    if (
        path.is_symlink()
        or not path.is_file()
        or path.stat().st_size > spec.max_archive_size
    ):
        raise ValueError("Unsafe Codex archive")
    found: set[str] = set()
    hashes: dict[str, str] = {}
    total = 0
    # Nested, not parenthesized: guests run this file with Python 3.8.
    with gzip.open(path, "rb") as compressed:
        package = _BoundedPackageStream(compressed, spec.max_package_size)
        with tarfile.open(fileobj=package, mode="r|") as archive:
            for member in archive:
                if not _check_member(member, found, spec):
                    continue
                total += member.size
                if total > spec.max_package_size:
                    raise ValueError("Codex package exceeds size limit")
                stream = archive.extractfile(member)
                if stream is None:
                    raise ValueError("Unexpected Codex archive entry")
                is_metadata = member.name == "codex-package.json"
                hashes[member.name], metadata = _hash_member(stream, keep=is_metadata)
                if is_metadata and json.loads(metadata) != package_metadata(target):
                    raise ValueError("Invalid Codex package metadata")
    if frozenset(found) != spec.files | DIRECTORIES:
        raise ValueError("Incomplete Codex package")
    return hashes


def safe_directory(path: Path, *, create: bool = False) -> None:
    """Refuse links and non-directories in every absolute path component."""
    if not path.is_absolute() or any(p in {".", ".."} for p in path.parts):
        raise ValueError("Unsafe Codex directory")
    current = Path("/")
    for part in path.parts[1:]:
        current /= part
        if create:
            with contextlib.suppress(FileExistsError):
                current.mkdir(mode=0o755)
        mode = current.lstat().st_mode
        if not stat.S_ISDIR(mode):
            raise ValueError("Unsafe Codex directory")


def _file_problem(
    path: Path, relative: str, hashes: dict[str, str], *, posix_modes: bool
) -> InvalidInstallationError | None:
    """Return why an entry is not a single-link, read-only copy of its hash."""
    if relative not in hashes:
        return InvalidInstallationError("extra_file")
    status = path.lstat()
    mode = status.st_mode
    if not stat.S_ISREG(mode) or status.st_nlink != 1:
        return InvalidInstallationError("wrong_type", relative)
    expected_mode = 0o444 if relative.endswith(".json") else 0o555
    if mode & 0o222 or (posix_modes and stat.S_IMODE(mode) != expected_mode):
        return InvalidInstallationError("wrong_mode", relative)
    found = sha_file(path)
    if found != hashes[relative]:
        return InvalidInstallationError("hash_mismatch", relative, found)
    return None


def _entry_problem(
    path: Path, relative: str, hashes: dict[str, str], *, posix_modes: bool
) -> InvalidInstallationError | None:
    """Return why one installed entry differs from the package, if it does."""
    if relative not in DIRECTORIES:
        return _file_problem(path, relative, hashes, posix_modes=posix_modes)
    mode = path.lstat().st_mode
    if not stat.S_ISDIR(mode):
        return InvalidInstallationError("wrong_type")
    if posix_modes and mode & 0o222:
        return InvalidInstallationError("wrong_mode")
    return None


def verify_tree(root: Path, hashes: dict[str, str]) -> None:
    """Reject missing, extra, linked, mutable or changed installed package bytes.

    ``hashes`` holds every package file. On NTFS the Cygwin runtime synthesizes
    modes: directories always report owner-write and execute bits follow file
    names, so there only the read-only state of files is checked. Entry set,
    types, link counts and bytes stay exact everywhere. Every difference of
    the tree itself raises :class:`InvalidInstallationError`; unsafe parent
    directories and incomplete hashes raise a plain ``ValueError``.
    """
    if not any(frozenset(hashes) == spec.files for spec in TARGETS.values()):
        raise ValueError("Incomplete Codex package hashes")
    posix_modes = not cygwin_runtime()
    safe_directory(root.parent)
    mode = root.lstat().st_mode
    if not stat.S_ISDIR(mode):
        raise InvalidInstallationError("wrong_type")
    seen: set[str] = set()
    for directory, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            seen.add(relative)
            problem = _entry_problem(path, relative, hashes, posix_modes=posix_modes)
            if problem is not None:
                raise problem
    missing = sorted((frozenset(hashes) | DIRECTORIES) - seen)
    if missing:
        raise InvalidInstallationError(
            "missing_file", missing[0] if missing[0] in hashes else "-"
        )
    if posix_modes and mode & 0o222:
        raise InvalidInstallationError("wrong_mode")


def _renameat2() -> tuple[Any, int]:
    """Return the C runtime's renameat2 and that runtime's AT_FDCWD."""
    if not cygwin_runtime():
        return ctypes.CDLL(None, use_errno=True).renameat2, -100
    # dlopen(NULL) only exposes the Python executable on Cygwin; the runtime
    # DLL itself exports renameat2.
    for name in ("msys-2.0.dll", "cygwin1.dll"):
        with contextlib.suppress(OSError, AttributeError):
            return ctypes.CDLL(name, use_errno=True).renameat2, -2
    raise OSError(errno.ENOSYS, "renameat2 is unavailable")


def _rename_noreplace(source: Path, destination: Path) -> None:
    """Rename one entry; ``FileExistsError`` when *destination* exists."""
    rename, at_fdcwd = _renameat2()
    rename.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    rename.restype = ctypes.c_int
    old, new = os.fsencode(source), os.fsencode(destination)
    if rename(at_fdcwd, old, at_fdcwd, new, RENAME_NOREPLACE) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def publish_directory(stage: Path, final: Path) -> None:
    """Atomically publish without replacing even an empty concurrent directory.

    Invariant: ``final`` is absent or one complete verified tree, moved by a
    single rename that fails if anything holds the name. A directory cannot be
    created first and filled atomically, and plain rename() replaces an empty
    directory, so both runtimes use renameat2(RENAME_NOREPLACE): Cygwin
    implements it as an NTFS rename without ReplaceIfExists (EEXIST on
    collision). The guest lock only serializes cooperating installers.
    """
    try:
        _rename_noreplace(stage, final)
    except FileExistsError:
        raise ValueError("Codex installation already exists") from None


def _remove_tree(path: Path) -> None:
    """Delete a tree whose directories may be read-only; links stay unfollowed."""
    if not stat.S_ISDIR(path.lstat().st_mode):
        path.unlink()
        return
    # os.walk never yields a directory reached through a symbolic link.
    for directory, _dirs, _files in os.walk(path):
        os.chmod(directory, 0o700)
    shutil.rmtree(path)


def _discard_all(paths: Iterable[Path]) -> None:
    """Delete these trees; one still in use (Windows) stays for the next run."""
    for path in paths:
        with contextlib.suppress(OSError):
            _remove_tree(path)


def _discard_leftovers(parent: Path) -> None:
    """Delete what earlier attempts left; the caller holds the guest lock.

    A set-aside copy they could not delete, and the unfinished copy of an
    attempt that a power loss or a kill ended.
    """
    for prefix in (SET_ASIDE_PREFIX, STAGE_PREFIX):
        _discard_all(sorted(parent.glob(prefix + "*")))


@contextlib.contextmanager
def _set_aside(
    final: Path, problem: InvalidInstallationError
) -> Generator[None, None, None]:
    """Report an invalid installation and keep it renamed aside for the block.

    The rename never overwrites, and running programs keep their files. The
    set-aside copy is deleted when the block ends.
    """
    sys.stdout.write(f"invalid {problem.reason} {problem.relative} {problem.found}\n")
    aside = final.parent / (SET_ASIDE_PREFIX + os.urandom(16).hex())
    try:
        _rename_noreplace(final, aside)
    except OSError as exc:
        raise DamagedInstallationError("Invalid Codex package cannot move") from exc
    try:
        yield
    finally:
        _discard_all([aside])


@dataclass(frozen=True)
class _GuestRequest:
    """An install or verify request, as the runner sends it in argv."""

    action: str
    source: Path
    digest: str
    root: Path
    target: str
    hashes: dict[str, str]

    @property
    def spec(self) -> CodexTarget:
        """The pinned package description of the requested target."""
        return target_spec(self.target)


def _guest_request(argv: list[str]) -> _GuestRequest:
    """Parse and validate the runner's installer arguments."""
    action, source_name, digest, root_name, target, encoded_hashes = argv
    hashes = json.loads(encoded_hashes)
    if (
        action not in {"install", "verify"}
        or frozenset(hashes) != target_spec(target).files
        or not re.fullmatch(r"[0-9a-f]{64}", digest)
        or not all(re.fullmatch(r"[0-9a-f]{64}", v) for v in hashes.values())
    ):
        raise ValueError("Invalid Codex installation request")
    return _GuestRequest(
        action, Path(source_name), digest, Path(root_name), target, hashes
    )


def _check_archive(request: _GuestRequest) -> None:
    """Require the uploaded archive to be the pinned, inspected package."""
    source = request.source
    if (
        source.is_symlink()
        or not source.is_file()
        or source.stat().st_size > request.spec.max_archive_size
        or sha_file(source) != request.digest
        or inspect_package(source, request.target) != request.hashes
    ):
        raise ValueError("Changed Codex archive")


def _fill_stage(stage: Path, request: _GuestRequest) -> None:
    """Extract every package file into *stage* and make the tree read-only."""
    with tarfile.open(request.source, "r:gz") as archive:
        for directory in DIRECTORIES:
            (stage / directory).mkdir(mode=0o755)
        for name in sorted(request.spec.files):
            member = archive.extractfile(name)
            if member is None:
                raise ValueError("Changed Codex archive")
            with member as src, (stage / name).open("xb") as dst:
                shutil.copyfileobj(src, dst)
                dst.flush()
                os.fsync(dst.fileno())
            (stage / name).chmod(0o444 if name.endswith(".json") else 0o555)
    for directory in DIRECTORIES:
        (stage / directory).chmod(0o555)
    stage.chmod(0o555)
    verify_tree(stage, request.hashes)


def _fsync_directory(path: Path) -> None:
    """Persist the entries of directory *path*."""
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _app_server_version(final: Path, target: str, home: str) -> bytes:
    """Return the ``--version`` output of the installed app-server.

    It runs from the verified package root, so argv holds no runtime path;
    Windows packages name the program with ``.exe``.
    """
    env = version_environment(target, home)
    if target_spec(target).executable_suffix:
        return subprocess.check_output(
            ["./bin/codex-app-server.exe", "--version"],
            cwd=final,
            env=env,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
    return subprocess.check_output(
        ["./bin/codex-app-server", "--version"],
        cwd=final,
        env=env,
        stderr=subprocess.DEVNULL,
        timeout=20,
    )


def _check_version(final: Path, target: str) -> None:
    """Require the installed app-server to report the pinned version."""
    with tempfile.TemporaryDirectory(prefix="opencuria-codex-version-") as home:
        output = _app_server_version(final, target, home)
    if output.strip() != f"codex-app-server {VERSION}".encode():
        raise ValueError("Invalid Codex executable version")


def _installation_problem(
    final: Path, request: _GuestRequest
) -> InvalidInstallationError | None:
    """Return why the published package is unusable, or None when it is intact."""
    try:
        verify_tree(final, request.hashes)
    except InvalidInstallationError as problem:
        return problem
    try:
        _check_version(final, request.target)
    except (OSError, ValueError, subprocess.SubprocessError):
        return InvalidInstallationError("version_mismatch", request.spec.entrypoint)
    return None


def _install(request: _GuestRequest, parent: Path, final: Path) -> None:
    """Keep an intact package, else publish one verified fresh copy.

    An invalid package is set aside first and deleted once the attempt ends,
    like anything an earlier attempt left behind. A fresh copy that fails
    verification raises :class:`DamagedInstallationError` without a second try.
    """
    _discard_leftovers(parent)
    if not os.path.lexists(final):
        _publish_fresh_copy(request, parent, final)
        return
    problem = _installation_problem(final, request)
    if problem is not None:
        with _set_aside(final, problem):
            _publish_fresh_copy(request, parent, final)


def _publish_fresh_copy(request: _GuestRequest, parent: Path, final: Path) -> None:
    """Publish and reverify one fresh copy where no installation is."""
    _check_archive(request)
    stage = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX, dir=parent))
    try:
        _fill_stage(stage, request)
        publish_directory(stage, final)
    except InvalidInstallationError as exc:
        _remove_tree(stage)
        raise DamagedInstallationError(
            "Fresh Codex package failed verification"
        ) from exc
    except BaseException:
        _remove_tree(stage)
        raise
    _fsync_directory(parent)
    if _installation_problem(final, request) is not None:
        raise DamagedInstallationError("Fresh Codex package failed verification")


def guest_main() -> None:
    """Install or replace under a guest lock with no-replace renames, or reverify."""
    request = _guest_request(sys.argv[1:])
    install = request.action == "install"
    safe_directory(request.root, create=install)
    parent = request.root / "codex-agent"
    safe_directory(parent, create=install)
    final = parent / VERSION
    lock_fd = os.open(
        parent / ".install-lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    try:
        lock = os.fstat(lock_fd)
        if not stat.S_ISREG(lock.st_mode) or lock.st_nlink != 1:
            raise ValueError("Unsafe Codex installation lock")
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        if install:
            _install(request, parent, final)
        else:
            _discard_leftovers(parent)
            verify_tree(final, request.hashes)
            _check_version(final, request.target)
        sys.stdout.write(VERSION + "\n")
    finally:
        if install:
            request.source.unlink(missing_ok=True)
        os.close(lock_fd)


if __name__ == "__main__":
    try:
        guest_main()
    except DamagedInstallationError as exc:
        raise SystemExit(EXIT_DAMAGED) from exc
    except Exception as exc:
        # Exit status only: never expose guest output, paths or environment.
        raise SystemExit(4) from exc
