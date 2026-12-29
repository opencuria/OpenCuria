#!/usr/bin/env bash
# OpenCuria installer: control plane (Docker Compose), QEMU runner (systemd) or both;
# with --proxy also the push proxy for the mobile app (Docker Compose).
#
#   curl -fsSL https://opencuria.dev/install.sh | sudo bash    a new installation
#   sudo opencuria update                                      on its host from then on
#
# opencuria.dev/install.sh redirects to this file on main (raw.githubusercontent.com),
# the command opencuria is a link to it in the installed release. It finds the release to
# install, checks its signature and hands over to the installer of that release: the same
# file with its modules in installer/. Everything runs from main() so a truncated download
# never executes half a script.

set -Eeuo pipefail

REPO="opencuria/OpenCuria"
INSTALL_URL="https://opencuria.dev/install.sh"
# Where releases come from. A host may name mirrors in its .env (same names).
RELEASE_POINTERS="https://raw.githubusercontent.com/${REPO}/releases"
RELEASE_FILES="https://github.com/${REPO}/releases/download"
# Branch sources and image names, only for installations without a signing key.
RELEASE_SOURCES="https://github.com/${REPO}/archive"
SOURCE_IMAGES="ghcr.io/opencuria"
MIRROR_KEYS=(OPENCURIA_RELEASE_POINTERS OPENCURIA_RELEASE_FILES OPENCURIA_RELEASE_SOURCES
  OPENCURIA_SOURCE_IMAGES)
# What a release needs of the source tree.
RELEASE_ENTRIES=(install.sh installer compose.yml compose.release.yml compose.public.yml
  compose.https.yml compose.preview-ports.yml Caddyfile runner push-proxy/compose.yml
  push-proxy/compose.colocated.yml push-proxy/Caddyfile)
RELEASE_ENTRIES_OPTIONAL=(backend/systemd release-keys compatibility.toml)

VERSION_PATTERN='^(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})(-dev\.(0|[1-9][0-9]{0,8}))?$'
LOCAL_VERSION="0.0-local" # a build without a release: development, never too old
EXIT_BUSY=75              # another installer runs

# Apps of the published OpenCuria app; a proxy only reaches apps whose keys it holds.
PUSH_APP_IDS_DEFAULT="com.opencuria.mobile,com.opencuria.mobile.dev"
RUNNER_UNIT="/etc/systemd/system/opencuria-runner.service"

# Options every version of this file understands; installer/options.sh reads the rest.
ACTION=""
INSTALL_DIR="/opt/opencuria"
DIR_SET=0
VERSION="latest"
VERSION_SET=0
SOURCE_DIR=""
RELEASE_DIR="" # --release: the checked release whose installer this is
ASSUME_YES=0
OPTIONS=() # everything else, as passed

# Run state
TTY=0
WORK_DIR="" # downloads, removed at the end
CURRENT_STEP="Preparing"
LOG_FILE=""
TARGET_DIR="" # the release to hand over to
TARGET_VERSION=""
SOURCE_COMMIT=""
LAST_ERROR=""
HANDED_SOURCE="" # a download of the installer from before releases, ours to remove

usage() {
  cat <<EOF
Install, update or uninstall OpenCuria on this host.

Usage:
  curl -fsSL ${INSTALL_URL} | sudo bash [-s -- ACTION OPTIONS]
  sudo opencuria [ACTION] [OPTIONS]     where it is installed; use it for updates

Actions (asked interactively when omitted):
  full       Install the control plane and a runner on this host, wired together
  server     Install the control plane only: backend, web app, PostgreSQL, Redis,
             HTTPS proxy
  runner     Install a runner only, connected to an existing control plane
  proxy      Install the push proxy only (implies --proxy)
  update     Update what is installed; configuration and data are kept
             (on the installed version: apply a changed .env, repair)
  runner-update
             Update only the runner on this host, to the version of its control plane
  status     Show versions, containers, an interrupted update and backups
  uninstall  Remove OpenCuria completely: workspaces, images, database, files

On a host that already runs OpenCuria the installer offers update and uninstall;
without a terminal it updates. When an update fails, the old version keeps running.
Updates stay on the installed channel (latest or dev) unless --version or --dev selects
another, and include an installed push proxy. A host that only runs a runner gets the
version of its control plane.

Options:
  --domain NAME          Public domain; HTTPS via Let's Encrypt (DNS must point
                         here, ports 80/443 open). Required unless
                         --insecure-http is given.
  --insecure-http        Accept plain HTTP: a control plane on this host's IP
                         address, or a runner connecting to an http:// URL.
                         Passwords and tokens then cross the network unencrypted.
  --admin-email EMAIL    First admin account (new control planes)
  --admin-password PASS  Its password (default: generated and printed once)
  --url URL              Runner: control plane URL, e.g. https://opencuria.example.com
  --token TOKEN          Runner: token from Settings > Runners > Register Runner
  --dir PATH             Installation directory (default: /opt/opencuria)
  --version VERSION      latest, dev or one release (1.43, 1.44-dev.17)
                         (default: the installed channel, else latest)
  --dev                  Follow the development branch (same as --version dev)
  --source DIR           Install from a source tree on this host instead of a
                         signed release (development)
  -y, --yes              Never prompt; fail when a required value is missing.
                         Required to uninstall without a terminal.
  -h, --help             Show this help

Web previews of apps in workspaces (logged-in owners only; README "Web previews"):
  --preview-domain NAME  Previews on <key>.NAME: point the DNS record *.NAME at
                         this host. Each preview gets an HTTPS certificate of its
                         own. NAME is the control plane's domain, one below it or
                         (with HTTPS) a usercontent domain of its own
  --preview-ports RANGE  Previews on these ports of the control plane's host
                         instead, e.g. 8100-8199 (installations without a domain)
  --no-previews          Turn web previews off

Push proxy (relays end-to-end encrypted mobile push; needs the app's APNs/FCM keys):
  --proxy                Also install the push proxy with full or server, or add it
                         to an installed control plane with update
  --proxy-domain NAME    Its own domain; HTTPS via Let's Encrypt (DNS must point here)
  --apns-key FILE        iOS: APNs auth key (.p8) of the team that signs the app
  --apns-key-id ID       Its key ID (default: from the name AuthKey_<ID>.p8)
  --apns-team-id ID      The Apple team ID
  --fcm-key FILE         Android: service account JSON of the app's Firebase project
  --push-app-ids LIST    Bundle IDs / package names it serves, comma-separated
                         (default: ${PUSH_APP_IDS_DEFAULT})
EOF
}

# -- output ----------------------------------------------------------------

exec 3>&2 # messages; what commands print goes to the log of the run
if [[ -t 2 ]]; then
  C_BOLD=$'\033[1m' C_RED=$'\033[31m' C_YELLOW=$'\033[33m' C_GREEN=$'\033[32m'
  C_RESET=$'\033[0m'
else
  C_BOLD="" C_RED="" C_YELLOW="" C_GREEN="" C_RESET=""
fi

# say COLOR LABEL TEXT: to the terminal and to the log. A terminal that is gone
# never ends a run.
say() {
  { printf '%s%s%s%s\n' "$1" "$2" "${1:+${C_RESET}}" "$3" >&3; } 2>/dev/null || true
  [[ -z "${LOG_FILE}" ]] ||
    { printf '%s %s%s\n' "$(date -u +%H:%M:%S)" "$2" "$3" >>"${LOG_FILE}"; } 2>/dev/null || true
}
step() {
  CURRENT_STEP="$*"
  { printf '\n' >&3; } 2>/dev/null || true
  say "${C_BOLD}" "==> $*" ""
}
info() { say "" "    " "$*"; }
warn() { say "${C_YELLOW}" "Warning:" " $*"; }
error() {
  LAST_ERROR="$*"
  say "${C_RED}" "Error:" " $*"
}
die() {
  error "$*"
  [[ -z "${REASON_FILE:-}" ]] || { printf '%s\n' "$*" >"${REASON_FILE}"; } 2>/dev/null || true
  exit 1
}

# Every command that fails unexpectedly ends the run (or the step, which runs in a
# shell of its own) with this message instead of a silent exit. Command
# substitutions leave the report to the shell they run in.
on_error() {
  local command="${4//$'\n'/ }"
  [[ "${BASHPID}" -eq "${STEP_SHELL:-$$}" ]] || exit "$1"
  trap - ERR
  [[ "${#command}" -le 160 ]] || command="${command:0:160}..."
  die "${CURRENT_STEP} failed: \"${command}\" exited with status $1 ($2 line $3)."
}

on_interrupt() {
  trap - ERR
  die "Interrupted during: ${CURRENT_STEP}. Nothing was changed; run the installer again."
}

# remove_download DIR: what an installer that was killed had downloaded.
remove_download() {
  [[ ! "$1" =~ ^/[A-Za-z0-9._/-]+/opencuria-install\.[A-Za-z0-9]+$ ]] || rm -rf "$1"
}

cleanup() {
  [[ -z "${WORK_DIR}" ]] || rm -rf "${WORK_DIR}"
  [[ -z "${HANDED_SOURCE}" ]] || rm -rf "${HANDED_SOURCE}"
}

# -- files and JSON ------------------------------------------------------------

# env_value FILE KEY: the last value of KEY as Compose reads it: "export", quotes, blanks
# around it and a comment behind it do not count.
env_value() {
  local line value="" pattern="^[[:blank:]]*(export[[:blank:]]+)?$2[[:blank:]]*[=:][[:blank:]]*(.*)$"
  [[ -f "$1" ]] || return 0
  while IFS= read -r line || [[ -n "${line}" ]]; do
    [[ "${line}" =~ ${pattern} ]] || continue
    value="${BASH_REMATCH[2]}"
    case "${value}" in
      [\"\']*"${value:0:1}"*) line="${value:0:1}" value="${value:1}" value="${value%%"${line}"*}" ;;
      *) value="${value%% #*}" value="${value%"${value##*[![:space:]]}"}" ;;
    esac
  done <"$1"
  printf '%s' "${value}"
}

# json_flat: the JSON document on standard input as lines "path<TAB>value", where a
# path joins keys and positions with "/". Fails on anything that is not JSON. Escapes
# other than \" \\ \/ stay as they are written.
json_flat() {
  awk '
    function bad() { failed = 1; exit 1 }
    function skip() { while (substr(s, p, 1) ~ /^[ \t\r\n]$/) p++ }
    function text(   c, out) {
      if (substr(s, p, 1) != "\"") bad()
      for (p++; p <= n; p++) {
        c = substr(s, p, 1)
        if (c == "\"") { p++; return out }
        if (c == "\\") {
          c = substr(s, ++p, 1)
          out = out (c == "\"" || c == "\\" || c == "/" ? c : "\\" c)
        } else if (c < " ") bad()
        else out = out c
      }
      bad()
    }
    function value(path,   c, key, i) {
      skip()
      c = substr(s, p, 1)
      if (c == "\"") { print path "\t" text(); return }
      if (c != "{" && c != "[") {
        if (!match(substr(s, p, 40), /^(true|false|null|-?[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?)/)) bad()
        print path "\t" substr(s, p, RLENGTH)
        p += RLENGTH
        return
      }
      p++
      skip()
      if (substr(s, p, 1) == (c == "{" ? "}" : "]")) { p++; return }
      for (i = 0; ; i++) {
        key = i
        if (c == "{") {
          skip()
          key = text()
          skip()
          if (substr(s, p++, 1) != ":") bad()
        }
        value(path == "" ? key : path "/" key)
        skip()
        key = substr(s, p++, 1)
        if (key == (c == "{" ? "}" : "]")) return
        if (key != ",") bad()
      }
    }
    { s = s $0 "\n" }
    END {
      if (failed) exit 1
      n = length(s)
      p = 1
      value("")
      skip()
      if (p <= n) exit 1
    }
  '
}

json_get() { # json_get FLAT PATH: the value at PATH of json_flat's output
  local key value
  while IFS=$'\t' read -r key value; do
    [[ "${key}" != "$2" ]] || { printf '%s' "${value}"; return 0; }
  done <<<"$1"
}

json_file() { # json_file FILE PATH: one value of a JSON file, empty without it
  local flat
  [[ -f "$1" ]] || return 0
  flat="$(json_flat <"$1")" || return 0
  json_get "${flat}" "$2"
}

# -- versions ----------------------------------------------------------------------

valid_version() { [[ "$1" =~ ${VERSION_PATTERN} ]]; }

version_major() { printf '%s' "${1%%.*}"; }

# version_less A B: whether A is older than B; a pre-release precedes its release and
# a local build everything.
version_less() {
  local a b i
  read -ra a <<<"$(version_order "$1")"
  read -ra b <<<"$(version_order "$2")"
  for i in 0 1 2 3; do
    if ((a[i] != b[i])); then ((a[i] < b[i])); return; fi
  done
  return 1
}
version_order() { # MAJOR MINOR RELEASED PRE-RELEASE, for comparison
  if [[ "$1" =~ ${VERSION_PATTERN} ]]; then
    printf '%s %s %s %s' "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}" \
      "$([[ -n "${BASH_REMATCH[3]}" ]] && printf 0 || printf 1)" "${BASH_REMATCH[4]:-0}"
  else
    printf -- '-1 0 0 0'
  fi
}

# -- installed state -----------------------------------------------------------------

# Without --dir: the installation this script belongs to, else the default directory. When
# that holds none, the runner unit or the containers of a release may name another one.
resolve_install_dir() {
  local dir="${SCRIPT_DIR%/releases/*}"
  [[ "${DIR_SET}" -eq 0 ]] || return 0
  if [[ "${dir}" != "${SCRIPT_DIR}" && -f "${dir}/active.json" ]]; then
    INSTALL_DIR="${dir}"
    return 0
  fi
  ! installation_exists || return 0
  dir="$(sed -n 's/^WorkingDirectory=//p' "${RUNNER_UNIT}" 2>/dev/null)" || true
  [[ -n "${dir}" ]] || dir="$(timeout 30 docker container ls -a --filter label=opencuria.release \
    --format '{{.Label "com.docker.compose.project.working_dir"}}' 2>/dev/null | sed -n 1p)" || true
  # The unit names the link runner or the directory of the runner's version.
  case "${dir}" in
    */runner) dir="${dir%/runner}" ;;
    */runners/* | */releases/*) dir="${dir%/*/*}" ;;
    *) return 0 ;;
  esac
  [[ "${dir}" =~ ^/[A-Za-z0-9._-]+/[A-Za-z0-9._/-]+$ && "${dir}" != "${INSTALL_DIR}" && -d "${dir}" ]] ||
    return 0
  INSTALL_DIR="${dir}"
  info "Found the installation in ${INSTALL_DIR}"
}

installation_exists() {
  local entry
  for entry in .env active.json update/journal.json runner runners runner.new runner.old push-proxy; do
    [[ ! -e "${INSTALL_DIR}/${entry}" ]] || return 0
  done
  return 1
}

# The installed release: directory below releases/, or nothing (none, or the layout
# from before releases).
installed_release() { json_file "${INSTALL_DIR}/active.json" release; }

# An installation keeps its channel unless --version or --dev is passed.
installed_tag() {
  local tag
  tag="$(env_value "${INSTALL_DIR}/.env" OPENCURIA_TAG)"
  [[ -n "${tag}" ]] || tag="$(env_value "${INSTALL_DIR}/runner/.env" OPENCURIA_TAG)"
  [[ -n "${tag}" ]] || tag="$(env_value "${INSTALL_DIR}/push-proxy/.env" PUSH_PROXY_TAG)"
  [[ ! "${tag}" =~ ^[A-Za-z0-9._-]+$ ]] || printf '%s' "${tag}"
}

load_mirrors() { # addresses of this host: environment, else its .env
  local key value
  for key in "${MIRROR_KEYS[@]}"; do
    value="${!key:-$(env_value "${INSTALL_DIR}/.env" "${key}")}"
    [[ -n "${value}" ]] || value="$(env_value "${INSTALL_DIR}/runner/.env" "${key}")"
    [[ -n "${value}" ]] || continue
    [[ "${value}" =~ ^[A-Za-z0-9.:/_-]+$ ]] || die "Invalid ${key}: ${value}"
    export "${key}=${value%/}"
  done
  RELEASE_POINTERS="${OPENCURIA_RELEASE_POINTERS:-${RELEASE_POINTERS}}"
  RELEASE_FILES="${OPENCURIA_RELEASE_FILES:-${RELEASE_FILES}}"
  RELEASE_SOURCES="${OPENCURIA_RELEASE_SOURCES:-${RELEASE_SOURCES}}"
  SOURCE_IMAGES="${OPENCURIA_SOURCE_IMAGES:-${SOURCE_IMAGES}}"
}

# -- the version of a runner ------------------------------------------------------------

# control_plane_version URL: what the control plane there says about itself, nothing if
# it is older than releases; fails without an answer.
control_plane_version() {
  local out flat version
  out="$(curl -sS --max-time 15 -w '\n%{http_code}' "${1/#ws/http}/api/v1/version/" 2>/dev/null)" || return 1
  case "${out##*$'\n'}" in
    200) ;;
    404) return 0 ;;
    *) return 1 ;;
  esac
  flat="$(json_flat <<<"${out%$'\n'*}")" || return 0
  version="$(json_get "${flat}" version)"
  if valid_version "${version}" || [[ "${version}" == "${LOCAL_VERSION}" ]]; then printf '%s' "${version}"; fi
}

# follow_control_plane: a runner on a host of its own gets the version of its control
# plane, whatever is the newest, unless --version asks for one.
follow_control_plane() {
  local url="" i version
  [[ "${VERSION_SET}" -eq 0 && -z "${SOURCE_DIR}" ]] || return 0
  if [[ "${ACTION}" != runner-update ]]; then
    [[ ! -f "${INSTALL_DIR}/.env" ]] || return 0
    [[ "${ACTION}" == runner || -f "${INSTALL_DIR}/runner/.env" ]] || return 0
  fi
  for i in "${!OPTIONS[@]}"; do
    if [[ "${OPTIONS[i]}" == --url ]]; then url="${OPTIONS[i + 1]}"; fi
  done
  url="${url:-$(env_value "${INSTALL_DIR}/runner/.env" RUNNER_BACKEND_URL)}"
  url="${url%/}"
  [[ "${url}" =~ ^(https?|wss?)://[A-Za-z0-9.:_-]+$ ]] || return 0 # asked for later
  version="$(control_plane_version "${url}")" ||
    die "Cannot reach the control plane at ${url/#ws/http} from this host."
  valid_version "${version}" || return 0
  info "The control plane at ${url} runs ${version}: the runner gets the same version"
  VERSION="${version}"
}

# -- one installer at a time -----------------------------------------------------------

busy() { error "$* Nothing was changed."; exit "${EXIT_BUSY}"; }

# The lock belongs to this process (descriptor 9, also across exec) and ends with it.
# An installer that died leaves its guard behind (installer/journal.sh), which brings
# the installation into a defined state: wait for that instead of giving up.
take_lock() { # take_lock ACTION
  local file="${INSTALL_DIR}/update/lock" pid="" what="" since="" tries=0
  command -v flock >/dev/null || die "The installer needs flock (package util-linux)."
  if [[ ! /dev/fd/9 -ef "${file}" ]]; then
    install -d -m 755 "${INSTALL_DIR}"
    install -d -m 700 "${INSTALL_DIR}/update"
    exec 9>>"${file}"
  fi
  if ! flock -n 9; then
    # An installer that has only just taken the lock names itself a moment later.
    until read -r pid what since <"${file}"
      [[ "${pid}" =~ ^[0-9]+$ && "/proc/${pid}/fd/9" -ef "${file}" ]] || ((tries++ >= 10)); do
      sleep 0.2
    done
    [[ "${tries}" -gt 10 || "${what}" == resume ]] ||
      busy "Another installer is running on this host: ${what} since ${since} (process ${pid})."
    info "Waiting for an interrupted update to be cleaned up"
    flock -w 1800 9 ||
      busy "The cleanup of an interrupted update is still running after 30 minutes (process ${pid:-unknown}); see ${INSTALL_DIR}/update/log."
  fi
  printf '%s %s %s\n' "$$" "$1" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"${file}"
}

# An update that was cut off: before the switch to the new version it is taken back,
# after it completed. The installer of the version it wanted to install does that.
resume_interrupted() {
  local journal="${INSTALL_DIR}/update/journal.json" to dir status=0
  [[ -f "${journal}" ]] || return 0
  to="$(json_file "${journal}" to)"
  dir="${INSTALL_DIR}/releases/${to}"
  if [[ -z "${to}" || ! -f "${dir}/installer/journal.sh" ]]; then
    # It never got beyond the download.
    remove_download "$(json_file "${journal}" download)"
    rm -rf "${journal}" "${INSTALL_DIR}"/releases/*.partial "${INSTALL_DIR}"/update/{reserve,saved*}
    info "Discarded an interrupted download"
    return 0
  fi
  bash "${dir}/install.sh" resume --dir "${INSTALL_DIR}" --release "${dir}" || status=$?
  ((status < 128)) || exit "${status}"
  [[ ! -f "${journal}" ]] ||
    die "An interrupted update could not be cleaned up (see above). Nothing else was started; run the installer again."
  [[ "${status}" -eq 0 ]] || warn "The interrupted update left something undone (see above); continuing."
  take_lock "${ACTION:-update}" # names this process again
}

# -- trusted releases --------------------------------------------------------------------

has_keys() { compgen -G "$1/release-keys/*.pem" >/dev/null; } # has_keys RELEASE_DIR

require_openssl() {
  local version
  command -v openssl >/dev/null || die "The installer needs openssl 3.0 or newer to check releases."
  version="$(openssl version)"
  [[ "${version}" =~ ^OpenSSL\ ([0-9]+)\. && "${BASH_REMATCH[1]}" -ge 3 ]] ||
    die "This host has ${version%% (*}, which cannot check the signature of a release; OpenSSL 3.0 or newer is required. Nothing was changed."
}

# signed_by KEYS FILE: whether one of the Ed25519 keys in KEYS signed FILE (FILE.sig).
signed_by() {
  local key raw="${WORK_DIR}/signature"
  base64 -d "$2.sig" >"${raw}" 2>/dev/null && [[ "$(wc -c <"${raw}")" -eq 64 ]] || return 1
  for key in "$1"/*.pem; do
    ! openssl pkeyutl -verify -pubin -inkey "${key}" -rawin -in "$2" -sigfile "${raw}" \
      >/dev/null 2>&1 || return 0
  done
  return 1
}

fetch() { # fetch URL FILE [SECONDS], the HTTP status in FETCH_STATUS
  FETCH_STATUS="$(curl -fsSL --retry 3 --connect-timeout 15 --max-time "${3:-60}" -w '%{http_code}' \
    -o "$2" "$1" 2>"${WORK_DIR}/curl.log")"
}
fetch_error() { tail -n 1 "${WORK_DIR}/curl.log" 2>/dev/null || true; }

release_tree() { [[ -f "$1/install.sh" && -d "$1/installer" && -f "$1/compose.release.yml" ]]; }

channel_of() { # channel_of VERSION: main or dev
  if [[ "$1" == dev || "$1" == *-dev.* ]]; then printf dev; else printf main; fi
}

# fetch_pointer CHANNEL: into ${WORK_DIR}/pointer.json. Fails while the project has not
# published a release of this channel yet.
fetch_pointer() {
  local url="${RELEASE_POINTERS}/$1.json"
  fetch "${url}" "${WORK_DIR}/pointer.json" && return 0
  [[ "${FETCH_STATUS}" != 404 ]] || return 1
  die "Could not find out the newest release of $1 (${url}): $(fetch_error)"
}

# choose_release INSTALLED: the version to install next, by the channel's pointer, on a
# host with version INSTALLED or none. The pointer is not signed: it can only choose
# among signed releases of its channel, and every value has to look like a version.
choose_release() {
  local installed="$1" channel flat target path value next="" note="" withdrawn=" "
  channel="$(channel_of "${VERSION}")"
  flat="$(json_flat <"${WORK_DIR}/pointer.json")" && [[ "$(json_get "${flat}" schema)" == 1 ]] ||
    die "${RELEASE_POINTERS}/${channel}.json is not a release pointer this installer understands."
  target="$(json_get "${flat}" version)"
  valid_version "${target}" && [[ "$(channel_of "${target}")" == "${channel}" ]] ||
    die "The release pointer of ${channel} names no valid version."
  if [[ "${VERSION}" != latest && "${VERSION}" != dev ]]; then target="${VERSION}"; fi
  while IFS=$'\t' read -r path value; do
    [[ "${path}" == stops/* || "${path}" == withdrawn/* ]] || continue
    valid_version "${value}" && [[ "${channel}" == dev || "$(channel_of "${value}")" == main ]] ||
      die "The release pointer of ${channel} names an invalid version."
    if [[ "${path}" == withdrawn/* ]]; then
      withdrawn+="${value} "
    # The smallest stop on the way. A new installation has nothing to prepare for one.
    elif [[ -n "${installed}" ]] && version_less "${installed}" "${value}" &&
      version_less "${value}" "${target}" && { [[ -z "${next}" ]] || version_less "${value}" "${next}"; }; then
      next="${value}"
    fi
  done <<<"${flat}"
  if [[ "${withdrawn}" == *" ${installed:-none} "* ]]; then
    note=" ${installed} was withdrawn; the next release will replace it."
  fi
  if [[ "${installed}" == "${target}" ]]; then
    :
  elif [[ "${withdrawn}" == *" ${target} "* ]]; then
    die "OpenCuria ${target} was withdrawn; choose another version. Nothing was changed."
  elif version_less "${target}" "${installed}"; then
    die "OpenCuria ${installed} is installed, newer than ${target}. Downgrades are not supported; nothing was changed.${note}"
  elif [[ "${installed}" == [1-9]* &&
    "$(version_major "${next:-${target}}")" -gt $(($(version_major "${installed}") + 1)) ]]; then
    die "${next:-${target}} skips a major version after ${installed} and the pointer of ${channel} names no stop in between. Nothing was changed."
  elif [[ "${withdrawn}" == *" ${next:-none} "* ]]; then
    die "Updating to ${target} requires ${next} first, which was withdrawn. Try again once another release takes its place. Nothing was changed."
  fi
  if [[ -n "${next}" ]]; then
    info "On the way to ${target} this installation passes through ${next} first"
    export OPENCURIA_NEXT_HOP="${target}" # where the installer of the stop goes on to
    target="${next}"
  fi
  TARGET_VERSION="${target}"
}

# fetch_release VERSION KEYS: the checked files of a release into TARGET_DIR.
fetch_release() {
  local version="$1" keys="$2" dir="${WORK_DIR}/release" name="opencuria-$1.tar.gz" flat sum size
  local url="${RELEASE_FILES}/v$1"
  TARGET_DIR="${INSTALL_DIR}/releases/${version}"
  if release_tree "${TARGET_DIR}" && signed_by "${keys}" "${TARGET_DIR}/release.json"; then return 0; fi
  TARGET_DIR="${dir}"
  mkdir -p "${dir}"
  info "Downloading ${url}"
  { fetch "${url}/release.json" "${WORK_DIR}/release.json" &&
    fetch "${url}/release.json.sig" "${WORK_DIR}/release.json.sig"; } ||
    die "Could not download OpenCuria ${version} from ${url}: $(fetch_error)"
  signed_by "${keys}" "${WORK_DIR}/release.json" ||
    die "The signature of OpenCuria ${version} is not valid. Nothing was changed."
  flat="$(json_flat <"${WORK_DIR}/release.json")" && [[ "$(json_get "${flat}" schema)" == 1 ]] ||
    die "This installer does not understand the release ${version}; get the current one: curl -fsSL ${INSTALL_URL} | sudo bash"
  [[ "$(json_get "${flat}" version)" == "${version}" ]] ||
    die "The files of OpenCuria ${version} belong to $(json_get "${flat}" version). Nothing was changed."
  sum="$(json_get "${flat}" "files/${name}/sha256")"
  size="$(json_get "${flat}" "files/${name}/size")"
  [[ "${sum}" =~ ^[0-9a-f]{64}$ && "${size}" =~ ^[0-9]+$ ]] || die "Release ${version} lists no ${name}."
  fetch "${url}/${name}" "${WORK_DIR}/${name}" 1800 ||
    die "Could not download ${url}/${name}: $(fetch_error)"
  [[ "$(wc -c <"${WORK_DIR}/${name}")" -eq "${size}" &&
    "$(sha256sum <"${WORK_DIR}/${name}")" == "${sum} "* ]] ||
    die "${name} does not match the signed release (damaged download?). Nothing was changed."
  tar -xzf "${WORK_DIR}/${name}" -C "${dir}" --strip-components=1 --no-same-owner ||
    die "Could not unpack ${name}."
  release_tree "${dir}" || die "${name} is not an OpenCuria release."
  mv "${WORK_DIR}/release.json" "${WORK_DIR}/release.json.sig" "${dir}/"
  rm -f "${WORK_DIR}/${name}"
}

# -- sources without a signature ------------------------------------------------------------

# stage_source DIR COMMIT: what a release needs of a source tree, into TARGET_DIR. The
# installer names its images and its release ID once it pulled them (prepare).
stage_source() {
  local source="$1" entry entries=()
  for entry in "${RELEASE_ENTRIES[@]}"; do
    [[ -e "${source}/${entry}" ]] || die "${source} is not an OpenCuria source tree (no ${entry})."
    entries+=("${entry}")
  done
  for entry in "${RELEASE_ENTRIES_OPTIONAL[@]}"; do
    [[ ! -e "${source}/${entry}" ]] || entries+=("${entry}")
  done
  TARGET_DIR="${WORK_DIR}/release"
  mkdir -p "${TARGET_DIR}"
  tar -C "${source}" -cf - --exclude=.venv --exclude=.env --exclude=__pycache__ \
    --exclude='.*_cache' --exclude=runner/tests --exclude=runner/state "${entries[@]}" |
    tar -xf - -C "${TARGET_DIR}" --no-same-owner
  printf '%s\n' "$2" >"${TARGET_DIR}/SOURCE"
}

fetch_source() { # the branch VERSION names, into ${WORK_DIR}/source
  local ref="${VERSION}" url handed="${OPENCURIA_INSTALLER_SOURCE:-}"
  [[ ! -d "${WORK_DIR}/source" ]] || return 0
  # LEGACY(installer-source-handover): the installer from before releases did it itself.
  if [[ -n "${handed}" ]]; then
    release_tree "${handed}" || die "OPENCURIA_INSTALLER_SOURCE=${handed} is not an OpenCuria source tree."
    cp -a "${handed}/." "${WORK_DIR}/source"
    return 0
  fi
  if [[ "${ref}" == *-dev.* ]]; then
    ref=dev
  elif [[ "${ref}" == latest ]] || valid_version "${ref}"; then
    ref=main # a release needs nothing but the keys from its branch
  fi
  url="${RELEASE_SOURCES}/${ref}.tar.gz"
  info "Downloading ${url}"
  mkdir -p "${WORK_DIR}/source"
  fetch "${url}" "${WORK_DIR}/source.tar.gz" 1800 ||
    die "Could not download OpenCuria ${ref} from ${url}: $(fetch_error)"
  tar -xzf "${WORK_DIR}/source.tar.gz" -C "${WORK_DIR}/source" --strip-components=1 --no-same-owner &&
    release_tree "${WORK_DIR}/source" || die "The download from ${url} is not an OpenCuria source archive."
  # GitHub writes the commit into the archive's first header.
  SOURCE_COMMIT="$(gzip -dc "${WORK_DIR}/source.tar.gz" 2>/dev/null | head -c 2048 |
    grep -aoE 'comment=[0-9a-f]{40}' | head -n 1)" || true
  SOURCE_COMMIT="${SOURCE_COMMIT#comment=}"
  rm -f "${WORK_DIR}/source.tar.gz"
}

# select_target: TARGET_DIR with the release to install. The keys of the installed
# version decide; before the first signed one those of this script's own release or of
# the branch. Only while the project has not published a release yet, its branch is
# installed unsigned: never where the keys came with a release.
select_target() {
  local origin channel installed="" missing=""
  if [[ -n "${SOURCE_DIR}" ]]; then
    [[ -d "${SOURCE_DIR}" ]] || die "--source ${SOURCE_DIR} is not a directory."
    warn "Installing from ${SOURCE_DIR}: nobody checks where these files come from."
    stage_source "${SOURCE_DIR}" "$(git -C "${SOURCE_DIR}" rev-parse HEAD 2>/dev/null || true)"
    return 0
  fi
  origin="${INSTALL_DIR}/releases/$(installed_release)"
  has_keys "${origin}" || origin="${SCRIPT_DIR}"
  has_keys "${origin}" || { fetch_source; origin="${WORK_DIR}/source"; }
  channel="$(channel_of "${VERSION}")"
  if ! has_keys "${origin}"; then
    missing="the project has published no key for its releases"
  elif [[ "${VERSION}" != latest && "${VERSION}" != dev ]] && ! valid_version "${VERSION}"; then
    die "--version ${VERSION} is not a release: pass latest, dev or a version such as 1.43."
  elif ! fetch_pointer "${channel}"; then
    missing="the project has published no release of ${channel}"
    [[ ! -f "${origin}/release.json" ]] || die "${missing^}. Nothing was changed."
  fi
  if [[ -n "${missing}" ]]; then
    ! valid_version "${VERSION}" || die "OpenCuria ${VERSION} cannot be checked: ${missing}."
    info "${missing^}: installing its branch, which is not signed"
    fetch_source
    stage_source "${WORK_DIR}/source" "${SOURCE_COMMIT}"
    rm -rf "${WORK_DIR}/source"
    return 0
  fi
  require_openssl
  installed="$(json_file "${INSTALL_DIR}/active.json" version)"
  if [[ "${ACTION}" == runner-update ]]; then installed="$(cat "${INSTALL_DIR}/runner/VERSION" 2>/dev/null)" || true; fi
  # What came before releases counts as older than all of them. An installation that
  # never got as far as its first account is a new one.
  if [[ -z "${installed}" && -f "${INSTALL_DIR}/.bootstrapped" ]]; then installed=0.0; fi
  choose_release "${installed}"
  fetch_release "${TARGET_VERSION}" "${origin}/release-keys"
}

# -- start ------------------------------------------------------------------------------------

# Read the options this file needs; the installer of the release reads the others,
# which may be newer than this file. The word after an unknown option is its value.
scan_options() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      full | server | runner | proxy | update | runner-update | uninstall | status | resume)
        [[ -z "${ACTION}" ]] || die "Pass only one action, not both ${ACTION} and $1."
        ACTION="$1"
        ;;
      --dir) INSTALL_DIR="${2?--dir needs a value}" DIR_SET=1; shift ;;
      --version) VERSION="${2?--version needs a value}" VERSION_SET=1; shift ;;
      --dev) VERSION=dev VERSION_SET=1 ;;
      --source) SOURCE_DIR="${2?--source needs a value}"; shift ;;
      --release) RELEASE_DIR="${2?--release needs a value}"; shift ;;
      -y | --yes) ASSUME_YES=1 ;;
      -h | --help) usage; exit 0 ;;
      --insecure-http | --proxy | --no-previews | --guard) OPTIONS+=("$1") ;;
      --domain | --admin-email | --admin-password | --url | --token | --preview-domain | \
        --preview-ports | --proxy-domain | --apns-key | --apns-key-id | --apns-team-id | \
        --fcm-key | --push-app-ids)
        OPTIONS+=("$1" "${2?$1 needs a value}")
        shift
        ;;
      --*)
        OPTIONS+=("$1")
        if [[ $# -gt 1 && "$2" != -* ]]; then OPTIONS+=("$2"); shift; fi
        ;;
      *) die "Unknown argument: $1 (see --help)" ;;
    esac
    shift
  done
  [[ "${VERSION}" =~ ^[A-Za-z0-9._-]+$ ]] || die "Invalid --version: ${VERSION}"
  # CI tags commit images with the short SHA.
  if [[ "${VERSION}" =~ ^[0-9a-f]{40}$ ]]; then VERSION="${VERSION:0:7}"; fi
  while [[ "${INSTALL_DIR}" == */ ]]; do INSTALL_DIR="${INSTALL_DIR%/}"; done
  # At least two path components: uninstall deletes the installer's files there.
  [[ "${INSTALL_DIR}" =~ ^/[A-Za-z0-9._-]+/[A-Za-z0-9._/-]+$ && "${INSTALL_DIR}" != *..* ]] ||
    die "Invalid --dir: ${INSTALL_DIR} (use a dedicated directory such as /opt/opencuria)"
}

# hand_over DIR ARGS...: the installer of the release in DIR replaces this shell. When
# reading the terminal stops a process, sudo-rs (Ubuntu 26.04) resumes only the one it
# started, so a child's prompts would hang. It removes the download at its end.
hand_over() {
  local dir="$1"
  shift
  export OPENCURIA_DOWNLOAD="${WORK_DIR}"
  exec bash "${dir}/install.sh" "$@" --dir "${INSTALL_DIR}" --release "${dir}"
}

bootstrap() {
  local release tag
  if [[ "${OPENCURIA_INSTALLER_REMOVE_SOURCE:-}" == 1 ]]; then
    HANDED_SOURCE="${OPENCURIA_INSTALLER_SOURCE:-}"
  fi
  say "${C_BOLD}" "OpenCuria installer" ""
  resolve_install_dir
  if installation_exists; then
    if [[ "${ACTION}" != status ]]; then
      take_lock "${ACTION:-update}"
      resume_interrupted
    fi
    [[ "${ACTION}" != resume ]] || exit 0
  elif [[ "${ACTION}" == status || "${ACTION}" == resume ]]; then
    die "OpenCuria is not installed on this host (${INSTALL_DIR})."
  elif [[ -z "${ACTION}" && "${TTY}" -eq 0 ]]; then
    die "No terminal to ask on: pass an action (full, server or runner)."
  fi
  release="$(installed_release)"
  # Both work on what is installed and need no download.
  if [[ "${ACTION}" == status || "${ACTION}" == uninstall ]]; then
    if [[ -n "${release}" ]] && release_tree "${INSTALL_DIR}/releases/${release}"; then
      hand_over "${INSTALL_DIR}/releases/${release}" "$@"
    elif [[ -n "${SCRIPT_DIR}" ]] && release_tree "${SCRIPT_DIR}"; then
      hand_over "${SCRIPT_DIR}" "$@"
    fi
  fi
  tag="$(installed_tag)"
  if [[ "${VERSION_SET}" -eq 0 && -n "${tag}" ]]; then VERSION="${tag}"; fi
  # What an installer left that was killed during its download.
  find "${TMPDIR:-/tmp}" -maxdepth 1 -name 'opencuria-install.*' -user root -mmin +1440 -exec rm -rf {} + || true
  WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/opencuria-install.XXXXXX")"
  load_mirrors
  follow_control_plane
  step "Fetching OpenCuria ${VERSION}"
  select_target
  [[ -z "${HANDED_SOURCE}" ]] || rm -rf "${HANDED_SOURCE}"
  unset OPENCURIA_INSTALLER_SOURCE OPENCURIA_INSTALLER_REMOVE_SOURCE
  hand_over "${TARGET_DIR}" "$@"
}

main() {
  local module script="${BASH_SOURCE[0]:-}"
  unset CDPATH LIMIT # of the caller
  export no_proxy="${no_proxy:-${NO_PROXY:-}},localhost,127.0.0.1,::1"
  scan_options "$@"
  trap 'on_error $? "${BASH_SOURCE[0]##*/}" $LINENO "$BASH_COMMAND"' ERR
  trap on_interrupt INT TERM
  trap cleanup EXIT
  [[ "${EUID}" -eq 0 ]] || die "The installer needs root: run it with sudo."
  if [[ "${ASSUME_YES}" -eq 0 ]] && (exec </dev/tty) 2>/dev/null; then TTY=1; fi
  SCRIPT_DIR="" # empty when the script comes from standard input
  if [[ -f "${script}" ]]; then
    # The command opencuria leads into the installation, whose directory may be a link.
    [[ "$(readlink "${script}")" != /* ]] || script="$(readlink "${script}")"
    SCRIPT_DIR="$(cd "$(dirname "${script}")" && pwd)"
  fi
  if [[ -z "${RELEASE_DIR}" ]]; then bootstrap "$@"; fi
  if [[ "${OPENCURIA_DOWNLOAD:-}" == */opencuria-install.* ]]; then WORK_DIR="${OPENCURIA_DOWNLOAD}"; fi
  unset OPENCURIA_DOWNLOAD
  RELEASE_DIR="$(cd "${RELEASE_DIR}" && pwd)" && release_tree "${RELEASE_DIR}" ||
    die "--release needs the directory of a release."
  for module in "${RELEASE_DIR}"/installer/*.sh; do
    # shellcheck source=/dev/null
    source "${module}"
  done
  installer_main "$@"
}

main "$@"
