#!/usr/bin/env bash
# OpenCuria installer: control plane (Docker Compose), QEMU runner (systemd) or both;
# with --proxy also the push proxy for the mobile app (Docker Compose).
#
#   curl -fsSL https://opencuria.dev/install.sh | sudo bash
#
# opencuria.dev/install.sh redirects to this file on main (raw.githubusercontent.com).
# On a host that already runs OpenCuria it offers to update or to uninstall it.
# See --help for non-interactive use. Everything runs from main() so a truncated
# download never executes half a script.

set -Eeuo pipefail

REPO="opencuria/OpenCuria"
INSTALL_URL="https://opencuria.dev/install.sh"
LOCAL_BACKEND_URL="http://127.0.0.1:8000"

COMPOSE_PROJECT="opencuria"
DB_VOLUME="${COMPOSE_PROJECT}_pgdata"
OPENCURIA_IMAGES=(ghcr.io/opencuria/backend ghcr.io/opencuria/webapp
  ghcr.io/opencuria/push-proxy)

# The push proxy (push-proxy/compose.yml) is its own Compose project.
PUSH_PROJECT="opencuria-push"
PUSH_UID=10001 # the proxy container's user, reads the provider keys
# Apps of the published OpenCuria app; a proxy only reaches apps whose keys it holds.
PUSH_APP_IDS_DEFAULT="com.opencuria.mobile,com.opencuria.mobile.dev"

RUNNER_SERVICE="opencuria-runner"
RUNNER_UNIT="/etc/systemd/system/${RUNNER_SERVICE}.service"
# Runner storage (runner/.env.example), the unit's StateDirectory and the home
# of root, where the runner keeps its SSH key for workspace VMs.
DATA_DIR="/var/lib/opencuria"
STATE_DIR="/var/lib/opencuria-runner"
LIBVIRT_URI="qemu:///system"
VM_PREFIX="opencuria-workspace-"
NETWORK_PREFIX="opencuria-ws-"
LIBVIRT_NETWORK_CONF="/etc/libvirt/network.conf"
LIBVIRT_PIN_COMMENT="# Set by the OpenCuria installer: works next to Docker."

# What the installer creates inside the installation directory.
INSTALL_ENTRIES=(.env .bootstrapped compose.yml Caddyfile secrets runner runner.new runner.old
  push-proxy compose.preview-ports.yml)
# Runner settings that may move storage out of the default directories.
RUNNER_PATH_KEYS=(RUNNER_QEMU_IMAGE_CACHE_DIR RUNNER_QEMU_DISK_DIR
  RUNNER_QEMU_SNAPSHOT_DIR RUNNER_STATE_DIR RUNNER_QEMU_SSH_KEY_PATH)

# Options
ACTION=""
DOMAIN=""
DOMAIN_SET=0
ADMIN_EMAIL=""
ADMIN_PASSWORD=""
PASSWORD_GENERATED=0
BACKEND_URL=""
RUNNER_TOKEN=""
INSTALL_DIR="/opt/opencuria"
DIR_SET=0
VERSION="latest"
VERSION_SET=0
ASSUME_YES=0
INSECURE_HTTP=0 # --insecure-http: plain HTTP control plane or runner connection
PROXY=0 # --proxy: also the push proxy (full, server) or only it (proxy)
PROXY_DOMAIN=""
APNS_KEY_FILE=""
APNS_KEY_ID=""
APNS_TEAM_ID=""
FCM_KEY_FILE=""
PUSH_APP_IDS=""
PREVIEW_DOMAIN="" # --preview-domain: previews on <key>.<domain>
PREVIEW_PORTS=""  # --preview-ports: previews on ports of the control plane's host
PREVIEW_SET=0     # one of them (or --no-previews) was passed

# Run state
MODE="" # components to install or update: full, server, runner or proxy
WITH_PROXY=0 # the push proxy is installed or updated in this run
PROXY_NEW=0  # ... and set up for the first time
TTY=0
SRC_DIR=""
WORK_DIR=""
PUBLIC_URL=""
RUNNER_INSECURE=false # RUNNER_ALLOW_INSECURE_BACKEND of the runner
CURRENT_STEP="Preparing"
ROOT_SHARE_DIR=""
DATABASE_RESET=0
INSTALLED_VERSION="" # OPENCURIA_TAG of the existing installation

# Detected state (detect_files, detect_docker, detect_libvirt)
SERVER_ENV=0
SERVER_READY=0
SERVER_FILES=0
RUNNER_ENV=0
RUNNER_FILES=0
PROXY_ENV=0
PROXY_FILES=0
DOCKER_STATE="missing" # missing, down or up
CP_CONTAINERS=()
CP_RUNNING=0
CP_VOLUMES=()
CP_NETWORKS=()
CP_IMAGES=()
CP_DATA=0
PUSH_CONTAINERS=()
PUSH_RUNNING=0
PUSH_VOLUMES=()
PUSH_NETWORKS=()
LIBVIRT_STATE="missing" # missing, down or up
VM_DOMAINS=()
VM_RUNNING=0
VM_NETWORKS=()
LEFTOVER_PATHS=()

usage() {
  cat <<EOF
Install, update or uninstall OpenCuria on this host.

Usage:
  curl -fsSL ${INSTALL_URL} | sudo bash
  curl -fsSL ${INSTALL_URL} | sudo bash -s -- [ACTION] [OPTIONS]

Actions (asked interactively when omitted):
  full       Install the control plane and a runner on this host, wired together
  server     Install the control plane only: backend, web app, PostgreSQL, Redis,
             HTTPS proxy
  runner     Install a runner only, connected to an existing control plane
  proxy      Install the push proxy only (implies --proxy)
  update     Update what is installed; configuration and data are kept
  uninstall  Remove OpenCuria completely: workspaces, images, database, files

On a host that already runs OpenCuria the installer offers update and uninstall;
without a terminal it updates. Updates stay on the installed version (latest, dev,
a release tag or a commit) unless --version or --dev selects another, and include
the push proxy when it is installed.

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
  --version VERSION      latest, dev, a release tag (v1.0.0) or the short
                         (7-character) SHA of a main or dev commit to install
                         (default: the installed version, else latest)
  --dev                  Follow the development branch (same as --version dev)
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

if [[ -t 2 ]]; then
  C_BOLD=$'\033[1m' C_RED=$'\033[31m' C_YELLOW=$'\033[33m' C_GREEN=$'\033[32m'
  C_RESET=$'\033[0m'
else
  C_BOLD="" C_RED="" C_YELLOW="" C_GREEN="" C_RESET=""
fi

step() {
  CURRENT_STEP="$*"
  printf '\n%s==> %s%s\n' "${C_BOLD}" "$*" "${C_RESET}" >&2
}
info() { printf '    %s\n' "$*" >&2; }
warn() { printf '%sWarning:%s %s\n' "${C_YELLOW}" "${C_RESET}" "$*" >&2; }
die() {
  printf '%sError:%s %s\n' "${C_RED}" "${C_RESET}" "$*" >&2
  exit 1
}

# Every command that fails unexpectedly ends the run with this message instead
# of a silent exit. Subshells leave the report to the main shell.
on_error() {
  [[ "${BASHPID}" -eq "$$" ]] || exit "$1"
  trap - ERR
  printf '%sError:%s %s failed: "%s" exited with status %s (install.sh line %s).\n' \
    "${C_RED}" "${C_RESET}" "${CURRENT_STEP}" "$3" "$1" "$2" >&2
  printf 'Fix the cause and run the installer again; it continues from the current state.\n' >&2
  exit "$1"
}

on_interrupt() {
  trap - ERR
  printf '\n' >&2
  die "Interrupted during: ${CURRENT_STEP}. Run the installer again to continue."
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
  read -r -p "$1 [Y/n]: " reply </dev/tty || true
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

# -- helpers ---------------------------------------------------------------

random_string() { # random_string LENGTH, alphanumeric
  head -c 96 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | cut -c "1-$1"
}

# Fernet key: URL-safe base64 of 32 random bytes.
fernet_key() { head -c 32 /dev/urandom | base64 | tr '+/' '-_'; }

# Same shape as secrets.token_urlsafe(48), which the backend issues.
runner_token() { head -c 48 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n'; }

# set_env_value FILE KEY VALUE: replace or append KEY=VALUE, keep permissions.
set_env_value() {
  local tmp
  tmp="$(mktemp)"
  awk -v key="$2" -v value="$3" '
    index($0, key "=") == 1 { if (!done) print key "=" value; done = 1; next }
    { print }
    END { if (!done) print key "=" value }
  ' "$1" >"${tmp}"
  cat "${tmp}" >"$1"
  rm -f "${tmp}"
}

env_value() { # env_value FILE KEY: last value of KEY, without surrounding quotes
  [[ -f "$1" ]] || return 0
  sed -n "s/^$2=//p" "$1" | tail -n 1 | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/"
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
  printf '%s' "${s//\"/\\\"}"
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

compose() { (cd "${INSTALL_DIR}" && docker compose "$@"); }

push_dir() { printf '%s/push-proxy' "${INSTALL_DIR}"; }

push_compose() { (cd "$(push_dir)" && docker compose "$@"); }

cleanup() { [[ -z "${WORK_DIR}" ]] || rm -rf "${WORK_DIR}"; }

has_systemd() { command -v systemctl >/dev/null && [[ -d /run/systemd/system ]]; }

# -- Docker and libvirt ------------------------------------------------------

docker_ready() { timeout 30 docker info >/dev/null 2>&1; }

# start_daemon NAME READY UNIT ENABLE: start UNIT (with ENABLE=1 also at boot)
# unless READY already succeeds, then wait until it does.
start_daemon() {
  local name="$1" ready="$2" unit="$3" out deadline=$((SECONDS + 90))
  "${ready}" && return 0
  has_systemd || die "${name} is not running. Start it and run the installer again."
  info "Starting ${name}"
  if [[ "$4" -eq 1 ]]; then
    out="$(systemctl enable --now "${unit}.service" 2>&1)" ||
      die "${name} is not running and could not be started: ${out}"
  else
    out="$(systemctl start "${unit}.service" 2>&1)" ||
      die "${name} is not running and could not be started: ${out}"
  fi
  until "${ready}"; do
    ((SECONDS < deadline)) ||
      die "${name} did not become ready. Check: systemctl status ${unit}; journalctl -u ${unit}"
    sleep 2
  done
}

start_docker() { start_daemon Docker docker_ready docker "$1"; } # start_docker ENABLE

virsh_() { timeout 120 virsh -q -c "${LIBVIRT_URI}" "$@"; }

libvirt_ready() { timeout 30 virsh -q -c "${LIBVIRT_URI}" list --name >/dev/null 2>&1; }

# Modular libvirt installs run virtqemud instead of libvirtd.
start_libvirt() {
  local unit=libvirtd
  if has_systemd && ! systemctl cat libvirtd.service >/dev/null 2>&1 &&
    systemctl cat virtqemud.service >/dev/null 2>&1; then
    unit=virtqemud
  fi
  start_daemon libvirt libvirt_ready "${unit}" 0
}

# -- state detection -----------------------------------------------------------

# The runner unit names the installation directory; use it when no --dir was
# passed and the default directory holds no installation.
resolve_install_dir() {
  [[ "${DIR_SET}" -eq 0 && -f "${RUNNER_UNIT}" ]] || return 0
  [[ ! -e "${INSTALL_DIR}/.env" && ! -d "${INSTALL_DIR}/runner" ]] || return 0
  local dir
  dir="$(sed -n 's/^WorkingDirectory=//p' "${RUNNER_UNIT}" | tail -n 1)"
  [[ "${dir}" == */runner ]] || return 0
  dir="${dir%/runner}"
  if [[ "${dir}" =~ ^/[A-Za-z0-9._-]+/[A-Za-z0-9._/-]+$ && "${dir}" != "${INSTALL_DIR}" &&
    -d "${dir}" ]]; then
    INSTALL_DIR="${dir}"
    info "Found the installation in ${INSTALL_DIR}"
  fi
}

# Finish a runner directory swap that an interrupted run left behind.
recover_runner_swap() {
  local dir="${INSTALL_DIR}/runner"
  [[ ! -d "${dir}" ]] || return 0
  if [[ -f "${dir}.new/.env" ]]; then
    mv "${dir}.new" "${dir}"
  elif [[ -d "${dir}.old" ]]; then
    mv "${dir}.old" "${dir}"
  else
    return 0
  fi
  info "Restored ${dir} after an interrupted update"
}

detect_files() {
  SERVER_ENV=0 SERVER_READY=0 SERVER_FILES=0 RUNNER_ENV=0 RUNNER_FILES=0
  PROXY_ENV=0 PROXY_FILES=0 LEFTOVER_PATHS=()
  if [[ -f "${INSTALL_DIR}/.env" ]]; then SERVER_ENV=1; fi
  if [[ -f "${INSTALL_DIR}/.bootstrapped" ]]; then SERVER_READY=1; fi
  if [[ -e "${INSTALL_DIR}/compose.yml" || -e "${INSTALL_DIR}/Caddyfile" ||
    -e "${INSTALL_DIR}/.bootstrapped" || -d "${INSTALL_DIR}/secrets" ]]; then
    SERVER_FILES=1
  fi
  if [[ -f "${INSTALL_DIR}/runner/.env" ]]; then RUNNER_ENV=1; fi
  if [[ -d "${INSTALL_DIR}/runner" || -d "${INSTALL_DIR}/runner.new" ||
    -d "${INSTALL_DIR}/runner.old" || -e "${RUNNER_UNIT}" || -L "${RUNNER_UNIT}" ]]; then
    RUNNER_FILES=1
  fi
  if [[ -f "$(push_dir)/.env" ]]; then PROXY_ENV=1; fi
  if [[ -d "$(push_dir)" ]]; then PROXY_FILES=1; fi
  local path
  for path in "${DATA_DIR}" "${STATE_DIR}" "${ROOT_SHARE_DIR}"; do
    if [[ -e "${path}" ]]; then LEFTOVER_PATHS+=("${path}"); fi
  done
}

# detect_project PROJECT CONTAINERS RUNNING VOLUMES NETWORKS [VOLUME...]: the
# Docker resources of a Compose project into the named variables; the named
# volumes count even when they lost their Compose labels.
detect_project() {
  local _dp_project="$1" _dp_label="label=com.docker.compose.project=$1" _dp_out
  local _dp_running=() _dp_volume
  local -n _dp_containers="$2" _dp_count="$3" _dp_volumes="$4" _dp_networks="$5"
  shift 5
  _dp_out="$(docker container ls -aq --filter "${_dp_label}")" ||
    die "Could not list Docker containers."
  lines_to _dp_containers "${_dp_out}"
  _dp_out="$(docker container ls -q --filter "${_dp_label}" --filter status=running)" ||
    die "Could not list Docker containers."
  lines_to _dp_running "${_dp_out}"
  _dp_count="${#_dp_running[@]}"
  _dp_out="$(docker volume ls -q --filter "${_dp_label}")" || die "Could not list Docker volumes."
  for _dp_volume in "$@"; do
    if docker volume inspect "${_dp_project}_${_dp_volume}" >/dev/null 2>&1; then
      _dp_out+=$'\n'"${_dp_project}_${_dp_volume}"
    fi
  done
  lines_to _dp_volumes "${_dp_out}"
  _dp_out="$(docker network ls -q --filter "${_dp_label}")" || die "Could not list Docker networks."
  lines_to _dp_networks "${_dp_out}"
}

detect_docker() {
  DOCKER_STATE=missing CP_CONTAINERS=() CP_RUNNING=0 CP_VOLUMES=() CP_NETWORKS=() CP_IMAGES=()
  CP_DATA=0 PUSH_CONTAINERS=() PUSH_RUNNING=0 PUSH_VOLUMES=() PUSH_NETWORKS=()
  command -v docker >/dev/null || return 0
  DOCKER_STATE=down
  docker_ready || return 0
  DOCKER_STATE=up
  detect_project "${COMPOSE_PROJECT}" CP_CONTAINERS CP_RUNNING CP_VOLUMES CP_NETWORKS \
    pgdata redisdata backend-runtime caddy-data caddy-config
  if [[ " ${CP_VOLUMES[*]-} " == *" ${DB_VOLUME} "* ]]; then CP_DATA=1; fi
  detect_project "${PUSH_PROJECT}" PUSH_CONTAINERS PUSH_RUNNING PUSH_VOLUMES PUSH_NETWORKS \
    caddy-data caddy-config
  local filters=() image out
  for image in "${OPENCURIA_IMAGES[@]}"; do filters+=(--filter "reference=${image}"); done
  out="$(docker image ls -q "${filters[@]}")" || die "Could not list Docker images."
  lines_to CP_IMAGES "${out}"
}

detect_libvirt() {
  LIBVIRT_STATE=missing VM_DOMAINS=() VM_RUNNING=0 VM_NETWORKS=()
  command -v virsh >/dev/null || return 0
  LIBVIRT_STATE=down
  libvirt_ready || return 0
  LIBVIRT_STATE=up
  local out running=()
  out="$(virsh_ list --all --name)" || die "Could not list libvirt domains (virsh list)."
  lines_to VM_DOMAINS "$(grep "^${VM_PREFIX}" <<<"${out}" || true)"
  out="$(virsh_ list --state-running --name)" || die "Could not list libvirt domains (virsh list)."
  lines_to running "$(grep "^${VM_PREFIX}" <<<"${out}" || true)"
  VM_RUNNING="${#running[@]}"
  out="$(virsh_ net-list --all --name)" || die "Could not list libvirt networks (virsh net-list)."
  lines_to VM_NETWORKS "$(grep "^${NETWORK_PREFIX}" <<<"${out}" || true)"
}

server_installed() {
  [[ "${SERVER_ENV}" -eq 1 || "${SERVER_FILES}" -eq 1 || "${#CP_CONTAINERS[@]}" -gt 0 ||
    "${#CP_VOLUMES[@]}" -gt 0 ]]
}

runner_installed() { [[ "${RUNNER_ENV}" -eq 1 || "${RUNNER_FILES}" -eq 1 ]]; }

proxy_installed() {
  [[ "${PROXY_ENV}" -eq 1 || "${PROXY_FILES}" -eq 1 || "${#PUSH_CONTAINERS[@]}" -gt 0 ||
    "${#PUSH_VOLUMES[@]}" -gt 0 ]]
}

with_server() { [[ "${MODE}" == full || "${MODE}" == server ]]; }
with_runner() { [[ "${MODE}" == full || "${MODE}" == runner ]]; }

# Next to a control plane, its Caddy (or the admin's reverse proxy) owns ports
# 80/443 and serves the push proxy's domain; alone, the push proxy runs a Caddy.
proxy_colocated() { with_server || server_installed; }

# Whether the control plane runs the bundled Caddy (profile proxy); a new one does.
server_caddy() {
  [[ -f "${INSTALL_DIR}/.env" ]] || { with_server; return; }
  [[ ",$(env_value "${INSTALL_DIR}/.env" COMPOSE_PROFILES)," == *,proxy,* ]]
}

proxy_behind_server_caddy() { proxy_colocated && server_caddy; }

# Workspace VMs, networks or storage without an installed runner.
has_leftovers() {
  [[ "${#VM_DOMAINS[@]}" -gt 0 || "${#VM_NETWORKS[@]}" -gt 0 || "${#LEFTOVER_PATHS[@]}" -gt 0 ]]
}

containers_status() { # containers_status RUNNING TOTAL
  case "${DOCKER_STATE}" in
    missing) printf 'Docker is not installed' ;;
    down) printf 'Docker is not running' ;;
    up)
      if [[ "$2" -eq 0 ]]; then
        printf 'no containers'
      else
        printf '%s of %s running' "$1" "$(plural "$2" container)"
      fi
      ;;
  esac
}

runner_status() {
  local state
  has_systemd || { printf 'no systemd'; return 0; }
  if [[ ! -e "${RUNNER_UNIT}" ]]; then
    printf 'service missing'
    return 0
  fi
  state="$(systemctl is-active "${RUNNER_SERVICE}.service" 2>/dev/null)" || true
  printf 'service %s' "${state:-unknown}"
}

show_installation() {
  local url
  printf '\nOpenCuria is installed on this host:\n' >&2
  if server_installed; then
    url="$(env_value "${INSTALL_DIR}/.env" PUBLIC_URL)"
    info "Control plane  ${url:-${INSTALL_DIR}} ($(containers_status "${CP_RUNNING}" "${#CP_CONTAINERS[@]}"))"
  fi
  if proxy_installed; then
    url="$(env_value "$(push_dir)/.env" PUSH_PROXY_DOMAIN)"
    url="${url:+https://${url}}"
    info "Push proxy     ${url:-$(push_dir)} ($(containers_status "${PUSH_RUNNING}" "${#PUSH_CONTAINERS[@]}"))"
  fi
  if runner_installed; then
    url="$(env_value "${INSTALL_DIR}/runner/.env" RUNNER_BACKEND_URL)"
    info "Runner         ${INSTALL_DIR}/runner ($(runner_status)${url:+, control plane ${url}})"
  fi
  case "${LIBVIRT_STATE}" in
    up)
      if [[ "${#VM_DOMAINS[@]}" -gt 0 ]]; then
        info "Workspaces     $(plural "${#VM_DOMAINS[@]}" VM), ${VM_RUNNING} running"
      fi
      ;;
    down) runner_installed && info "Workspaces     unknown: libvirt is not running" ;;
  esac
  return 0
}

# -- arguments -------------------------------------------------------------------

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      full | server | runner | proxy | update | uninstall)
        [[ -z "${ACTION}" ]] || die "Pass only one action, not both ${ACTION} and $1."
        ACTION="$1"
        ;;
      --domain) DOMAIN="${2?--domain needs a value}" DOMAIN_SET=1; shift ;;
      --admin-email) ADMIN_EMAIL="${2?--admin-email needs a value}"; shift ;;
      --admin-password) ADMIN_PASSWORD="${2?--admin-password needs a value}"; shift ;;
      --url) BACKEND_URL="${2?--url needs a value}"; shift ;;
      --token) RUNNER_TOKEN="${2?--token needs a value}"; shift ;;
      --dir) INSTALL_DIR="${2?--dir needs a value}" DIR_SET=1; shift ;;
      --version) VERSION="${2?--version needs a value}" VERSION_SET=1; shift ;;
      --dev) VERSION=dev VERSION_SET=1 ;;
      --insecure-http) INSECURE_HTTP=1 ;;
      --proxy) PROXY=1 ;;
      # The push proxy's settings imply --proxy.
      --proxy-domain) PROXY_DOMAIN="${2?--proxy-domain needs a value}" PROXY=1; shift ;;
      --apns-key) APNS_KEY_FILE="${2?--apns-key needs a value}" PROXY=1; shift ;;
      --apns-key-id) APNS_KEY_ID="${2?--apns-key-id needs a value}" PROXY=1; shift ;;
      --apns-team-id) APNS_TEAM_ID="${2?--apns-team-id needs a value}" PROXY=1; shift ;;
      --fcm-key) FCM_KEY_FILE="${2?--fcm-key needs a value}" PROXY=1; shift ;;
      --push-app-ids) PUSH_APP_IDS="${2?--push-app-ids needs a value}" PROXY=1; shift ;;
      --preview-domain) PREVIEW_DOMAIN="${2?--preview-domain needs a value}" PREVIEW_SET=1; shift ;;
      --preview-ports) PREVIEW_PORTS="${2?--preview-ports needs a value}" PREVIEW_SET=1; shift ;;
      --no-previews) PREVIEW_DOMAIN="" PREVIEW_PORTS="" PREVIEW_SET=1 ;;
      -y | --yes) ASSUME_YES=1 ;;
      -h | --help) usage; exit 0 ;;
      *) die "Unknown argument: $1 (see --help)" ;;
    esac
    shift
  done
  if [[ "${ACTION}" == proxy ]]; then PROXY=1; fi
  if [[ "${PROXY}" -eq 1 && ( "${ACTION}" == runner || "${ACTION}" == uninstall ) ]]; then
    die "--proxy adds the push proxy to full, server or update; the proxy action installs it on its own."
  fi
  if [[ -n "${PREVIEW_DOMAIN}" && -n "${PREVIEW_PORTS}" ]]; then
    die "Pass --preview-domain or --preview-ports, not both."
  fi
  [[ "${VERSION}" =~ ^[A-Za-z0-9._-]+$ ]] || die "Invalid --version: ${VERSION}"
  # CI tags commit images with the short SHA.
  if [[ "${VERSION}" =~ ^[0-9a-f]{40}$ ]]; then VERSION="${VERSION:0:7}"; fi
  while [[ "${INSTALL_DIR}" == */ ]]; do INSTALL_DIR="${INSTALL_DIR%/}"; done
  # At least two path components: uninstall deletes the installer's files there.
  [[ "${INSTALL_DIR}" =~ ^/[A-Za-z0-9._-]+/[A-Za-z0-9._/-]+$ && "${INSTALL_DIR}" != *..* ]] ||
    die "Invalid --dir: ${INSTALL_DIR} (use a dedicated directory such as /opt/opencuria)"
}

# -- action ----------------------------------------------------------------------

# An installation keeps its version (e.g. dev) unless --version or --dev is passed.
resolve_version() {
  INSTALLED_VERSION="$(env_value "${INSTALL_DIR}/.env" OPENCURIA_TAG)"
  [[ -n "${INSTALLED_VERSION}" ]] ||
    INSTALLED_VERSION="$(env_value "${INSTALL_DIR}/runner/.env" OPENCURIA_TAG)"
  [[ -n "${INSTALLED_VERSION}" ]] ||
    INSTALLED_VERSION="$(env_value "$(push_dir)/.env" PUSH_PROXY_TAG)"
  [[ "${INSTALLED_VERSION}" =~ ^[A-Za-z0-9._-]+$ ]] || INSTALLED_VERSION=""
  if [[ "${VERSION_SET}" -eq 0 && -n "${INSTALLED_VERSION}" ]]; then
    VERSION="${INSTALLED_VERSION}"
  fi
}

choose_action() {
  local choice
  if [[ -n "${ACTION}" ]]; then
    return 0
  fi
  if server_installed || runner_installed || proxy_installed; then
    if [[ "${TTY}" -eq 0 ]]; then
      ACTION=update
      info "OpenCuria is installed; updating it (pass uninstall to remove it)."
      return 0
    fi
    show_installation
    local target="version ${VERSION}"
    case "${VERSION}" in
      latest) target="the latest version" ;;
      dev) target="the latest dev build" ;;
    esac
    if [[ "${PROXY}" -eq 1 ]] && server_installed && ! proxy_installed; then
      target+=" and add the push proxy"
    fi
    cat >/dev/tty <<EOF

What do you want to do?
  1) Update to ${target}, keeping configuration and data
  2) Uninstall OpenCuria completely, including all workspaces and data

EOF
    ask choice "Choice" 1
    case "${choice}" in
      1) ACTION=update ;;
      2) ACTION=uninstall ;;
      *) die "Invalid choice: ${choice}" ;;
    esac
    return 0
  fi

  [[ "${TTY}" -eq 1 ]] || die "No terminal to ask on: pass an action (full, server or runner)."
  if has_leftovers; then
    warn "Found remains of an earlier installation (workspace VMs or runner data). To remove them first: curl -fsSL ${INSTALL_URL} | sudo bash -s -- uninstall"
  fi
  if [[ "${PROXY}" -eq 1 ]]; then
    cat >/dev/tty <<'EOF'

What should this host run?
  1) Everything: control plane, push proxy and a runner, wired together
  2) Control plane and push proxy: backend, web app, database, HTTPS proxy, push proxy
  3) Runner only: connect this host to an existing control plane
  4) Push proxy only: relay mobile push for OpenCuria servers

EOF
  else
    cat >/dev/tty <<'EOF'

What should this host run?
  1) Everything: control plane and a runner, wired together
  2) Control plane only: backend, web app, database and HTTPS proxy
  3) Runner only: connect this host to an existing control plane

EOF
  fi
  ask choice "Choice" 1
  case "${choice}" in
    1) ACTION=full ;;
    2) ACTION=server ;;
    3) ACTION=runner PROXY=0 ;;
    4) [[ "${PROXY}" -eq 1 ]] || die "Invalid choice: ${choice}"; ACTION=proxy ;;
    *) die "Invalid choice: ${choice}" ;;
  esac
}

# -- questions -------------------------------------------------------------------

validate_server_env() {
  local env_file="${INSTALL_DIR}/.env"
  # Every 1.0 control plane has a Redis password.
  [[ -n "$(env_value "${env_file}" REDIS_PASSWORD)" ]] ||
    die "This control plane predates OpenCuria 1.0 and cannot be updated: uninstall it (curl -fsSL ${INSTALL_URL} | sudo bash -s -- uninstall) and install fresh."
  require_env "${env_file}" PUBLIC_URL DJANGO_SECRET_KEY DB_PASSWORD CREDENTIAL_ENCRYPTION_KEY
}

collect_server_settings() {
  if [[ "${SERVER_ENV}" -eq 1 ]]; then
    validate_server_env
    [[ "${DOMAIN_SET}" -eq 0 ]] ||
      warn "--domain is ignored for an existing control plane; PUBLIC_URL in ${INSTALL_DIR}/.env stays."
    # The configuration survived but the database did not: bootstrap again.
    if [[ "${SERVER_READY}" -eq 1 && "${DOCKER_STATE}" != down && "${CP_DATA}" -eq 0 ]]; then
      SERVER_READY=0
      DATABASE_RESET=1
      [[ -n "${ADMIN_EMAIL}" ]] ||
        ADMIN_EMAIL="$(head -n 1 "${INSTALL_DIR}/.bootstrapped" 2>/dev/null || true)"
    fi
  else
    if [[ "${CP_DATA}" -eq 1 ]]; then
      die "Found the control plane database (Docker volume ${DB_VOLUME}) but not ${INSTALL_DIR}/.env, which holds its password and encryption key. Restore .env from your backup, or uninstall OpenCuria to start over."
    fi
    if [[ "${DOMAIN_SET}" -eq 0 ]]; then
      ask DOMAIN "Domain pointing to this host, for HTTPS"
    fi
    DOMAIN="$(bare_domain "${DOMAIN}")"
    if [[ -z "${DOMAIN}" ]]; then
      allow_plain_http "No domain: the control plane would serve plain HTTP on $(detect_ip)"
      DOMAIN="$(detect_ip)"
    fi
    [[ "${DOMAIN}" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] ||
      die "Invalid domain: ${DOMAIN}"
    if [[ "$(public_url_for "${DOMAIN}")" == http://* ]]; then
      allow_plain_http "${DOMAIN} gets no HTTPS certificate: the control plane would serve plain HTTP"
    fi
  fi

  if [[ "${SERVER_READY}" -eq 0 ]]; then
    if [[ -z "${ADMIN_EMAIL}" || "${DATABASE_RESET}" -eq 1 ]]; then
      ask ADMIN_EMAIL "Admin email" "${ADMIN_EMAIL}"
    fi
    [[ "${ADMIN_EMAIL}" =~ ^[^[:space:]@]+@[^[:space:]@]+$ ]] ||
      die "A valid admin email is required (--admin-email)."
    if [[ -z "${ADMIN_PASSWORD}" ]]; then
      ask_secret ADMIN_PASSWORD "Admin password (empty: generate one)"
    fi
    if [[ -z "${ADMIN_PASSWORD}" ]]; then
      ADMIN_PASSWORD="$(random_string 20)"
      PASSWORD_GENERATED=1
    fi
    [[ "${#ADMIN_PASSWORD}" -ge 8 ]] || die "The admin password needs at least 8 characters."
  fi
}

# The control plane's URL: configured, or the one this run installs.
server_public_url() {
  if [[ "${SERVER_ENV}" -eq 1 ]]; then
    env_value "${INSTALL_DIR}/.env" PUBLIC_URL
  else
    public_url_for "${DOMAIN}"
  fi
}

# Web previews (PREVIEW_DOMAIN or PREVIEW_PORTS in .env, compose.yml passes them
# on): new control planes ask, updates keep the configured mode unless an
# option changes it.
collect_preview_settings() {
  local env_file="${INSTALL_DIR}/.env" answer url host first last
  if [[ "${PREVIEW_SET}" -eq 0 ]]; then
    if [[ "${SERVER_ENV}" -eq 1 ]]; then
      PREVIEW_DOMAIN="$(env_value "${env_file}" PREVIEW_DOMAIN)"
      PREVIEW_PORTS="$(env_value "${env_file}" PREVIEW_PORTS)"
    elif [[ "${TTY}" -eq 1 ]]; then
      ask answer "Web previews of workspace apps: a domain NAME (DNS *.NAME to this host), ports such as 8100-8199, or empty for none"
      if [[ "${answer}" =~ ^[0-9]+(-[0-9]+)?$ ]]; then
        PREVIEW_PORTS="${answer}"
      else
        PREVIEW_DOMAIN="$(bare_domain "${answer}")"
      fi
    fi
  fi
  url="$(server_public_url)"
  host="${url#*://}"
  host="${host%%/*}"
  host="${host%%:*}"
  if [[ -n "${PREVIEW_PORTS}" ]]; then
    [[ "${PREVIEW_PORTS}" =~ ^([0-9]{4,5})(-([0-9]{4,5}))?$ ]] ||
      die "Invalid --preview-ports ${PREVIEW_PORTS}: use a range such as 8100-8199."
    first="${BASH_REMATCH[1]}"
    last="${BASH_REMATCH[3]:-${first}}"
    ((first >= 1024 && first <= last && last <= 65535 && last - first < 1000)) ||
      die "Invalid --preview-ports ${PREVIEW_PORTS}: up to 1000 ports between 1024 and 65535."
    local port
    for port in 8000 8080 8090; do
      ((port < first || port > last)) ||
        die "--preview-ports ${PREVIEW_PORTS} includes port ${port}, which the control plane uses."
    done
    PREVIEW_PORTS="${first}-${last}"
  fi
  if [[ -n "${PREVIEW_DOMAIN}" ]]; then
    PREVIEW_DOMAIN="$(bare_domain "${PREVIEW_DOMAIN,,}")"
    [[ "${PREVIEW_DOMAIN}" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ && "${PREVIEW_DOMAIN}" == *.* ]] ||
      die "Invalid --preview-domain: ${PREVIEW_DOMAIN}"
    # Below a host name with a dot the previews share the web app's site (the
    # backend's rule); any other domain is a site of its own.
    local same_site=0
    if [[ "${host}" == *.* && ! "${host}" =~ ^[0-9.]+$ &&
      ( "${PREVIEW_DOMAIN}" == "${host}" || "${PREVIEW_DOMAIN}" == *".${host}" ) ]]; then
      same_site=1
    fi
    if [[ "${url}" != https://* && "${same_site}" -eq 0 ]]; then
      die "A preview domain outside ${host} needs HTTPS: its login cookie reaches the web app's iframe only as SameSite=None; Secure."
    fi
  fi
}

# The preview settings into .env, with the Compose file that publishes the
# preview ports in port mode.
apply_preview_settings() {
  local env_file="${INSTALL_DIR}/.env" files="compose.yml"
  install -m 644 "${SRC_DIR}/compose.preview-ports.yml" "${INSTALL_DIR}/"
  set_env_value "${env_file}" PREVIEW_DOMAIN "${PREVIEW_DOMAIN}"
  set_env_value "${env_file}" PREVIEW_PORTS "${PREVIEW_PORTS}"
  if [[ -n "${PREVIEW_PORTS}" ]]; then files+=":compose.preview-ports.yml"; fi
  set_env_value "${env_file}" COMPOSE_FILE "${files}"
}

# preview_directives: what every preview site does. All requests go to the
# backend; the code a page loads, which dev servers send unbundled and
# uncompressed, is compressed. Browsers name those requests (Sec-Fetch-Dest, on
# HTTPS). Pages, API answers and streams pass as they are: nothing secret is
# compressed next to input of others (BREACH) and nothing is held back.
preview_directives() {
  printf '\t@code header_regexp Sec-Fetch-Dest ^(script|style|worker)$\n'
  printf '\tencode @code zstd gzip\n'
  printf '\treverse_proxy backend:8000\n'
}

# preview_site: the Caddy site of the web previews in .env, if any. Every preview
# host reaches the backend, which picks the preview by host. On HTTPS each
# preview host gets its certificate on its first visit, usually the backend's own
# (on_demand_tls in the Caddyfile asks the backend whether the preview exists).
preview_site() {
  local env_file="${INSTALL_DIR}/.env" domain ports url host first last port
  domain="$(env_value "${env_file}" PREVIEW_DOMAIN)"
  ports="$(env_value "${env_file}" PREVIEW_PORTS)"
  url="$(env_value "${env_file}" PUBLIC_URL)"
  if [[ -n "${domain}" ]]; then
    printf '\n# Web previews on %s, added by install.sh.\n' "${domain}"
    if [[ "${url}" == https://* ]]; then
      printf '*.%s {\n\ttls {\n\t\ton_demand\n\t}\n' "${domain}"
      printf '\theader Strict-Transport-Security "max-age=31536000"\n'
    else
      printf 'http://*.%s {\n' "${domain}"
    fi
    preview_directives
    printf '}\n'
  elif [[ -n "${ports}" ]]; then
    host="${url#*://}"
    host="${host%%/*}"
    host="${host%%:*}"
    first="${ports%-*}"
    last="${ports#*-}"
    local addresses=()
    # Caddy site addresses name single ports; one site lists them all.
    for ((port = first; port <= last; port++)); do
      if [[ "${url}" == https://* ]]; then
        addresses+=("https://${host}:${port}")
      else
        addresses+=("http://:${port}")
      fi
    done
    printf '\n# Web previews on ports %s, added by install.sh.\n' "${ports}"
    (IFS=,; printf '%s {\n' "${addresses[*]}") | sed 's/,/, /g'
    preview_directives
    printf '}\n'
  fi
}

collect_runner_settings() {
  local env_file="${INSTALL_DIR}/runner/.env" current_url current_token keep=0
  current_url="$(env_value "${env_file}" RUNNER_BACKEND_URL)"
  current_token="$(env_value "${env_file}" RUNNER_API_TOKEN)"
  # Updates keep the configuration; so do runs without a terminal.
  if [[ "${ACTION}" == update || "${TTY}" -eq 0 ]]; then keep=1; fi

  if [[ "${ACTION}" == full ]]; then
    BACKEND_URL="${LOCAL_BACKEND_URL}"
  elif [[ -z "${BACKEND_URL}" ]]; then
    if [[ -n "${current_url}" && "${keep}" -eq 1 ]]; then
      BACKEND_URL="${current_url}"
    elif [[ "${ACTION}" == update && "${MODE}" == full ]]; then
      BACKEND_URL="${LOCAL_BACKEND_URL}"
    else
      ask BACKEND_URL "Control plane URL (e.g. https://opencuria.example.com)" "${current_url}"
    fi
  fi
  BACKEND_URL="${BACKEND_URL%/}"
  [[ "${BACKEND_URL}" =~ ^(https?|wss?)://[A-Za-z0-9.:_-]+$ ]] ||
    die "Invalid control plane URL: '${BACKEND_URL}' (use https://host[:port], --url)."
  RUNNER_INSECURE=false
  if [[ "${BACKEND_URL}" =~ ^(http|ws):// ]] && ! loopback_url "${BACKEND_URL}"; then
    # An update keeps the plain HTTP connection accepted at installation.
    if [[ "${keep}" -eq 1 && "${BACKEND_URL}" == "${current_url}" &&
      "$(env_value "${env_file}" RUNNER_ALLOW_INSECURE_BACKEND)" == true ]]; then
      INSECURE_HTTP=1
    fi
    allow_plain_http "The runner would send its token unencrypted to ${BACKEND_URL}"
    RUNNER_INSECURE=true
  fi

  if [[ -z "${RUNNER_TOKEN}" ]]; then
    # The local runner of a full installation keeps its token.
    if [[ -n "${current_token}" && ( "${keep}" -eq 1 || "${ACTION}" == full ) ]]; then
      RUNNER_TOKEN="${current_token}"
    elif [[ -n "${current_token}" ]]; then
      ask_secret RUNNER_TOKEN "Runner token (empty: keep the current one)"
      RUNNER_TOKEN="${RUNNER_TOKEN:-${current_token}}"
    elif [[ "${MODE}" == full && "${BACKEND_URL}" == "${LOCAL_BACKEND_URL}" &&
      "${SERVER_READY}" -eq 0 ]]; then
      RUNNER_TOKEN="$(runner_token)" # registered by the control plane bootstrap
    else
      info "Create a runner token in the web app: Settings > Runners > Register Runner."
      ask_secret RUNNER_TOKEN "Runner token"
      [[ -n "${RUNNER_TOKEN}" ]] ||
        die "This runner has no token: create one under Settings > Runners > Register Runner and pass it with --token."
    fi
  fi
  [[ "${RUNNER_TOKEN}" =~ ^[A-Za-z0-9_-]{16,}$ ]] || die "This does not look like a runner token."
}

# Apps reach the push proxy over HTTPS only: a domain name, never an IP address.
valid_proxy_domain() {
  [[ "$1" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ &&
    ! "$1" =~ ^[0-9.]+$ ]]
}

push_platforms() { # "iOS", "Android" or "iOS and Android"
  local platforms=()
  if [[ -n "${APNS_KEY_FILE}" ]]; then platforms+=(iOS); fi
  if [[ -n "${FCM_KEY_FILE}" ]]; then platforms+=(Android); fi
  printf '%s' "${platforms[0]}${platforms[1]:+ and ${platforms[1]}}"
}

validate_proxy_env() {
  local dir
  dir="$(push_dir)"
  require_env "${dir}/.env" PUSH_PROXY_DOMAIN
  [[ -s "${dir}/secrets/handle_keys" ]] ||
    die "${dir}/secrets/handle_keys is missing. Restore it from your backup, or uninstall OpenCuria to start over."
}

collect_proxy_settings() {
  if [[ "${PROXY_ENV}" -eq 1 ]]; then
    validate_proxy_env
    if [[ -n "${PROXY_DOMAIN}${APNS_KEY_FILE}${APNS_KEY_ID}${APNS_TEAM_ID}${FCM_KEY_FILE}${PUSH_APP_IDS}" ]]; then
      warn "Push proxy options are ignored for an existing push proxy; its settings in $(push_dir)/.env stay."
    fi
    PROXY_DOMAIN="$(env_value "$(push_dir)/.env" PUSH_PROXY_DOMAIN)"
    return 0
  fi
  PROXY_NEW=1

  if [[ -z "${PROXY_DOMAIN}" ]]; then
    ask PROXY_DOMAIN "Push proxy domain pointing to this host (e.g. push.example.com)"
  fi
  PROXY_DOMAIN="$(bare_domain "${PROXY_DOMAIN,,}")"
  valid_proxy_domain "${PROXY_DOMAIN}" ||
    die "The push proxy needs its own domain name (--proxy-domain); apps reach it over HTTPS only."
  local server_host="${DOMAIN}"
  if [[ "${SERVER_ENV}" -eq 1 ]]; then
    server_host="$(env_value "${INSTALL_DIR}/.env" PUBLIC_URL)"
    server_host="${server_host#*://}"
    server_host="${server_host%%[:/]*}"
  fi
  if proxy_colocated && [[ "${PROXY_DOMAIN}" == "${server_host,,}" ]]; then
    die "The push proxy needs its own domain, not the control plane's (${server_host})."
  fi

  # Interactively, ask for both platforms unless a key was passed on the command line.
  local ask_keys=0 key_id=""
  if [[ -z "${APNS_KEY_FILE}${FCM_KEY_FILE}" ]]; then ask_keys=1; fi
  if [[ "${ask_keys}" -eq 1 ]]; then
    info "The push proxy holds the push keys of the app it serves (iOS, Android or both)."
    ask APNS_KEY_FILE "APNs auth key file, AuthKey_<ID>.p8 (empty: no iOS)"
  fi
  if [[ -n "${APNS_KEY_FILE}" ]]; then
    [[ -f "${APNS_KEY_FILE}" && -r "${APNS_KEY_FILE}" ]] || die "APNs key not found: ${APNS_KEY_FILE}"
    grep -q -- '-----BEGIN PRIVATE KEY-----' "${APNS_KEY_FILE}" ||
      die "${APNS_KEY_FILE} is not an APNs auth key (.p8)."
    if [[ "${APNS_KEY_FILE##*/}" =~ ^AuthKey_([A-Z0-9]{10})\.p8$ ]]; then
      key_id="${BASH_REMATCH[1]}"
    fi
    [[ -n "${APNS_KEY_ID}" ]] || ask APNS_KEY_ID "APNs key ID" "${key_id}"
    [[ -n "${APNS_TEAM_ID}" ]] || ask APNS_TEAM_ID "Apple team ID"
    [[ "${APNS_KEY_ID}" =~ ^[A-Z0-9]{10}$ ]] ||
      die "A valid APNs key ID (10 characters) is required (--apns-key-id)."
    [[ "${APNS_TEAM_ID}" =~ ^[A-Z0-9]{10}$ ]] ||
      die "A valid Apple team ID (10 characters) is required (--apns-team-id)."
  fi
  if [[ "${ask_keys}" -eq 1 ]]; then
    ask FCM_KEY_FILE "Firebase service account file, .json (empty: no Android)"
  fi
  if [[ -n "${FCM_KEY_FILE}" ]]; then
    [[ -f "${FCM_KEY_FILE}" && -r "${FCM_KEY_FILE}" ]] ||
      die "Firebase service account not found: ${FCM_KEY_FILE}"
    { grep -q '"private_key"' "${FCM_KEY_FILE}" && grep -q '"client_email"' "${FCM_KEY_FILE}"; } ||
      die "${FCM_KEY_FILE} is not a Firebase service account (JSON with client_email and private_key)."
  fi
  [[ -n "${APNS_KEY_FILE}${FCM_KEY_FILE}" ]] ||
    die "The push proxy needs an APNs key (--apns-key) and/or a Firebase service account (--fcm-key)."

  if [[ -z "${PUSH_APP_IDS}" ]]; then
    ask PUSH_APP_IDS "App IDs it serves (bundle IDs / package names)" "${PUSH_APP_IDS_DEFAULT}"
  fi
  PUSH_APP_IDS="${PUSH_APP_IDS// /}"
  [[ "${PUSH_APP_IDS}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*(,[A-Za-z0-9][A-Za-z0-9._-]*)*$ ]] ||
    die "Invalid app IDs: ${PUSH_APP_IDS} (comma-separated bundle IDs / package names, --push-app-ids)."
}

check_runner_host() {
  [[ "$(uname -m)" == "x86_64" ]] || die "The runner needs an x86_64 host."
  [[ -e /dev/kvm ]] ||
    die "/dev/kvm is missing. Enable hardware (or nested) virtualization for this host."
  command -v apt-get >/dev/null || die "The runner installer supports Debian and Ubuntu (apt)."
  has_systemd || die "The runner needs systemd."
}

check_ports_free() {
  # Our own proxies may hold the ports of an earlier, unfinished installation.
  [[ "${SERVER_ENV}" -eq 0 && "${#CP_CONTAINERS[@]}" -eq 0 && "${PROXY_ENV}" -eq 0 &&
    "${#PUSH_CONTAINERS[@]}" -eq 0 ]] || return 0
  command -v ss >/dev/null || return 0
  local port hint="run the control plane behind your own reverse proxy (README)"
  with_server || hint="run the push proxy behind your own reverse proxy (push-proxy/README.md)"
  for port in 80 443; do
    if ss -Hltn "( sport = :${port} )" | grep -q .; then
      die "Port ${port} is already in use. Free it, or ${hint}."
    fi
  done
}

check_backend_reachable() {
  local url="${BACKEND_URL/#ws/http}/api/v1/health/" # ws(s):// speaks http(s) too
  curl -fsS --max-time 15 -o /dev/null "${url}" ||
    die "Cannot reach the control plane at ${url} from this host."
}

# loopback_url URL: whether URL points at this host (localhost or 127.0.0.0/8).
loopback_url() {
  local host="${1#*://}"
  host="${host%%:*}"
  [[ "${host}" == localhost || "${host}" =~ ^127\.[0-9.]+$ ]]
}

public_url_for() {
  if [[ "$1" =~ ^[0-9.]+$ || "$1" != *.* ]]; then
    printf 'http://%s' "$1"
  else
    printf 'https://%s' "$1"
  fi
}

summarize_plan() {
  step "Plan"
  if [[ "${ACTION}" == update ]]; then
    info "Update to ${VERSION}; configuration and data are kept"
  fi
  if with_server; then
    if [[ "${SERVER_ENV}" -eq 1 ]]; then
      info "Control plane in ${INSTALL_DIR}: images ${VERSION}, $(env_value "${INSTALL_DIR}/.env" PUBLIC_URL)"
    else
      info "Control plane in ${INSTALL_DIR}: $(public_url_for "${DOMAIN}")"
    fi
    [[ "${SERVER_READY}" -eq 1 ]] || info "Admin: ${ADMIN_EMAIL}"
    if [[ -n "${PREVIEW_DOMAIN}" ]]; then
      info "Web previews on <key>.${PREVIEW_DOMAIN} (DNS *.${PREVIEW_DOMAIN} to this host)"
    elif [[ -n "${PREVIEW_PORTS}" ]]; then
      info "Web previews on ports ${PREVIEW_PORTS} of this host"
    fi
  fi
  if [[ "${WITH_PROXY}" -eq 1 ]]; then
    if [[ "${PROXY_NEW}" -eq 1 ]]; then
      info "Push proxy in $(push_dir): https://${PROXY_DOMAIN}, for $(push_platforms) apps ${PUSH_APP_IDS}"
      if proxy_behind_server_caddy; then
        info "The control plane serves the push proxy's domain and sends mobile push through it"
      fi
    else
      info "Push proxy in $(push_dir): image ${VERSION}, https://${PROXY_DOMAIN}"
    fi
  fi
  if with_runner; then
    info "Runner in ${INSTALL_DIR}/runner: connects to ${BACKEND_URL}"
  fi
  if [[ "${DATABASE_RESET}" -eq 1 ]]; then
    warn "The database volume ${DB_VOLUME} is missing: a new, empty database is created."
  fi
  if [[ "${INSTALLED_VERSION}" == dev && "${VERSION}" != dev ]]; then
    warn "Leaving dev for ${VERSION}: downgrades are not supported; if dev migrated the database further, the control plane refuses to start."
  fi
  if with_runner && [[ "${RUNNER_FILES}" -eq 1 ]]; then
    warn "Updating restarts the runner; running agent commands are interrupted."
  fi
  confirm "Continue?" || die "Aborted; nothing was changed."
}

# -- source ----------------------------------------------------------------------

source_tree() { [[ -f "$1/install.sh" && -f "$1/compose.yml" && -d "$1/runner" ]]; }

fetch_source() {
  local ref="${VERSION}"
  [[ "${ref}" != "latest" ]] || ref="main"
  local url="https://github.com/${REPO}/archive/${ref}.tar.gz"
  WORK_DIR="$(mktemp -d)"
  info "Downloading ${url}"
  curl -fsSL "${url}" | tar -xz -C "${WORK_DIR}" --strip-components=1 ||
    die "Could not download OpenCuria ${ref} from ${url}."
  source_tree "${WORK_DIR}" || die "The download from ${url} is not an OpenCuria source archive."
  SRC_DIR="${WORK_DIR}"
}

# The installer of the version being installed does the work, so installer,
# compose.yml and runner always come from one commit. It reuses this download
# (OPENCURIA_INSTALLER_SOURCE) and replaces this shell: when reading the terminal
# stops a process, sudo-rs (Ubuntu 26.04) resumes only the one it started, so a
# child's prompts would hang. It then removes the download itself
# (OPENCURIA_INSTALLER_REMOVE_SOURCE). Older installers cannot: without a terminal
# they run as a child and this shell removes the download; with one they replace
# this shell too and leave their download behind.
run_versioned_installer() {
  local args=() status=0
  step "Fetching OpenCuria ${VERSION}"
  fetch_source
  args=("${ACTION}" --dir "${INSTALL_DIR}" --version "${VERSION}")
  if [[ "${DOMAIN_SET}" -eq 1 ]]; then args+=(--domain "${DOMAIN}"); fi
  if [[ -n "${ADMIN_EMAIL}" ]]; then args+=(--admin-email "${ADMIN_EMAIL}"); fi
  if [[ -n "${ADMIN_PASSWORD}" ]]; then args+=(--admin-password "${ADMIN_PASSWORD}"); fi
  if [[ -n "${BACKEND_URL}" ]]; then args+=(--url "${BACKEND_URL}"); fi
  if [[ -n "${RUNNER_TOKEN}" ]]; then args+=(--token "${RUNNER_TOKEN}"); fi
  if [[ "${INSECURE_HTTP}" -eq 1 ]]; then args+=(--insecure-http); fi
  if [[ -n "${PREVIEW_DOMAIN}" ]]; then args+=(--preview-domain "${PREVIEW_DOMAIN}"); fi
  if [[ -n "${PREVIEW_PORTS}" ]]; then args+=(--preview-ports "${PREVIEW_PORTS}"); fi
  if [[ "${PREVIEW_SET}" -eq 1 && -z "${PREVIEW_DOMAIN}${PREVIEW_PORTS}" ]]; then
    args+=(--no-previews)
  fi
  if [[ "${PROXY}" -eq 1 ]]; then
    args+=(--proxy)
    if [[ -n "${PROXY_DOMAIN}" ]]; then args+=(--proxy-domain "${PROXY_DOMAIN}"); fi
    if [[ -n "${APNS_KEY_FILE}" ]]; then args+=(--apns-key "${APNS_KEY_FILE}"); fi
    if [[ -n "${APNS_KEY_ID}" ]]; then args+=(--apns-key-id "${APNS_KEY_ID}"); fi
    if [[ -n "${APNS_TEAM_ID}" ]]; then args+=(--apns-team-id "${APNS_TEAM_ID}"); fi
    if [[ -n "${FCM_KEY_FILE}" ]]; then args+=(--fcm-key "${FCM_KEY_FILE}"); fi
    if [[ -n "${PUSH_APP_IDS}" ]]; then args+=(--push-app-ids "${PUSH_APP_IDS}"); fi
  fi
  if [[ "${ASSUME_YES}" -eq 1 ]]; then args+=(--yes); fi
  export OPENCURIA_INSTALLER_SOURCE="${SRC_DIR}"
  if grep -q OPENCURIA_INSTALLER_REMOVE_SOURCE "${SRC_DIR}/install.sh"; then
    OPENCURIA_INSTALLER_REMOVE_SOURCE=1 exec bash "${SRC_DIR}/install.sh" "${args[@]}"
  fi
  if [[ "${TTY}" -eq 1 ]]; then
    warn "The installer of ${VERSION} cannot remove its download; delete ${SRC_DIR} when it is done."
    exec bash "${SRC_DIR}/install.sh" "${args[@]}"
  fi
  # Ctrl-C reaches both shells; the versioned installer reports it.
  trap : INT TERM
  bash "${SRC_DIR}/install.sh" "${args[@]}" || status=$?
  exit "${status}"
}

# Run on the bootstrap's download; with OPENCURIA_INSTALLER_REMOVE_SOURCE=1 it is
# this run's to remove (cleanup), after success, failure and Ctrl-C alike.
use_installer_source() {
  local dir="${OPENCURIA_INSTALLER_SOURCE:-}"
  [[ -n "${dir}" ]] || return 0
  source_tree "${dir}" || die "OPENCURIA_INSTALLER_SOURCE=${dir} is not an OpenCuria source tree."
  SRC_DIR="${dir}"
  if [[ "${OPENCURIA_INSTALLER_REMOVE_SOURCE:-}" == 1 ]]; then WORK_DIR="${dir}"; fi
}

# -- control plane ---------------------------------------------------------------

ensure_docker() {
  if ! command -v docker >/dev/null; then
    confirm "Docker is not installed. Install it with the official script from get.docker.com?" ||
      die "Docker is required for the control plane."
    step "Installing Docker"
    curl -fsSL https://get.docker.com | sh || die "Installing Docker failed (see the output above)."
    command -v docker >/dev/null || die "Docker is still not installed."
  fi
  docker compose version >/dev/null 2>&1 ||
    die "Docker is installed without the Compose plugin. Install docker-compose-plugin and re-run."
  start_docker 1
}

# The end-to-end encrypted push proxy the control plane sends mobile push through:
# the one on this host, else the proxy of the published app. Empty turns push off.
push_proxy_url() {
  if [[ "${WITH_PROXY}" -eq 1 ]]; then
    printf 'https://%s' "${PROXY_DOMAIN}"
  else
    printf 'https://push.opencuria.dev'
  fi
}

write_server_env() {
  local env_file="${INSTALL_DIR}/.env"
  install -m 600 /dev/null "${env_file}"
  cat >"${env_file}" <<EOF
# Written by install.sh; compose.yml shows how each value is used. Keep this file
# secret and backed up: it holds the database password and the encryption key.
OPENCURIA_TAG=${VERSION}
COMPOSE_PROFILES=proxy
PUBLIC_URL=$(public_url_for "${DOMAIN}")
DJANGO_ALLOWED_HOSTS=${DOMAIN},127.0.0.1
DJANGO_SECRET_KEY=$(random_string 64)
DB_PASSWORD=$(random_string 32)
REDIS_PASSWORD=$(random_string 32)
CREDENTIAL_ENCRYPTION_KEY=$(fernet_key)
PUSH_PROXY_URL=$(push_proxy_url)
EOF
}

# The bundled Caddy's configuration. With a push proxy on this host it also serves
# the proxy's domain (site from push-proxy/Caddyfile). The file is rewritten in
# place: the running container bind-mounts this inode and reloads its content.
write_caddyfile() {
  local caddyfile="${INSTALL_DIR}/Caddyfile" tmp
  tmp="$(mktemp)"
  cat "${SRC_DIR}/Caddyfile" >"${tmp}"
  preview_site >>"${tmp}"
  if [[ "${WITH_PROXY}" -eq 1 ]]; then
    {
      printf '\n# Push proxy on this host (%s), added by install.sh.\n' "$(push_dir)"
      sed -e '/^#/d' -e "s/{\\\$PUSH_PROXY_DOMAIN}/${PROXY_DOMAIN}/" "${SRC_DIR}/push-proxy/Caddyfile"
    } >>"${tmp}"
    grep -qxF "${PROXY_DOMAIN} {" "${tmp}" ||
      die "Could not add the push proxy's site to ${caddyfile}."
  fi
  if [[ -f "${caddyfile}" && ! -L "${caddyfile}" ]]; then
    cat "${tmp}" >"${caddyfile}"
    chmod 644 "${caddyfile}"
  else
    rm -rf "${caddyfile}"
    install -m 644 "${tmp}" "${caddyfile}"
  fi
  rm -f "${tmp}"
}

# Caddy reads its configuration at start; apply a changed Caddyfile without a restart.
reload_caddy() {
  server_caddy || return 0
  local out
  if ! out="$(compose exec -T proxy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile 2>&1)"; then
    printf '%s\n' "${out}" | tail -n 5 >&2
    die "The HTTPS proxy rejected ${INSTALL_DIR}/Caddyfile (see above). Inspect: cd ${INSTALL_DIR} && docker compose logs proxy"
  fi
}

install_control_plane() {
  step "Setting up the control plane in ${INSTALL_DIR}"
  install -d -m 755 "${INSTALL_DIR}"
  install -m 644 "${SRC_DIR}/compose.yml" "${INSTALL_DIR}/compose.yml"
  local caddyfile_before=""
  caddyfile_before="$(cat "${INSTALL_DIR}/Caddyfile" 2>/dev/null)" || true
  if [[ "${SERVER_ENV}" -eq 0 ]]; then
    write_server_env
  else
    set_env_value "${INSTALL_DIR}/.env" OPENCURIA_TAG "${VERSION}"
    if [[ "${PROXY_NEW}" -eq 1 ]]; then
      set_env_value "${INSTALL_DIR}/.env" PUSH_PROXY_URL "$(push_proxy_url)"
    fi
  fi
  apply_preview_settings
  write_caddyfile
  # Only a finished bootstrap marks the control plane as ready.
  [[ "${SERVER_READY}" -eq 1 ]] || rm -f "${INSTALL_DIR}/.bootstrapped"

  step "Pulling images"
  compose pull ||
    die "Could not pull the OpenCuria images (${VERSION}). Check access to ghcr.io and the version."
  step "Starting services"
  compose up -d --remove-orphans --wait --wait-timeout 600 ||
    die "Services did not become healthy. Inspect: cd ${INSTALL_DIR} && docker compose ps && docker compose logs"
  if [[ -n "${caddyfile_before}" && "${caddyfile_before}" != "$(cat "${INSTALL_DIR}/Caddyfile")" ]]; then
    reload_caddy
  fi

  if [[ "${SERVER_READY}" -eq 0 ]]; then
    bootstrap_control_plane
  fi
  PUBLIC_URL="$(env_value "${INSTALL_DIR}/.env" PUBLIC_URL)"
}

bootstrap_control_plane() {
  step "Creating the admin account"
  local args=(--admin-email "${ADMIN_EMAIL}")
  if with_runner && [[ "${BACKEND_URL}" == "${LOCAL_BACKEND_URL}" ]]; then
    args+=(--runner-name "$(hostname -s)")
  else
    args+=(--no-runner)
  fi
  # Secrets travel as environment variables, never as visible arguments.
  OPENCURIA_ADMIN_PASSWORD="${ADMIN_PASSWORD}" OPENCURIA_RUNNER_TOKEN="${RUNNER_TOKEN}" \
    compose exec -T -e OPENCURIA_ADMIN_PASSWORD -e OPENCURIA_RUNNER_TOKEN backend \
    python manage.py bootstrap_deployment "${args[@]}" ||
    die "Creating the admin account failed; re-run the installer to retry."

  printf '{"email":"%s","password":"%s"}' "$(json_escape "${ADMIN_EMAIL}")" \
    "$(json_escape "${ADMIN_PASSWORD}")" |
    curl -fsS -o /dev/null -H 'Content-Type: application/json' --data @- \
      "${LOCAL_BACKEND_URL}/api/v1/auth/login/" ||
    die "The admin account was created but logging in with it failed."
  printf '%s\n' "${ADMIN_EMAIL}" >"${INSTALL_DIR}/.bootstrapped"
}

# -- push proxy ------------------------------------------------------------------

handle_key() { head -c 64 /dev/urandom | base64 | tr -d '\n'; } # AES-256-SIV

# The handle key and the provider keys go to secrets/ (secure_proxy_secrets);
# .env holds no secret.
write_proxy_env() {
  local dir env_file secrets
  dir="$(push_dir)"
  env_file="${dir}/.env"
  secrets="${dir}/secrets"
  install -m 600 /dev/null "${secrets}/handle_keys"
  handle_key >"${secrets}/handle_keys"
  if [[ -n "${APNS_KEY_FILE}" ]]; then install -m 600 "${APNS_KEY_FILE}" "${secrets}/apns.p8"; fi
  if [[ -n "${FCM_KEY_FILE}" ]]; then install -m 600 "${FCM_KEY_FILE}" "${secrets}/firebase.json"; fi
  install -m 600 /dev/null "${env_file}"
  {
    cat <<EOF
# Written by install.sh; compose.yml shows how each value is used. Back up this
# file and secrets/: without secrets/handle_keys every device has to register again.
PUSH_PROXY_TAG=${VERSION}
PUSH_PROXY_DOMAIN=${PROXY_DOMAIN}
EOF
    if [[ -n "${APNS_KEY_FILE}" ]]; then
      printf 'APNS_TEAM_ID=%s\nAPNS_KEY_ID=%s\nAPNS_PRIVATE_KEY_FILE=/run/secrets/apns.p8\nAPNS_APP_IDS=%s\n' \
        "${APNS_TEAM_ID}" "${APNS_KEY_ID}" "${PUSH_APP_IDS}"
    fi
    if [[ -n "${FCM_KEY_FILE}" ]]; then
      printf 'FCM_SERVICE_ACCOUNT_FILE=/run/secrets/firebase.json\nFCM_APP_IDS=%s\n' "${PUSH_APP_IDS}"
    fi
  } >"${env_file}"
}

# Only the container's user reads the keys; also repairs keys copied in by hand.
secure_proxy_secrets() {
  local secrets
  secrets="$(push_dir)/secrets"
  chown -hR "${PUSH_UID}:${PUSH_UID}" "${secrets}"
  chmod 700 "${secrets}"
  find "${secrets}" -type f -exec chmod 600 {} +
}

# apply_proxy_layout: which Compose files and profiles the push proxy runs with.
apply_proxy_layout() {
  local env_file
  env_file="$(push_dir)/.env"
  if proxy_behind_server_caddy; then
    set_env_value "${env_file}" COMPOSE_FILE compose.yml:compose.colocated.yml
    set_env_value "${env_file}" COMPOSE_PROFILES ""
    set_env_value "${env_file}" CONTROL_PLANE_NETWORK "${COMPOSE_PROJECT}_edge"
    return 0
  fi
  set_env_value "${env_file}" COMPOSE_FILE compose.yml
  if proxy_colocated; then
    # The admin's reverse proxy holds ports 80/443 and forwards to 127.0.0.1:8090.
    set_env_value "${env_file}" COMPOSE_PROFILES ""
  else
    set_env_value "${env_file}" COMPOSE_PROFILES tls
  fi
}

# A control plane's Caddy takes over ports 80/443 from a push proxy installed on
# its own before.
release_proxy_ports() {
  [[ "${WITH_PROXY}" -eq 1 && "${PROXY_ENV}" -eq 1 ]] && proxy_behind_server_caddy || return 0
  [[ ",$(env_value "$(push_dir)/.env" COMPOSE_PROFILES)," == *,tls,* ]] || return 0
  step "Handing ports 80/443 of the push proxy to the control plane"
  push_compose --profile tls rm -fs caddy ||
    die "Could not stop the push proxy's HTTPS proxy. Inspect: cd $(push_dir) && docker compose ps"
}

install_push_proxy() {
  local dir env_file behind=0 wanted=0
  dir="$(push_dir)"
  env_file="${dir}/.env"
  step "Setting up the push proxy in ${dir}"
  install -d -m 755 "${dir}"
  install -m 644 "${SRC_DIR}/push-proxy/compose.yml" "${SRC_DIR}/push-proxy/compose.colocated.yml" \
    "${SRC_DIR}/push-proxy/Caddyfile" "${dir}/"
  install -d -m 700 "${dir}/secrets"
  if [[ "${PROXY_NEW}" -eq 1 ]]; then write_proxy_env; fi
  secure_proxy_secrets
  set_env_value "${env_file}" PUSH_PROXY_TAG "${VERSION}"
  # An installed proxy keeps its layout, including changes made to it, until it
  # moves behind or away from a control plane's Caddy.
  if [[ "$(env_value "${env_file}" COMPOSE_FILE)" == *compose.colocated.yml* ]]; then behind=1; fi
  if proxy_behind_server_caddy; then wanted=1; fi
  if [[ "${PROXY_NEW}" -eq 1 || "${behind}" -ne "${wanted}" ]]; then apply_proxy_layout; fi

  step "Pulling the push proxy image"
  push_compose pull ||
    die "Could not pull the push proxy image (${VERSION}). Check access to ghcr.io and the version."
  step "Starting the push proxy"
  if ! push_compose up -d --remove-orphans --wait --wait-timeout 300; then
    push_compose logs --no-color --tail 20 push-proxy >&2 || true
    die "The push proxy did not become healthy (log above). Check ${env_file} and the keys in ${dir}/secrets, then run the installer again."
  fi
}

# -- runner ----------------------------------------------------------------------

# Docker sets the iptables FORWARD policy to DROP. libvirt's nftables backend
# cannot override that verdict, which cuts workspace VMs off the network.
pin_libvirt_firewall_backend() {
  local conf="${LIBVIRT_NETWORK_CONF}"
  [[ -f "${conf}" ]] && grep -q firewall_backend "${conf}" || return 1
  grep -Eq '^[[:space:]]*firewall_backend[[:space:]]*=' "${conf}" && return 1
  printf '\n%s\nfirewall_backend = "iptables"\n' "${LIBVIRT_PIN_COMMENT}" >>"${conf}"
}

# Remove the pin (and the blank line before it) that pin_libvirt_firewall_backend added.
unpin_libvirt_firewall_backend() {
  local conf="${LIBVIRT_NETWORK_CONF}" tmp
  [[ -f "${conf}" ]] && grep -qxF "${LIBVIRT_PIN_COMMENT}" "${conf}" || return 0
  tmp="$(mktemp)"
  awk -v mark="${LIBVIRT_PIN_COMMENT}" '
    skip && /^firewall_backend = "iptables"$/ { skip = 0; next }
    { skip = 0 }
    $0 == mark { held = ""; skip = 1; next }
    /^$/ { held = held $0 "\n"; next }
    { printf "%s", held; held = ""; print }
    END { printf "%s", held }
  ' "${conf}" >"${tmp}"
  cat "${tmp}" >"${conf}"
  rm -f "${tmp}"
}

apt_get() {
  # needrestart would otherwise restart services such as Docker mid-install.
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1 \
    apt-get -o DPkg::Lock::Timeout=300 "$@"
}

install_runner() {
  local dir="${INSTALL_DIR}/runner" new="${INSTALL_DIR}/runner.new"
  local old="${INSTALL_DIR}/runner.old" python_ok

  step "Installing QEMU/KVM and build dependencies"
  apt_get update -qq || die "apt-get update failed (see the output above)."
  apt_get install -y -qq \
    qemu-system-x86 qemu-utils libvirt-daemon-system libvirt-clients genisoimage \
    ovmf swtpm-tools iptables nftables openssh-client build-essential pkg-config \
    libvirt-dev python3-dev python3-venv >/dev/null ||
    die "Installing the QEMU/KVM packages failed (see the output above)."
  python_ok="$(python3 -c 'import sys; print(int(sys.version_info >= (3, 10)))')"
  [[ "${python_ok}" == "1" ]] || die "The runner needs Python 3.10 or newer."

  if pin_libvirt_firewall_backend; then
    systemctl restart libvirtd || die "Restarting libvirtd failed. Check: systemctl status libvirtd"
  fi
  systemctl enable --now libvirtd >/dev/null 2>&1 ||
    die "Could not start libvirtd. Check: systemctl status libvirtd"
  # Workspace storage holds tenant data. QEMU only needs to traverse it; the
  # runner keeps the files in it owner-only.
  install -d -m 711 "${DATA_DIR}" "${DATA_DIR}"/{images,base-images,disks,snapshots}

  step "Installing the runner in ${dir}"
  rm -rf "${new}" "${old}"
  install -d -m 755 "${INSTALL_DIR}"
  cp -a "${SRC_DIR}/runner" "${new}"
  rm -rf "${new}/.venv" "${new}/.env"
  if [[ -d "${dir}/.venv" ]]; then mv "${dir}/.venv" "${new}/.venv"; fi
  if [[ -f "${dir}/.env" ]]; then
    cp -p "${dir}/.env" "${new}/.env"
  else
    install -m 600 "${new}/.env.example" "${new}/.env"
  fi
  # .env in runner.new marks it complete for recover_runner_swap.
  if [[ -d "${dir}" ]]; then mv "${dir}" "${old}"; fi
  mv "${new}" "${dir}"
  rm -rf "${old}"

  if [[ ! -x "${dir}/.venv/bin/python" ]] || ! "${dir}/.venv/bin/python" -c '' 2>/dev/null; then
    rm -rf "${dir}/.venv"
    python3 -m venv "${dir}/.venv" || die "Creating the runner's Python environment failed."
  fi
  if ! "${dir}/.venv/bin/python" -m pip install --quiet --upgrade pip ||
    ! "${dir}/.venv/bin/python" -m pip install --quiet -r "${dir}/requirements.txt"; then
    die "Installing the runner's Python packages failed (see the output above)."
  fi

  chmod 600 "${dir}/.env"
  set_env_value "${dir}/.env" RUNNER_BACKEND_URL "${BACKEND_URL}"
  set_env_value "${dir}/.env" RUNNER_ALLOW_INSECURE_BACKEND "${RUNNER_INSECURE}"
  set_env_value "${dir}/.env" RUNNER_API_TOKEN "${RUNNER_TOKEN}"
  set_env_value "${dir}/.env" OPENCURIA_TAG "${VERSION}" # the installer's, not the runner's

  # Replacing the file also clears a mask (a symlink to /dev/null).
  rm -f "${RUNNER_UNIT}"
  sed "s|__RUNNER_DIR__|${dir}|g" "${dir}/systemd/${RUNNER_SERVICE}.service" >"${RUNNER_UNIT}"
  systemctl daemon-reload
  systemctl enable --quiet "${RUNNER_SERVICE}" ||
    die "Could not enable ${RUNNER_SERVICE}. Check: systemctl status ${RUNNER_SERVICE}"

  step "Starting the runner"
  local since
  since="$(date +%s)"
  systemctl reset-failed "${RUNNER_SERVICE}" >/dev/null 2>&1 || true
  systemctl restart "${RUNNER_SERVICE}" ||
    die "Could not start ${RUNNER_SERVICE}. Check: journalctl -u ${RUNNER_SERVICE} -n 50"
  wait_for_runner "${since}"
}

wait_for_runner() {
  local deadline=$((SECONDS + 120)) logs
  while ((SECONDS < deadline)); do
    logs="$(journalctl -u "${RUNNER_SERVICE}" --since "@$1" -o cat --no-pager 2>/dev/null)" ||
      logs=""
    if grep -q websocket_connected <<<"${logs}"; then
      info "Runner connected to ${BACKEND_URL}"
      return 0
    fi
    if grep -q websocket_connect_error <<<"${logs}"; then
      grep websocket_connect_error <<<"${logs}" | tail -n 1 >&2
      die "The control plane rejected the runner token. Create a new one under Settings > Runners > Register Runner and re-run with --token TOKEN."
    fi
    sleep 3
  done
  journalctl -u "${RUNNER_SERVICE}" --since "@$1" -n 20 --no-pager >&2 || true
  die "The runner did not connect within 2 minutes. Logs: journalctl -u ${RUNNER_SERVICE} -f"
}

# -- uninstall -------------------------------------------------------------------

# Storage that runner/.env moved out of the default directories.
custom_runner_paths() {
  local env_file="${INSTALL_DIR}/runner/.env" key path
  for key in "${RUNNER_PATH_KEYS[@]}"; do
    path="$(env_value "${env_file}" "${key}")"
    [[ -n "${path}" && "${path}" != "${DATA_DIR}" && "${path}" != "${DATA_DIR}"/* &&
      "${path}" != "${STATE_DIR}" && "${path}" != "${ROOT_SHARE_DIR}"/* ]] || continue
    printf '%s\n' "${path}"
  done
}

# Only paths that clearly belong to OpenCuria are deleted.
removable_path() {
  [[ "$1" =~ ^/[A-Za-z0-9._-]+/[A-Za-z0-9._/-]+$ && "$1" != *..* && "${1,,}" == *opencuria* ]]
}

uninstall_plan() {
  local paths=() path entry
  step "Plan: uninstall OpenCuria"
  if runner_installed; then info "Runner service ${RUNNER_SERVICE}"; fi
  if [[ "${#VM_DOMAINS[@]}" -gt 0 || "${#VM_NETWORKS[@]}" -gt 0 ]]; then
    info "Workspaces: $(plural "${#VM_DOMAINS[@]}" VM) (${VM_RUNNING} running) and $(plural "${#VM_NETWORKS[@]}" network)"
  fi
  if [[ "${#CP_CONTAINERS[@]}" -gt 0 || "${#CP_VOLUMES[@]}" -gt 0 ]]; then
    info "Control plane: $(plural "${#CP_CONTAINERS[@]}" container), $(plural "${#CP_VOLUMES[@]}" volume) (database, files, certificates)"
  fi
  if [[ "${#PUSH_CONTAINERS[@]}" -gt 0 || "${#PUSH_VOLUMES[@]}" -gt 0 ]]; then
    info "Push proxy: $(plural "${#PUSH_CONTAINERS[@]}" container), $(plural "${#PUSH_VOLUMES[@]}" volume)"
  fi
  if [[ "${#CP_IMAGES[@]}" -gt 0 ]]; then
    info "Docker images: $(plural "${#CP_IMAGES[@]}" image) of ghcr.io/opencuria"
  fi
  for entry in "${INSTALL_ENTRIES[@]}"; do
    if [[ -e "${INSTALL_DIR}/${entry}" ]]; then
      paths+=("${INSTALL_DIR}")
      break
    fi
  done
  paths+=("${LEFTOVER_PATHS[@]}")
  while IFS= read -r path; do
    [[ -n "${path}" && -e "${path}" ]] || continue
    if removable_path "${path}"; then paths+=("${path}"); fi
  done < <(custom_runner_paths)
  if [[ -e "${RUNNER_UNIT}" || -L "${RUNNER_UNIT}" ]]; then paths+=("${RUNNER_UNIT}"); fi
  [[ "${#paths[@]}" -eq 0 ]] || info "Files: ${paths[*]}"
  if [[ "${DOCKER_STATE}" == down ]]; then
    info "Not checked: Docker containers (Docker is not running)"
  fi
  if [[ "${LIBVIRT_STATE}" == down ]]; then
    info "Not checked: workspace VMs (libvirt is not running)"
  fi
  info "Kept: system packages such as Docker, QEMU and libvirt"
  warn "This permanently deletes all workspaces, chats, users and settings on this host."
}

confirm_uninstall() {
  local answer=""
  [[ "${ASSUME_YES}" -eq 0 ]] || return 0
  [[ "${TTY}" -eq 1 ]] ||
    die "Uninstalling deletes all data; without a terminal, confirm with --yes."
  ask answer 'Type "uninstall" to delete everything'
  [[ "${answer}" == uninstall ]] || die "Aborted; nothing was changed."
}

stop_runner() {
  step "Stopping the runner"
  if has_systemd; then
    systemctl stop "${RUNNER_SERVICE}.service" >/dev/null 2>&1 || true
    systemctl disable "${RUNNER_SERVICE}.service" >/dev/null 2>&1 || true
    if systemctl is-active --quiet "${RUNNER_SERVICE}.service"; then
      die "Could not stop ${RUNNER_SERVICE}. Check: systemctl status ${RUNNER_SERVICE}"
    fi
  fi
  # Runners started by hand from the installation directory.
  local pattern="${INSTALL_DIR}/runner/\\.venv/bin/python" deadline=$((SECONDS + 20))
  pgrep -f "${pattern}" >/dev/null || return 0
  pkill -TERM -f "${pattern}" || true
  while pgrep -f "${pattern}" >/dev/null; do
    if ((SECONDS >= deadline)); then
      pkill -KILL -f "${pattern}" || true
      sleep 1
      if pgrep -f "${pattern}" >/dev/null; then
        die "Could not stop the runner processes: $(pgrep -af "${pattern}" | head -n 3)"
      fi
      break
    fi
    sleep 1
  done
}

# The control plane and the push proxy: containers first, they use the networks.
remove_control_plane() {
  [[ "${DOCKER_STATE}" == up ]] || return 0
  local containers=("${CP_CONTAINERS[@]}" "${PUSH_CONTAINERS[@]}")
  local volumes=("${CP_VOLUMES[@]}" "${PUSH_VOLUMES[@]}")
  local networks=("${PUSH_NETWORKS[@]}" "${CP_NETWORKS[@]}")
  [[ "${#containers[@]}" -gt 0 || "${#volumes[@]}" -gt 0 ||
    "${#networks[@]}" -gt 0 || "${#CP_IMAGES[@]}" -gt 0 ]] || return 0
  if [[ "${#PUSH_CONTAINERS[@]}" -eq 0 && "${#PUSH_VOLUMES[@]}" -eq 0 ]]; then
    step "Removing the control plane"
  elif [[ "${#CP_CONTAINERS[@]}" -eq 0 && "${#CP_VOLUMES[@]}" -eq 0 ]]; then
    step "Removing the push proxy"
  else
    step "Removing the control plane and the push proxy"
  fi
  local out images=() image
  if [[ "${#containers[@]}" -gt 0 ]]; then
    out="$(docker container inspect --format '{{.Config.Image}}' "${containers[@]}" 2>/dev/null)" ||
      out=""
    lines_to images "${out}"
    out="$(docker container rm -f "${containers[@]}" 2>&1)" ||
      die "Could not remove the containers: ${out}"
  fi
  if [[ "${#volumes[@]}" -gt 0 ]]; then
    out="$(docker volume rm -f "${volumes[@]}" 2>&1)" ||
      die "Could not remove the volumes: ${out}"
  fi
  if [[ "${#networks[@]}" -gt 0 ]]; then
    out="$(docker network rm "${networks[@]}" 2>&1)" ||
      die "Could not remove the networks: ${out}"
  fi
  # OpenCuria images in every tag; third-party images unless something else uses them.
  if [[ "${#CP_IMAGES[@]}" -gt 0 ]]; then
    out="$(docker image rm -f "${CP_IMAGES[@]}" 2>&1)" ||
      warn "Kept OpenCuria images that other containers use: ${out}"
  fi
  for image in "${images[@]}"; do
    [[ "${image}" != ghcr.io/opencuria/* ]] || continue
    docker image rm "${image}" >/dev/null 2>&1 || info "Kept image ${image} (in use)"
  done

  detect_docker
  [[ "${DOCKER_STATE}" == up ]] || die "Docker stopped responding while removing the control plane."
  [[ "${#CP_CONTAINERS[@]}" -eq 0 && "${#CP_VOLUMES[@]}" -eq 0 &&
    "${#PUSH_CONTAINERS[@]}" -eq 0 && "${#PUSH_VOLUMES[@]}" -eq 0 ]] ||
    die "Still present after removal: ${CP_CONTAINERS[*]-} ${CP_VOLUMES[*]-} ${PUSH_CONTAINERS[*]-} ${PUSH_VOLUMES[*]-}"
  info "Removed"
}

remove_domain() {
  local name="$1" state out
  state="$(virsh_ domstate "${name}" 2>/dev/null)" || return 0 # already gone
  state="${state%%$'\n'*}"
  if [[ "${state}" != "shut off" ]]; then
    out="$(virsh_ destroy "${name}" 2>&1)" || {
      state="$(virsh_ domstate "${name}" 2>/dev/null)" || return 0
      [[ "${state%%$'\n'*}" == "shut off" ]] ||
        die "Could not stop the workspace VM ${name}: ${out}"
    }
  fi
  # A transient domain is gone once it is stopped.
  virsh_ dominfo "${name}" >/dev/null 2>&1 || return 0
  out="$(virsh_ undefine "${name}" --managed-save --snapshots-metadata \
    --checkpoints-metadata --nvram 2>&1)" ||
    out="$(virsh_ undefine "${name}" --nvram 2>&1)" ||
    out="$(virsh_ undefine "${name}" 2>&1)" ||
    die "Could not remove the workspace VM ${name}: ${out}"
}

remove_network() {
  local name="$1" out
  virsh_ net-info "${name}" >/dev/null 2>&1 || return 0
  virsh_ net-destroy "${name}" >/dev/null 2>&1 || true # fails when already inactive
  virsh_ net-info "${name}" >/dev/null 2>&1 || return 0 # transient: gone
  out="$(virsh_ net-undefine "${name}" 2>&1)" ||
    die "Could not remove the workspace network ${name}: ${out}"
}

remove_workspaces() {
  [[ "${LIBVIRT_STATE}" == up ]] || return 0
  [[ "${#VM_DOMAINS[@]}" -gt 0 || "${#VM_NETWORKS[@]}" -gt 0 ]] || return 0
  step "Removing workspace VMs"
  local name
  for name in "${VM_DOMAINS[@]}"; do remove_domain "${name}"; done
  for name in "${VM_NETWORKS[@]}"; do remove_network "${name}"; done
  detect_libvirt
  [[ "${LIBVIRT_STATE}" == up ]] || die "libvirt stopped responding while removing workspace VMs."
  [[ "${#VM_DOMAINS[@]}" -eq 0 && "${#VM_NETWORKS[@]}" -eq 0 ]] ||
    die "Still present after removal: ${VM_DOMAINS[*]-} ${VM_NETWORKS[*]-}"
  info "Removed"
}

remove_files() {
  step "Removing files"
  local path entry kept
  # Custom storage first: the paths come from runner/.env.
  while IFS= read -r path; do
    [[ -n "${path}" && ( -e "${path}" || -L "${path}" ) ]] || continue
    if removable_path "${path}"; then
      rm -rf -- "${path}"
      [[ ! -f "${path}.pub" ]] || rm -f -- "${path}.pub"
    else
      warn "Kept ${path} (set in runner/.env); delete it yourself if it only holds OpenCuria data."
    fi
  done < <(custom_runner_paths)
  for path in "${LEFTOVER_PATHS[@]}"; do rm -rf -- "${path}"; done

  if [[ -e "${RUNNER_UNIT}" || -L "${RUNNER_UNIT}" || -d "${RUNNER_UNIT}.d" ]]; then
    rm -rf -- "${RUNNER_UNIT}" "${RUNNER_UNIT}.d"
    if has_systemd; then
      systemctl daemon-reload || warn "systemctl daemon-reload failed."
      systemctl reset-failed "${RUNNER_SERVICE}.service" >/dev/null 2>&1 || true
    fi
  fi

  for entry in "${INSTALL_ENTRIES[@]}"; do rm -rf -- "${INSTALL_DIR:?}/${entry}"; done
  if [[ -d "${INSTALL_DIR}" ]] && ! rmdir "${INSTALL_DIR}" 2>/dev/null; then
    kept="$(find "${INSTALL_DIR}" -mindepth 1 -maxdepth 1 -printf '%f ' | head -c 200)"
    info "Kept ${INSTALL_DIR}: it holds other files (${kept% })"
  fi

  # The pin only keeps libvirt working next to Docker.
  if ! command -v docker >/dev/null; then unpin_libvirt_firewall_backend; fi
  info "Removed"
}

verify_uninstalled() {
  local left=()
  detect_files
  [[ "${DOCKER_STATE}" != up ]] || detect_docker
  [[ "${LIBVIRT_STATE}" != up ]] || detect_libvirt
  if server_installed; then left+=("control plane"); fi
  if proxy_installed; then left+=("push proxy"); fi
  if runner_installed; then left+=("runner"); fi
  if has_leftovers; then left+=("workspace VMs or runner data"); fi
  [[ "${#left[@]}" -eq 0 ]] ||
    die "Uninstall incomplete; still present: ${left[*]}. Run the uninstaller again."
}

uninstall() {
  # Docker and libvirt must run to see and remove containers and VMs. Start
  # them only where traces of OpenCuria point to something to remove.
  if [[ "${DOCKER_STATE}" == down ]] && { server_installed || proxy_installed; }; then
    start_docker 0
    detect_docker
  fi
  if [[ "${LIBVIRT_STATE}" == down ]] && { runner_installed || has_leftovers; }; then
    start_libvirt
    detect_libvirt
  fi
  if ! server_installed && ! runner_installed && ! proxy_installed && ! has_leftovers &&
    [[ "${#CP_IMAGES[@]}" -eq 0 ]]; then
    info "OpenCuria is not installed on this host (${INSTALL_DIR}); nothing to remove."
    return 0
  fi

  uninstall_plan
  confirm_uninstall
  local runner_only=0
  if runner_installed && ! server_installed; then runner_only=1; fi
  stop_runner
  remove_control_plane
  remove_workspaces
  remove_files
  verify_uninstalled

  printf '\n%sOpenCuria has been removed from this host.%s\n' "${C_GREEN}${C_BOLD}" "${C_RESET}"
  if [[ "${runner_only}" -eq 1 ]]; then
    printf '  - The control plane still lists this runner: delete it under Settings > Runners.\n'
  fi
  printf '  - Docker, QEMU and libvirt stay installed; remove them with apt if unused.\n'
}

# -- install and update ----------------------------------------------------------

install_or_update() {
  case "${ACTION}" in
    full | server | runner | proxy) MODE="${ACTION}" ;;
    update)
      if server_installed && runner_installed; then
        MODE=full
      elif server_installed; then
        MODE=server
      elif runner_installed; then
        MODE=runner
      elif proxy_installed; then
        MODE=proxy
      else
        die "OpenCuria is not installed on this host (${INSTALL_DIR}); nothing to update. Install it with: curl -fsSL ${INSTALL_URL} | sudo bash"
      fi
      ;;
  esac
  # The control plane's Caddy serves a push proxy next to it: both change together.
  if [[ "${MODE}" == proxy ]] && server_installed; then
    if runner_installed; then MODE=full; else MODE=server; fi
    info "The control plane on this host serves the push proxy; updating it as well."
  fi
  # An installed push proxy is always updated along.
  if [[ "${PROXY}" -eq 1 || "${MODE}" == proxy ]] || proxy_installed; then WITH_PROXY=1; fi
  if [[ "${WITH_PROXY}" -eq 1 && "${MODE}" == runner ]] && ! proxy_installed; then
    die "This host runs a runner only; --proxy adds the push proxy to a control plane. Install it on its own with the proxy action."
  fi

  if with_runner; then check_runner_host; fi
  # Volumes and containers are only visible while Docker runs.
  if [[ "${DOCKER_STATE}" == down ]] && { with_server || [[ "${WITH_PROXY}" -eq 1 ]]; }; then
    start_docker 1
    detect_docker
  fi
  if with_server; then
    collect_server_settings
    collect_preview_settings
  elif [[ "${PREVIEW_SET}" -eq 1 ]]; then
    die "Web previews belong to the control plane; this host runs none."
  fi
  if [[ "${WITH_PROXY}" -eq 1 ]]; then collect_proxy_settings; fi
  if with_server || { [[ "${WITH_PROXY}" -eq 1 ]] && ! proxy_colocated; }; then
    check_ports_free
  fi
  if with_runner; then collect_runner_settings; fi
  if [[ "${MODE}" == runner ]]; then check_backend_reachable; fi
  summarize_plan

  if [[ -z "${SRC_DIR}" ]]; then
    step "Fetching OpenCuria ${VERSION}"
    fetch_source
  fi

  if with_server; then
    ensure_docker
    release_proxy_ports
    install_control_plane
  fi
  if [[ "${WITH_PROXY}" -eq 1 ]]; then
    ensure_docker
    install_push_proxy
  fi
  if with_runner; then install_runner; fi
  print_summary
}

print_summary() {
  if [[ "${ACTION}" == update ]]; then
    printf '\n%sOpenCuria is up to date (%s).%s\n\n' "${C_GREEN}${C_BOLD}" "${VERSION}" "${C_RESET}"
  else
    printf '\n%sOpenCuria is ready.%s\n\n' "${C_GREEN}${C_BOLD}" "${C_RESET}"
  fi
  if with_server; then
    printf '  Web app:   %s\n' "${PUBLIC_URL}"
    if [[ -n "${ADMIN_EMAIL}" ]]; then
      printf '  Admin:     %s\n' "${ADMIN_EMAIL}"
    fi
    if [[ "${PASSWORD_GENERATED}" -eq 1 ]]; then
      printf '  Password:  %s  (generated; store it now, it is not saved)\n' "${ADMIN_PASSWORD}"
    fi
    printf '  Files:     %s (docker compose ps|logs there)\n' "${INSTALL_DIR}"
    if [[ -n "${PREVIEW_DOMAIN}" ]]; then
      printf '  Previews:  %s://<key>.%s (owners only)\n' "${PUBLIC_URL%%://*}" "${PREVIEW_DOMAIN}"
    elif [[ -n "${PREVIEW_PORTS}" ]]; then
      printf '  Previews:  ports %s of this host (owners only)\n' "${PREVIEW_PORTS}"
    fi
  fi
  if [[ "${WITH_PROXY}" -eq 1 ]]; then
    printf '  Push proxy: https://%s (docker compose ps|logs in %s)\n' "${PROXY_DOMAIN}" "$(push_dir)"
  fi
  if with_runner; then
    printf '  Runner:    systemctl status %s; journalctl -u %s -f\n' \
      "${RUNNER_SERVICE}" "${RUNNER_SERVICE}"
  fi
  printf '\nNext steps:\n'
  if [[ "${MODE}" == server && "${ACTION}" != update ]]; then
    printf '  - Add a runner: Settings > Runners > Register Runner shows the command\n'
    printf '    to run on a Linux host with KVM.\n'
  fi
  if with_server && [[ "${PUBLIC_URL}" == https://* ]]; then
    printf '  - HTTPS needs DNS for %s pointing here and ports 80/443 reachable.\n' \
      "${PUBLIC_URL#https://}"
  fi
  if with_server && [[ -n "${PREVIEW_DOMAIN}" ]]; then
    printf '  - Previews need the DNS record *.%s pointing here; each preview gets\n' \
      "${PREVIEW_DOMAIN}"
    printf '    a certificate of its own.\n'
  elif with_server && [[ -n "${PREVIEW_PORTS}" ]]; then
    printf '  - Previews need ports %s reachable from your browsers.\n' "${PREVIEW_PORTS}"
  fi
  if [[ "${PROXY_NEW}" -eq 1 ]]; then
    printf '  - The push proxy needs DNS for %s pointing here and ports 80/443 reachable.\n' \
      "${PROXY_DOMAIN}"
    printf '  - Apps use it when built with PUSH_PROXY_URL=https://%s (push-proxy/README.md);\n' \
      "${PROXY_DOMAIN}"
    printf '    other servers send through it with that value in their .env.\n'
    if proxy_colocated && ! server_caddy; then
      printf '  - Your reverse proxy must forward https://%s to 127.0.0.1:8090.\n' "${PROXY_DOMAIN}"
    fi
  fi
  if [[ "${ACTION}" != update && "${MODE}" != proxy ]]; then
    printf '  - Build an image under Settings > Image Definitions and connect a model\n'
    printf '    provider under Settings > Provider & Models; the home screen guides you.\n'
  fi
  printf '  - Update or uninstall: run the install command again.\n'
}

main() {
  parse_args "$@"
  trap 'on_error $? $LINENO "$BASH_COMMAND"' ERR
  trap on_interrupt INT TERM
  trap cleanup EXIT
  [[ "${EUID}" -eq 0 ]] || die "Run as root: curl -fsSL ${INSTALL_URL} | sudo bash"
  if [[ "${ASSUME_YES}" -eq 0 ]] && (exec </dev/tty) 2>/dev/null; then
    TTY=1
  fi
  ROOT_SHARE_DIR="$(getent passwd root | cut -d: -f6)" || true
  ROOT_SHARE_DIR="${ROOT_SHARE_DIR:-/root}/.local/share/opencuria"
  use_installer_source
  if [[ -z "${SRC_DIR}" ]]; then
    printf '%sOpenCuria installer%s\n' "${C_BOLD}" "${C_RESET}" >&2
  fi

  CURRENT_STEP="Detecting the installation"
  resolve_install_dir
  recover_runner_swap
  local project
  project="$(env_value "${INSTALL_DIR}/.env" COMPOSE_PROJECT_NAME)"
  if [[ "${project}" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
    COMPOSE_PROJECT="${project}"
    DB_VOLUME="${COMPOSE_PROJECT}_pgdata"
  fi
  detect_files
  detect_docker
  detect_libvirt
  resolve_version
  choose_action

  if [[ "${ACTION}" == uninstall ]]; then
    uninstall
  else
    [[ -n "${SRC_DIR}" ]] || run_versioned_installer
    install_or_update
  fi
}

main "$@"
