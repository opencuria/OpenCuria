"""Pinned artifact identities, guest install scripts and request errors."""

from __future__ import annotations

from pathlib import Path

import aiohttp

ARTIFACT_MANIFEST_PATH = Path(__file__).parents[1] / "artifact_manifest.json"

ARTIFACT_DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=600, connect=20, sock_read=60)

ARTIFACT_DOWNLOAD_CHUNK_SIZE = 1024 * 1024

ARTIFACT_MAX_DOWNLOAD_SIZE = 352 * 1024 * 1024

ARTIFACT_GUEST_ROOT = "/opt/opencuria/runtimes"

#: The Claude Code release the runner provisions; its signed release folder.
CLAUDE_VERSION = "2.1.354"
CLAUDE_RELEASES = f"https://downloads.claude.ai/claude-code-releases/{CLAUDE_VERSION}/"

CLAUDE_RELEASE_MANIFEST_SHA256 = (
    "d3f9e62a8111b4a09fb9187d877523ab1f199b374ab15c4a23e1ce13ca1d343b"
)

# Canonical hash of artifact_manifest.json with this field replaced by "x".
CLAUDE_ARTIFACT_SPEC_SHA256 = (
    "1d50bb90214824cc513f18fdb85b3863b72e47ce990ab7bdf05faaa3c9926ee9"
)

CLAUDE_PLATFORM_PINS = {
    "linux-x64": (
        "90de4f327e39b750d9592f5c5254b398f43b5dbc6faa91dc688b7006966ed7e5",
        326361776,
    ),
    "linux-arm64": (
        "55193c39ec51dd1c4629b69717761f1ce4ff2fa1f119f8d9d99e5a23c27546ef",
        350545480,
    ),
    "linux-x64-musl": (
        "2bc73f664d12b392fbe6d492e6b947734dc0b23d8b957749bef34c728a02b092",
        317002960,
    ),
    "linux-arm64-musl": (
        "d2d5cae70e2ccbcf85a6fa04b40b302c92d4aa22b26926f2162a3ddf9a72bc93",
        341865496,
    ),
    "win32-x64": (
        "93abcc68fac0d2ae8fd38ad83a4e87318b899e441faf9ab1403632f380bd874f",
        328441504,
    ),
}


def claude_binary_name(platform_key: str) -> str:
    """Name of the release binary; native Windows programs need ``.exe``."""
    return "claude.exe" if platform_key.startswith("win32-") else "claude"


# This is executed inside the guest; its only output is the platform key.
# Windows guests run it in MSYS2 (Cygwin runtime), whose uname reports MSYS_NT-*.
GUEST_PLATFORM_PROBE = """\
set -eu
case "$(uname -s)" in
    MSYS_NT-*|CYGWIN_NT-*)
        [ "$(uname -m)" = x86_64 ] || exit 1
        printf 'win32-x64\\n'
        exit 0
        ;;
esac
[ "$(uname -s)" = Linux ] || exit 1
case "$(uname -m)" in
    x86_64|amd64) arch=x64 ;;
    aarch64|arm64) arch=arm64 ;;
    *) exit 1 ;;
esac
if [ -e /lib/libc.musl-x86_64.so.1 ] || [ -e /lib/libc.musl-aarch64.so.1 ] || (command -v ldd >/dev/null 2>&1 && ldd /bin/ls 2>&1 | grep -qi musl); then
    libc=-musl
else
    libc=
fi
printf 'linux-%s%s\\n' "$arch" "$libc"
"""

#: Exit status of every guest installer when a fresh copy of the pinned runtime
#: fails verification or an invalid installation cannot be set aside.
GUEST_EXIT_DAMAGED = 9

#: Why a guest installer set an existing installation aside. It reports
#: ``invalid <reason> <file> <found sha256>`` before its version line; ``-``
#: stands for a file or hash it does not name.
INVALID_INSTALLATION_REASONS = frozenset(
    {
        "hash_mismatch",
        "version_mismatch",
        "missing_file",
        "extra_file",
        "wrong_type",
        "wrong_mode",
    }
)

# Fixed shell installer; paths and expected values are manager-generated.
# It hashes a staged file, validates the real version and publishes through a
# same-directory hard-link, so it never overwrites a binary. An invalid binary
# is renamed aside under the guest lock (running programs keep its inode),
# replaced once and the set-aside copy deleted on exit; a copy still in use
# (Windows) goes on the next run, like the stage of an attempt that was killed.
# The binary name is "claude" or, on Windows guests, "claude.exe": Windows only
# executes native programs whose name ends in .exe, so the stage keeps it too.
GUEST_VERIFY = r"""\
set -eu
runtime_root=$1 digest=$2 version=$3 binary=$4
case "$binary" in claude|claude.exe) ;; *) exit 4 ;; esac
case "$runtime_root" in /*) ;; *) exit 4 ;; esac
case "$runtime_root" in *[!A-Za-z0-9/_-]*|*/../*|*/..) exit 4 ;; esac
path=$runtime_root
while [ "$path" != / ]; do
    [ ! -L "$path" ] || exit 4
    [ -d "$path" ] || exit 4
    path=${path%/*}
    [ -n "$path" ] || path=/
done
root=$runtime_root/claude-agent
version_dir=$root/$version
final=$version_dir/$binary
[ -d "$root" ] && [ ! -L "$root" ] || exit 4
[ -d "$version_dir" ] && [ ! -L "$version_dir" ] || exit 4
[ -f "$final" ] && [ ! -L "$final" ] || exit 4
[ "$(sha256sum "$final" | cut -d ' ' -f 1)" = "$digest" ] || exit 4
output=$("$final" --version 2>/dev/null) || exit 4
[ "${output%% *}" = "$version" ] || exit 4
rm -rf -- "$version_dir"/.claude-corrupt-* 2>/dev/null || :
printf '%s\n' "$version"
"""

GUEST_INSTALLER = (
    r"""\
set -eu
source=$1 digest=$2 version=$3 stage_name=$4 runtime_root=$5 binary=$6
case "$binary" in claude|claude.exe) ;; *) exit 2 ;; esac
suffix=${binary#claude}
case "$runtime_root" in /*) ;; *) exit 2 ;; esac
case "$runtime_root" in *[!A-Za-z0-9/_-]*|*/../*|*/..) exit 2 ;; esac
case "$version" in """
    + CLAUDE_VERSION
    + r""") ;; *) exit 2 ;; esac
case "$digest" in *[!0-9a-f]*|'') exit 2 ;; esac
[ "${#digest}" -eq 64 ] || exit 2
case "$stage_name" in .claude-stage-*) ;; *) exit 2 ;; esac
token=${stage_name#.claude-stage-}
case "$token" in *[!0-9a-f]*) exit 2 ;; esac
[ "${#token}" -eq 32 ] || exit 2
stage= aside=
cleanup() {
    [ -z "$stage" ] || rm -f "$stage"
    [ -z "$aside" ] || rm -rf -- "$aside" 2>/dev/null || :
    rm -f "$source"
}
trap cleanup EXIT HUP INT TERM
mkdir -p "$runtime_root"
path=$runtime_root
while [ "$path" != / ]; do
    [ ! -L "$path" ] && [ -d "$path" ] || exit 3
    path=${path%/*}
    [ -n "$path" ] || path=/
done
root=$runtime_root/claude-agent
version_dir=$root/$version
for directory in "$root" "$version_dir"; do
    if [ -L "$directory" ]; then exit 3; fi
    if [ ! -e "$directory" ]; then mkdir "$directory"; chmod 755 "$directory"; fi
    [ -d "$directory" ] && [ ! -L "$directory" ] || exit 3
done
lock=$root/.install-lock
[ ! -L "$lock" ] || exit 3
exec 9>>"$lock"
[ -f "$lock" ] && [ ! -L "$lock" ] || exit 3
flock 9 || exit 3
rm -rf -- "$version_dir"/.claude-corrupt-* "$version_dir"/.claude-stage-* \
    2>/dev/null || :
final=$version_dir/$binary
sha() { sha256sum "$1" | cut -d ' ' -f 1; }
# Returns whether $1 is the pinned binary; else $reason (and $found) say why.
check() {
    reason=wrong_type
    found=-
    [ -f "$1" ] && [ ! -L "$1" ] || return 1
    reason=hash_mismatch
    found=$(sha "$1")
    [ "$found" = "$digest" ] || return 1
    reason=version_mismatch
    output=$("$1" --version 2>/dev/null) || return 1
    [ "${output%% *}" = "$version" ]
}
if [ -e "$final" ] || [ -L "$final" ]; then
    if check "$final"; then
        printf '%s\n' "$version"
        exit 0
    fi
    printf 'invalid %s %s %s\n' "$reason" "$binary" "$found"
    mv -f -- "$final" "$version_dir/.claude-corrupt-$token" 2>/dev/null || exit 9
    aside=$version_dir/.claude-corrupt-$token
fi
[ -f "$source" ] && [ ! -L "$source" ] && [ "$(sha "$source")" = "$digest" ] || exit 5
stage=$version_dir/$stage_name$suffix
( set -C; : > "$stage" ) || exit 6
cat "$source" > "$stage"
chmod 555 "$stage"
check "$stage" || exit 9
if ! ln "$stage" "$final" 2>/dev/null; then
    check "$final" || exit 8
fi
printf '%s\n' "$version"
"""
)


class ArtifactProvisionError(RuntimeError):
    """Raised when a pinned runtime artifact cannot be provisioned safely."""


class ArtifactDamagedError(ArtifactProvisionError):
    """The guest holds a damaged runtime that a fresh copy could not replace."""

    def __init__(self) -> None:
        """Use the one fixed, guest-output-free text callers may show."""
        super().__init__("Installed runtime is damaged and could not be replaced")


class ArtifactRequestError(ValueError):
    """Raised for safe caller/platform validation errors."""
