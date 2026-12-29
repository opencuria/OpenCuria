# Sourced by install.sh: Docker containers of the infrastructure and of a release,
# found by the labels Compose sets.
# shellcheck shell=bash

infra_compose() { (cd "${INSTALL_DIR}" && docker compose "$@"); }

push_compose() { (cd "${PUSH_DIR}" && docker compose "$@"); }

release_project() { printf '%s-%s' "${COMPOSE_PROJECT}" "${1//./-}"; } # release_project ID

# release_value ID PATH: a value of the release's release.json.
release_value() { json_file "${RELEASES_DIR}/$1/release.json" "$2"; }

# release_compose ID ARGS...: Compose on the project of one release.
release_compose() {
  local id="$1" dir="${RELEASES_DIR}/$1" flat
  shift
  flat="$(json_flat <"${dir}/release.json")"
  OPENCURIA_PROJECT="${COMPOSE_PROJECT}" OPENCURIA_RELEASE="${id}" OPENCURIA_SLUG="${id//./-}" \
    OPENCURIA_VERSION="$(json_get "${flat}" version)" \
    OPENCURIA_BACKEND_IMAGE="$(json_get "${flat}" images/backend)" \
    OPENCURIA_WEBAPP_IMAGE="$(json_get "${flat}" images/webapp)" \
    ${LIMIT:+timeout --foreground -k 10 "${LIMIT}"} \
    docker compose --project-name "$(release_project "${id}")" --project-directory "${dir}" \
    --env-file "${SETTINGS:-${INSTALL_DIR}/.env}" --file "${dir}/compose.release.yml" "$@"
}

# start_services ID SERVICE...: create or renew containers of a release and start them.
start_services() {
  local id="$1"
  shift
  release_compose "${id}" up -d --no-deps "$@" ||
    die "Docker could not start $* of $(release_label "${id}"): $(tail -n 1 "${LOG_FILE}")"
}

# When the host dies while Docker removes a container, Docker goes on listing it but
# knows no such container. Compose fails on a project with one, for good.
#
# list_containers FILTER...: the IDs of containers, without such lost ones. Fails when
# Docker does not answer for every one: that must not look like a container that is gone.
list_containers() {
  local ids out
  ids="$(docker container ls -aq "$@")" || return 1
  [[ -n "${ids}" ]] || return 0
  out="$(xargs docker container inspect --format '{{.Id}}' <<<"${ids}" 2>&1)" || true
  (($(grep -ciE '^[^ ]+$|no such container' <<<"${out}") >= $(wc -l <<<"${ids}"))) || return 1
  grep -E '^[^ ]+$' <<<"${out}" || true
}

lost_containers() { # lost_containers PROJECT...
  local project filter listed known
  for project in "$@"; do
    filter="label=com.docker.compose.project=${project}"
    # Without an answer nothing is known to be lost.
    listed="$(docker container ls -aq --no-trunc --filter "${filter}")" &&
      known="$(list_containers --filter "${filter}")" || return 0
    listed="$(grep -vxFf <(printf '%s\n' "${known}") <<<"${listed}")" || continue
    # One that was removed in the meantime is no longer listed.
    docker container ls -aq --no-trunc --filter "${filter}" |
      grep -xFf <(printf '%s\n' "${listed}") || true
  done
}

# When Compose is cut off while it replaces a container, the new one stays beside the old
# one, never started, as "<ID of the old one>_<name>". It would count as the container of
# the service, so it goes; Compose makes another one.
remove_half_replaced() { # remove_half_replaced PROJECT...
  local project id name
  for project in "$@"; do
    while read -r id name; do
      [[ ! "${name}" =~ ^[0-9a-f]{12}_ ]] || docker container rm "${id}" >/dev/null
    done < <(docker container ls -a --filter "label=com.docker.compose.project=${project}" \
      --filter status=created --format '{{.ID}} {{.Names}}')
  done
}

# forget_lost_containers PROJECT...: without their files, Docker's next start forgets
# them. Fails when there were any.
forget_lost_containers() {
  local id lost=() root
  remove_half_replaced "$@"
  lines_to lost "$(lost_containers "$@")"
  [[ "${#lost[@]}" -gt 0 ]] || return 0
  root="$(docker info --format '{{.DockerRootDir}}')"
  for id in "${lost[@]}"; do
    [[ "${id}" == */* ]] || rm -rf "${root:?}/containers/${id}"
  done
  return 1
}

# drop_lost_containers PROJECT...: they go now, which takes a restart of Docker. Only for
# a moment at which OpenCuria does not run anyway.
drop_lost_containers() {
  if forget_lost_containers "$@"; then return 0; fi
  has_systemd || die "Docker lists containers that it lost in a crash. Restart it, then run the installer again."
  info "Restarting Docker, which lost containers in a crash"
  systemctl restart docker && wait_for_docker 180 || die "Docker does not start any more: journalctl -u docker"
}

project_containers() { # project_containers PROJECT [SERVICE]: IDs, without one-off ones
  local filters=(--filter "label=com.docker.compose.project=$1"
    --filter label=com.docker.compose.oneoff=False)
  [[ -z "${2:-}" ]] || filters+=(--filter "label=com.docker.compose.service=$2")
  list_containers "${filters[@]}"
}

# container_of PROJECT SERVICE: its container, empty without one.
container_of() { project_containers "$1" "$2" | sed -n 1p; }

infra_container() { container_of "${COMPOSE_PROJECT}" "$1"; }

release_container() { container_of "$(release_project "$1")" "$2"; }

inspect() { # inspect CONTAINER TEMPLATE
  docker container inspect --format "$2" "$1" 2>/dev/null || true
}

# One that keeps crashing runs, too, for Docker.
container_running() {
  [[ -n "$1" && "$(inspect "$1" '{{.State.Running}}')" == true ]]
}

stays_up() { # stays_up CONTAINER: it runs, and Docker does not start it again and again
  local state before="" deadline=$(($(uptime_s) + 60))
  state="$(inspect "$1" '{{.State.Status}} {{.RestartCount}}')"
  until [[ "${state}" == "running 0" || "${state}" == "${before}" ]] || (($(uptime_s) >= deadline)); do
    before="${state}"
    sleep 10
    state="$(inspect "$1" '{{.State.Status}} {{.RestartCount}}')"
  done
  [[ "${state}" == "running 0" || ("${state}" == "running "* && "${state}" == "${before}") ]]
}

# The Compose projects of the releases of this installation.
release_projects() {
  docker container ls -a --filter label=opencuria.release \
    --format '{{.Label "com.docker.compose.project"}}' | sort -u |
    grep -E "^${COMPOSE_PROJECT}-(src-[0-9a-f]+|[0-9]+-[0-9]+(-dev-[0-9]+)?)\$" || true
}

# project_release PROJECT: the release its containers belong to.
project_release() {
  docker container ls -a --filter "label=com.docker.compose.project=$1" \
    --format '{{.Label "opencuria.release"}}' | sed -n 1p
}

# The release the gateway forwards to; unversioned: the layout from before releases, one
# Compose project with fixed container names; empty: no control plane.
serving_release() {
  local slug id
  slug="$(cat "${GATEWAY_DIR}/active.release" 2>/dev/null)" || true
  # Usually the installed one, also when somebody removed its files or those of the gateway.
  id="$(installed_release)"
  if [[ -n "${id}" ]] &&
    [[ "${slug}" == "${id//./-}" || ( -z "${slug}" && -f "${INSTALL_DIR}/.bootstrapped" ) ]]; then
    printf '%s' "${id}"
    return 0
  fi
  for id in "${RELEASES_DIR}"/*; do
    id="${id##*/}"
    [[ -z "${slug}" || "${id//./-}" != "${slug}" ]] || { printf '%s' "${id}"; return 0; }
  done
  [[ "${DOCKER_STATE}" == up ]] || return 0
  if [[ -n "${slug}" ]]; then
    project_release "${COMPOSE_PROJECT}-${slug}"
  elif [[ -n "$(infra_container backend)" ]]; then
    printf unversioned
  fi
}

# serving_container SERVICE: a container of the release that serves before the update.
serving_container() {
  case "${JOURNAL[from]:-${FROM}}" in
    "") ;;
    unversioned) infra_container "$1" ;;
    *) release_container "${JOURNAL[from]:-${FROM}}" "$1" ;;
  esac
}

show_container_log() { # show_container_log CONTAINER LINES: end of its log, on the terminal
  local line
  while IFS= read -r line; do say "" "    | " "${line}"; done \
    < <(docker container logs --tail "$2" "$1" 2>&1 | cut -c 1-300)
}

# http_status CONTAINER HOST PORT PATH [JSON]: status code of a GET, or of a POST with
# JSON, from inside CONTAINER (an image of the backend, whose health check uses bash too).
http_status() {
  docker container exec "$1" timeout 10 bash -c '
    exec 3<>"/dev/tcp/$1/$2" || exit 1
    if [[ -z "$4" ]]; then
      printf "GET %s HTTP/1.0\r\nHost: localhost\r\n\r\n" "$3" >&3
    else
      printf "POST %s HTTP/1.0\r\nHost: localhost\r\nContent-Type: application/json\r\nContent-Length: %s\r\n\r\n%s" \
        "$3" "${#4}" "$4" >&3
    fi
    read -r _ code _ <&3 && printf %s "${code}"' _ "$2" "$3" "$4" "${5:-}" 2>/dev/null || true
}

# wait_for_backend CONTAINER [SECONDS]: until its API is healthy. Fails early when the
# container keeps crashing.
wait_for_backend() {
  local deadline=$(($(uptime_s) + ${2:-300})) restarts state before=""
  until [[ "$(http_status "$1" localhost 8000 /api/v1/health/)" == 200 ]]; do
    state="$(inspect "$1" '{{.State.Status}} {{.RestartCount}}')"
    restarts="${state#* }"
    before="${before:-${restarts}}"
    if (($(uptime_s) >= deadline || restarts >= before + 3)) || [[ -z "${state}" || "${state}" == exited* ]]; then
      show_container_log "$1" 15
      return 1
    fi
    sleep 1
  done
}

local_url() { # local_url [ADDRESS:]PORT: a published port, asked from this host
  local host="${1%:*}"
  case "${host}" in
    "$1" | 0.0.0.0) host=127.0.0.1 ;;
    "[::]") host="[::1]" ;; # Docker opens it for IPv6 alone
  esac
  printf 'http://%s:%s' "${host}" "${1##*:}"
}

# published_url SETTING DEFAULT: where .env (BACKEND_PORT) wants a port of the gateway.
published_url() {
  local value
  value="$(env_value "${INSTALL_DIR}/.env" "$1")"
  local_url "${value:-$2}"
}

# container_url CONTAINER PORT: where a port of a container answers; .env may already
# name another one.
container_url() {
  local address
  address="$(docker container port "$1" "$2/tcp" 2>/dev/null | sed -n 1p)" && [[ -n "${address}" ]] || return 1
  local_url "${address}"
}

# database_exec SERVICE COMMAND...: in the db or redis container.
database_exec() {
  local container
  container="$(infra_container "$1")"
  shift
  docker container exec "${container}" "$@"
}

db_user() { local user; user="$(env_value "${INSTALL_DIR}/.env" DB_USER)"; printf '%s' "${user:-opencuria}"; }
db_name() { local name; name="$(env_value "${INSTALL_DIR}/.env" DB_NAME)"; printf '%s' "${name:-opencuria}"; }

databases_ready() {
  database_exec db pg_isready -q -U "$(db_user)" >/dev/null 2>&1 &&
    [[ "$(database_exec redis redis-cli ping 2>/dev/null)" == PONG ]]
}

# wait_for_databases SECONDS [SERVICE...]: until both answer. SERVICE may be new containers.
wait_for_databases() {
  local deadline=$(($(uptime_s) + $1))
  until databases_ready; do
    (($(uptime_s) < deadline)) && ! keeps_crashing "${@:2}" || return 1
    sleep 1
  done
}

# keeps_crashing SERVICE...: whether one of these new containers of the infrastructure
# ends again and again. Nothing serves while it is waited for.
keeps_crashing() {
  local service restarts
  for service in "$@"; do
    restarts="$(inspect "$(infra_container "${service}")" '{{.RestartCount}}')"
    ((${restarts:-3} < 3)) || return 0
  done
  return 1
}

start_stopped() { # start_stopped SERVICE: a container of the infrastructure that exists
  local container
  container="$(infra_container "$1")"
  container_running "${container}" || docker container start "${container}" >/dev/null ||
    die "The $1 container does not start: $(tail -n 1 "${LOG_FILE}")"
}

# ensure_databases: PostgreSQL and Redis run; existing containers stay as they are.
ensure_databases() {
  local service missing=()
  for service in db redis; do
    if [[ -z "$(infra_container "${service}")" ]]; then
      missing+=("${service}")
    else
      start_stopped "${service}"
    fi
  done
  if [[ "${#missing[@]}" -gt 0 ]]; then
    install_compose_files "${RELEASES_DIR}/${JOURNAL[to]}"
    infra_compose up -d --no-deps "${missing[@]}" ||
      die "Could not start ${missing[*]}: $(tail -n 1 "${LOG_FILE}")"
  fi
  if ! wait_for_databases 180; then
    for service in db redis; do show_container_log "$(infra_container "${service}")" 10; done
    die "PostgreSQL or Redis did not become ready (log above)."
  fi
}

# install_compose_files DIR: the infrastructure of the release in DIR becomes the one
# that "docker compose" in the installation directory manages.
install_compose_files() {
  local file
  for file in "${COMPOSE_FILES[@]}"; do
    cmp -s "$1/${file}" "${INSTALL_DIR}/${file}" || replace_file "${INSTALL_DIR}/${file}" 644 <"$1/${file}"
  done
}
