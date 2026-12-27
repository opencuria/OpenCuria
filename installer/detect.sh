# Sourced by install.sh: what is installed on this host (files, Docker, libvirt).
# shellcheck shell=bash

SERVER_ENV=0
SERVER_READY=0
SERVER_FILES=0
RUNNER_ENV=0
RUNNER_FILES=0
PROXY_ENV=0
PROXY_FILES=0
DOCKER_STATE="missing" # missing, down or up
CP_CONTAINERS=()       # infrastructure, every release and the layout before releases
CP_CURRENT=0           # ... without the containers of replaced releases
CP_RUNNING=0           # ... of these, running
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

# -- Docker and libvirt ------------------------------------------------------

docker_ready() { timeout 30 docker info >/dev/null 2>&1; }

# start_daemon NAME READY UNIT ENABLE: start UNIT (with ENABLE=1 also at boot)
# unless READY already succeeds, then wait until it does.
start_daemon() {
  local name="$1" ready="$2" unit="$3" out deadline=$(($(uptime_s) + 90))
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
    (($(uptime_s) < deadline)) ||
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

# -- state -------------------------------------------------------------------

detect_files() {
  SERVER_ENV=0 SERVER_READY=0 SERVER_FILES=0 RUNNER_ENV=0 RUNNER_FILES=0
  PROXY_ENV=0 PROXY_FILES=0 LEFTOVER_PATHS=()
  if [[ -f "${INSTALL_DIR}/.env" ]]; then SERVER_ENV=1; fi
  if [[ -f "${INSTALL_DIR}/.bootstrapped" ]]; then SERVER_READY=1; fi
  if [[ -e "${INSTALL_DIR}/compose.yml" || -e "${INSTALL_DIR}/Caddyfile" ||
    -d "${GATEWAY_DIR}" || -e "${INSTALL_DIR}/.bootstrapped" ||
    -d "${INSTALL_DIR}/secrets" ]]; then
    SERVER_FILES=1
  fi
  if [[ -f "${INSTALL_DIR}/runner/.env" ]]; then RUNNER_ENV=1; fi
  if [[ -d "${INSTALL_DIR}/runner" || -d "${RUNNERS_DIR}" || -d "${INSTALL_DIR}/runner.new" ||
    -d "${INSTALL_DIR}/runner.old" || -e "${RUNNER_UNIT}" || -L "${RUNNER_UNIT}" ]]; then
    RUNNER_FILES=1
  fi
  if [[ -f "${PUSH_DIR}/.env" ]]; then PROXY_ENV=1; fi
  if [[ -d "${PUSH_DIR}" ]]; then PROXY_FILES=1; fi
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
  _dp_out="$(list_containers --filter "${_dp_label}")" ||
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
  DOCKER_STATE=missing CP_CONTAINERS=() CP_CURRENT=0 CP_RUNNING=0 CP_VOLUMES=() CP_NETWORKS=()
  CP_IMAGES=() CP_DATA=0 PUSH_CONTAINERS=() PUSH_RUNNING=0 PUSH_VOLUMES=() PUSH_NETWORKS=()
  command -v docker >/dev/null || return 0
  DOCKER_STATE=down
  docker_ready || return 0
  DOCKER_STATE=up
  local out project active filters=() image count
  detect_project "${COMPOSE_PROJECT}" CP_CONTAINERS CP_RUNNING CP_VOLUMES CP_NETWORKS \
    pgdata redisdata backend-runtime caddy-data caddy-config
  CP_CURRENT="${#CP_CONTAINERS[@]}"
  if [[ " ${CP_VOLUMES[*]-} " == *" ${DB_VOLUME} "* ]]; then CP_DATA=1; fi
  active="$(serving_release)"
  for project in $(release_projects); do
    out="$(list_containers --filter "label=com.docker.compose.project=${project}")" ||
      die "Could not list Docker containers."
    lines_to CP_CONTAINERS "$(printf '%s\n' "${CP_CONTAINERS[@]}" "${out}")"
    [[ "${project}" == "$(release_project "${active:-none}")" ]] || continue
    count="$(grep -c . <<<"${out}" || true)"
    CP_CURRENT=$((CP_CURRENT + count))
    out="$(docker container ls -q --filter "label=com.docker.compose.project=${project}" \
      --filter status=running)" || die "Could not list Docker containers."
    CP_RUNNING=$((CP_RUNNING + $(grep -c . <<<"${out}" || true)))
  done
  detect_project "${PUSH_PROJECT}" PUSH_CONTAINERS PUSH_RUNNING PUSH_VOLUMES PUSH_NETWORKS \
    caddy-data caddy-config
  for image in "${OPENCURIA_IMAGES[@]}"; do
    filters+=(--filter "reference=${SOURCE_IMAGES}/${image}")
    [[ "${SOURCE_IMAGES}" == ghcr.io/opencuria ]] ||
      filters+=(--filter "reference=ghcr.io/opencuria/${image}")
  done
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

# Next to a control plane, its gateway (or the admin's reverse proxy) owns ports
# 80/443 and serves the push proxy's domain; alone, the push proxy runs a Caddy.
proxy_colocated() { with_server || server_installed; }

# Whether the control plane runs the bundled HTTPS proxy (profile proxy); a new one does.
server_caddy() {
  [[ -f "${INSTALL_DIR}/.env" ]] || { with_server; return; }
  [[ ",$(env_value "${INSTALL_DIR}/.env" COMPOSE_PROFILES)," == *,proxy,* ]]
}

proxy_behind_server_caddy() { proxy_colocated && server_caddy; }

# push_proxy_here: a push proxy is installed on this host, or this run adds it.
push_proxy_here() { [[ "${WITH_PROXY}" -eq 1 || -f "${PUSH_DIR}/.env" ]]; }

# server_https: whether the bundled proxy has an HTTPS site, the control plane's own or
# that of the push proxy next to it. Plain HTTP needs no port 443.
server_https() { server_caddy && { [[ "$(server_public_url)" == https://* ]] || push_proxy_here; }; }

# Workspace VMs, networks or storage without an installed runner.
has_leftovers() {
  [[ "${#VM_DOMAINS[@]}" -gt 0 || "${#VM_NETWORKS[@]}" -gt 0 || "${#LEFTOVER_PATHS[@]}" -gt 0 ]]
}
