# Sourced by install.sh: names, paths and state shared by the installer's modules.
# shellcheck shell=bash

LOCAL_BACKEND_URL="http://127.0.0.1:8000"

# Compose projects: the infrastructure (compose.yml), one per release
# (<project>-<release with - for .>, compose.release.yml) and the push proxy.
COMPOSE_PROJECT="opencuria"
PUSH_PROJECT="opencuria-push"
RELEASE_SERVICES=(backend webapp recovery execution)
OPENCURIA_IMAGES=(backend webapp push-proxy)
PUSH_UID=10001 # the proxy container's user, reads the provider keys

RUNNER_SERVICE="opencuria-runner"
# Runner storage (runner/.env.example), the unit's StateDirectory and the home
# of root, where the runner keeps its SSH key for workspace VMs.
DATA_DIR="/var/lib/opencuria"
STATE_DIR="/var/lib/opencuria-runner"
ROOT_SHARE_DIR=""
LIBVIRT_URI="qemu:///system"
VM_PREFIX="opencuria-workspace-"
NETWORK_PREFIX="opencuria-ws-"
LIBVIRT_NETWORK_CONF="/etc/libvirt/network.conf"
LIBVIRT_PIN_COMMENT="# Set by the OpenCuria installer: works next to Docker."

# "opencuria update" on the host: the installer of the release in use.
COMMAND="/usr/local/sbin/opencuria"

COMPOSE_FILES=(compose.yml compose.public.yml compose.https.yml compose.preview-ports.yml)
# What the installer creates inside the installation directory.
INSTALL_ENTRIES=(.env .bootstrapped active.json "${COMPOSE_FILES[@]}" Caddyfile gateway releases
  runners runner runner.next runner.new runner.old push-proxy secrets backups update)
# Runner settings that may move storage out of the default directories.
RUNNER_PATH_KEYS=(RUNNER_QEMU_IMAGE_CACHE_DIR RUNNER_QEMU_DISK_DIR
  RUNNER_QEMU_SNAPSHOT_DIR RUNNER_STATE_DIR RUNNER_QEMU_SSH_KEY_PATH)

# Room an update needs: images, and memory for two versions side by side.
IMAGE_SPACE_MB=3000
FILE_SPACE_MB=500
RUNNER_SPACE_MB=700 # a second version of the runner with its Python packages
SIDE_BY_SIDE_MEMORY_MB=1200
BACKUPS_KEPT=3
LOGS_KEPT=20

# Run state
MODE=""      # components to install or update: full, server, runner or proxy
WITH_PROXY=0 # the push proxy is installed or updated in this run
PROXY_NEW=0  # ... and set up for the first time
PUBLIC_URL=""
SETTINGS="" # the .env that release_compose reads, if not that of the installation
RUNNER_INSECURE=false # RUNNER_ALLOW_INSECURE_BACKEND of the runner
DATABASE_RESET=0
INSTALLED_TAG="" # OPENCURIA_TAG of the existing installation
FROM=""          # release that serves now: a release ID, unversioned or nothing

# load_context: everything that depends on the installation directory.
load_context() {
  UPDATE_DIR="${INSTALL_DIR}/update"
  JOURNAL_FILE="${UPDATE_DIR}/journal.json"
  RESULT_FILE="${UPDATE_DIR}/last.json"
  SAVED_DIR="${UPDATE_DIR}/saved"
  RELEASES_DIR="${INSTALL_DIR}/releases"
  BACKUP_DIR="${INSTALL_DIR}/backups"
  GATEWAY_DIR="${INSTALL_DIR}/gateway"
  ACTIVE_FILE="${INSTALL_DIR}/active.json"
  RUNNERS_DIR="${INSTALL_DIR}/runners"
  PUSH_DIR="${INSTALL_DIR}/push-proxy"
  ROOT_SHARE_DIR="$(getent passwd root | cut -d: -f6)" || true
  ROOT_SHARE_DIR="${ROOT_SHARE_DIR:-/root}/.local/share/opencuria"
  # Compose reads them from .env; the caller's environment must not win. The installer
  # has variables of the same names, so they stay but are no longer passed on.
  # shellcheck disable=SC2046 # names without spaces
  export -n "${!COMPOSE_@}" $(grep -ohE '\$\{[A-Z][A-Z0-9_]*' "${RELEASE_DIR}"/{,push-proxy/}compose*.yml |
    cut -c 3- | sort -u | grep -v '^OPENCURIA_')
  local project
  project="$(env_value "${INSTALL_DIR}/.env" COMPOSE_PROJECT_NAME)"
  if [[ "${project}" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then COMPOSE_PROJECT="${project}"; fi
  DB_VOLUME="${COMPOSE_PROJECT}_pgdata"
}

with_server() { [[ "${MODE}" == full || "${MODE}" == server ]]; }
with_runner() { [[ "${MODE}" == full || "${MODE}" == runner ]]; }
needs_docker() { with_server || [[ "${WITH_PROXY}" -eq 1 ]]; }

# -- helpers ---------------------------------------------------------------

flush() { sync "$@" 2>/dev/null || sync; } # flush PATH...: to disk

# replace_file FILE [MODE]: FILE becomes standard input in one atomic step.
replace_file() {
  local file tmp
  file="$(readlink -f "$1")"
  tmp="${file}.new.${BASHPID}"
  (umask 077 && cat >"${tmp}") || { rm -f "${tmp}"; return 1; }
  if [[ -n "${2:-}" ]]; then
    chmod "$2" "${tmp}"
  elif [[ -e "${file}" ]]; then
    chmod --reference="${file}" "${tmp}"
    chown --reference="${file}" "${tmp}"
  fi
  flush "${tmp}"
  mv -f "${tmp}" "${file}" || return 1
  flush "${file%/*}"
}

random_string() { # random_string LENGTH, alphanumeric
  head -c 96 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | cut -c "1-$1"
}

# Fernet key: URL-safe base64 of 32 random bytes.
fernet_key() { head -c 32 /dev/urandom | base64 | tr '+/' '-_'; }

# Same shape as secrets.token_urlsafe(48), which the backend issues.
runner_token() { head -c 48 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n'; }

# set_env_values FILE KEY VALUE [KEY VALUE...]: replace or append each KEY=VALUE in
# one atomic step.
set_env_values() {
  local file="$1" text
  shift
  text="$(cat "${file}")"
  while [[ $# -gt 0 ]]; do
    text="$(ENV_KEY="$1" ENV_VALUE="$2" awk '
      BEGIN { key = ENVIRON["ENV_KEY"]; value = ENVIRON["ENV_VALUE"] }
      $0 ~ "^[ \t]*(export[ \t]+)?" key "[ \t]*[=:]" { if (!done) print key "=" value; done = 1; next }
      { print }
      END { if (!done) print key "=" value }
    ' <<<"${text}")"
    shift 2
  done
  [[ "${text}" == "$(cat "${file}")" ]] || replace_file "${file}" <<<"${text}"
}

# lines_to ARRAY TEXT: the non-empty lines of TEXT, deduplicated, into ARRAY.
lines_to() {
  local -n _lines_out="$1"
  local line
  _lines_out=()
  while IFS= read -r line; do
    [[ -n "${line}" && " ${_lines_out[*]-} " != *" ${line} "* ]] || continue
    _lines_out+=("${line}")
  done <<<"$2"
}

# require_env FILE KEY...: stop unless every KEY has a value in FILE.
require_env() {
  local file="$1" key
  shift
  for key in "$@"; do
    [[ -n "$(env_value "${file}" "${key}")" ]] ||
      die "${file} has no ${key}. Restore the file from your backup, or uninstall OpenCuria to start over."
  done
}

bare_domain() { # bare_domain VALUE: VALUE without scheme and trailing slash
  local domain="${1#http://}"
  domain="${domain#https://}"
  printf '%s' "${domain%/}"
}

json_escape() {
  local s="${1//\\/\\\\}"
  s="${s//\"/\\\"}"
  printf '%s' "${s//[[:cntrl:]]/ }"
}

detect_ip() {
  local ip
  ip="$(ip -4 route get 1.1.1.1 2>/dev/null |
    awk '{for (i = 1; i < NF; i++) if ($i == "src") { print $(i + 1); exit }}')" || true
  [[ -n "${ip}" ]] || ip="$(hostname -I 2>/dev/null | awk '{print $1}')" || true
  printf '%s' "${ip:-127.0.0.1}"
}

plural() { # plural COUNT WORD -> "1 VM", "2 VMs"
  if [[ "$1" -eq 1 ]]; then printf '%s %s' "$1" "$2"; else printf '%s %ss' "$1" "$2"; fi
}

# uptime_s: seconds since the host started, for deadlines. SECONDS follows the clock,
# which jumps on a host that has just started and gets the time.
uptime_s() {
  local uptime
  read -r uptime _ </proc/uptime
  printf '%s' "${uptime%%.*}"
}

has_systemd() { command -v systemctl >/dev/null && [[ -d /run/systemd/system ]]; }

# free_mb PATH: free space of the file system that holds PATH (or will hold it).
free_mb() {
  local path="$1"
  while [[ ! -e "${path}" ]]; do path="${path%/*}"; path="${path:-/}"; done
  df -Pk "${path}" | awk 'NR == 2 { print int($4 / 1024) }'
}

# -- prompts (read from the terminal: stdin is the script under curl | bash) --

# ask VAR PROMPT [DEFAULT]
ask() {
  local _ask_reply="" _ask_prompt="$2"
  [[ -z "${3:-}" ]] || _ask_prompt+=" [$3]"
  if [[ "${TTY}" -eq 1 ]]; then
    read -r -p "${_ask_prompt}: " _ask_reply </dev/tty || true
  fi
  printf -v "$1" '%s' "${_ask_reply:-${3:-}}"
}

# ask_secret VAR PROMPT
ask_secret() {
  local _ask_reply=""
  if [[ "${TTY}" -eq 1 ]]; then
    read -r -s -p "$2: " _ask_reply </dev/tty || true
    printf '\n' >/dev/tty
  fi
  printf -v "$1" '%s' "${_ask_reply}"
}

# confirm PROMPT -> 0 for yes (default), 1 for no
confirm() {
  local reply=""
  [[ "${TTY}" -eq 1 ]] || return 0
  # A terminal that is gone is no consent.
  read -r -p "$1 [Y/n]: " reply </dev/tty || return 1
  [[ ! "${reply}" =~ ^[Nn] ]]
}

# allow_plain_http REASON: continue only with --insecure-http or an explicit
# "yes" on the terminal; plain HTTP exposes passwords and tokens in transit.
allow_plain_http() {
  local reply=""
  [[ "${INSECURE_HTTP}" -eq 0 ]] || return 0
  if [[ "${TTY}" -eq 1 ]]; then
    warn "$1: passwords and tokens would cross the network unencrypted."
    read -r -p "Use plain HTTP anyway? [y/N]: " reply </dev/tty || true
    if [[ "${reply}" =~ ^[Yy]([Ee][Ss])?$ ]]; then
      INSECURE_HTTP=1
      return 0
    fi
  fi
  die "$1. Use a domain for HTTPS (--domain) or an https:// URL (--url), or pass --insecure-http to accept plain HTTP."
}
