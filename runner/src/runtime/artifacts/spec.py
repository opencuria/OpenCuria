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
CLAUDE_VERSION = "2.1.321"
CLAUDE_RELEASES = f"https://downloads.claude.ai/claude-code-releases/{CLAUDE_VERSION}/"

CLAUDE_RELEASE_MANIFEST_SHA256 = (
    "d073d63928081951b871b35780d7abc83c26fa9b8b97f1ace64fc90d4591d325"
)

# Canonical hash of artifact_manifest.json with this field replaced by "x".
CLAUDE_ARTIFACT_SPEC_SHA256 = (
    "1bd56c51074c9a2a3d62ef82a7f072b0db8c74bb521f2732178118fe09ec74b0"
)

CLAUDE_PLATFORM_PINS = {
    "linux-x64": (
        "426c33815ca6645a772f722fbff10dbf2cbdb124a8aeab733c1365dbf8bbf61f",
        341910032,
    ),
    "linux-arm64": (
        "6bea0633074627ba79328e00115ed0588c3acf906a8463612b25db696dbfd3f0",
        341501368,
    ),
    "linux-x64-musl": (
        "efc4a3d94daf10c550cde589a4add37f67519be54252ba88f27e9627f7ad62b4",
        328366664,
    ),
    "linux-arm64-musl": (
        "d223ea603b4fe8521d35a47f1972fbb36f1028a40927f16160e6258e0b92d597",
        325808392,
    ),
    "win32-x64": (
        "e6dae5fc45902b15751f2591a02f51760351c4788c5fd8291b3f1443d40c13a4",
        346487456,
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

# Fixed shell installer; paths and expected values are manager-generated.
# It hashes a staged file, validates the real version and publishes through a
# same-directory hard-link so a concurrent/active binary is never replaced.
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
case "$stage_name" in .claude-stage-[0-9a-f]*) ;; *) exit 2 ;; esac
[ "${#stage_name}" -eq 46 ] || exit 2
stage=
cleanup() { [ -z "$stage" ] || rm -f "$stage"; rm -f "$source"; }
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
final=$version_dir/$binary
sha() { sha256sum "$1" | cut -d ' ' -f 1; }
valid() {
    [ -f "$1" ] && [ ! -L "$1" ] && [ "$(sha "$1")" = "$digest" ] || return 1
    output=$("$1" --version 2>/dev/null) || return 1
    [ "${output%% *}" = "$version" ]
}
if [ -e "$final" ] || [ -L "$final" ]; then
    valid "$final" || exit 4
    printf '%s\n' "$version"
    exit 0
fi
[ -f "$source" ] && [ ! -L "$source" ] && [ "$(sha "$source")" = "$digest" ] || exit 5
stage=$version_dir/$stage_name$suffix
( set -C; : > "$stage" ) || exit 6
cat "$source" > "$stage"
chmod 555 "$stage"
valid "$stage" || exit 7
if ! ln "$stage" "$final" 2>/dev/null; then
    valid "$final" || exit 8
fi
printf '%s\n' "$version"
"""
)


class ArtifactProvisionError(RuntimeError):
    """Raised when a pinned runtime artifact cannot be provisioned safely."""


class ArtifactRequestError(ValueError):
    """Raised for safe caller/platform validation errors."""
