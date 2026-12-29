# Sourced by install.sh: PostgreSQL, Redis and the gateway's container. They outlive
# releases and are recreated only when their image or a setting of them changed.
# shellcheck shell=bash

# service_changed SERVICE FILE: whether the container of SERVICE differs from the Compose
# file FILE in its image or in the label opencuria.revision.
service_changed() {
  local container wanted revision
  container="$(infra_container "$1")"
  [[ -n "${container}" ]] || return 0
  wanted="$(docker image inspect --format '{{.Id}}' "$(compose_image "$2" "$1")" 2>/dev/null)" || return 0
  [[ "$(inspect "${container}" '{{.Image}}')" == "${wanted}" ]] || return 0
  revision="$(inspect "${container}" '{{index .Config.Labels "opencuria.revision"}}')"
  [[ "${revision:-1}" != "$(service_revision "$2" "$1")" ]]
}

service_revision() { # service_revision FILE SERVICE
  awk -v service="  $2:" '
    /^  [^ ]/ { inside = ($0 == service) }
    inside && $1 == "opencuria.revision:" { gsub(/"/, "", $2); print $2; exit }
  ' "$1"
}

gateway_changed() {
  local container
  container="$(infra_container gateway)"
  [[ -z "${container}" ||
    "$(infra_compose config --hash gateway | awk '{ print $2 }')" != \
    "$(inspect "${container}" '{{index .Config.Labels "com.docker.compose.config-hash"}}')" ]]
}

# set_infra_pending 0|1: noted for "status"; the next update tries again.
set_infra_pending() {
  local flat
  flat="$(json_flat <"${ACTIVE_FILE}")"
  write_active "$(json_get "${flat}" version)" "$(json_get "${flat}" release)" \
    "$(json_get "${flat}" previous)" "$1"
}

# write_active VERSION RELEASE PREVIOUS INFRA_PENDING: which release is installed.
write_active() {
  printf '{"schema": 1, "version": "%s", "release": "%s", "previous": "%s", "channel": "%s", "infra_pending": %s, "at": "%s"}\n' \
    "$1" "$2" "$3" "$(channel_name)" "$([[ "$4" -eq 1 ]] && printf true || printf false)" "$(now)" |
    replace_file "${ACTIVE_FILE}" 644
}

# draining_releases RELEASE: the earlier ones whose workers still finish runs beside it.
draining_releases() {
  local project
  for project in $(release_projects); do
    [[ "${project}" != "$(release_project "$1")" ]] || continue
    if container_running "$(container_of "${project}" execution)"; then project_release "${project}"; fi
  done
}

# recreate_gateway: a new image or other ports. Requests fail for the second in which
# no gateway holds the ports, so this happens only when it has to.
recreate_gateway() {
  local to="${JOURNAL[to]}"
  if ! gateway_changed; then
    start_stopped gateway
    return 0
  fi
  step "Renewing the gateway"
  check_gateway_file Caddyfile "$(compose_image "${INSTALL_DIR}/compose.yml" gateway)" new ||
    die "The gateway of this release does not work with its configuration (see above); the previous one keeps running."
  # While the API still starts, as after a power failure, a new gateway would seem to be broken.
  wait_for_backend "$(release_container "${to}" backend)" ||
    die "The API does not answer; the gateway was not changed."
  if ! start_gateway; then
    warn "Docker could not start the new gateway: $(tail -n 1 "${LOG_FILE}")"
  elif wait_for_gateway "${to}" 20; then
    return 0
  else
    show_container_log "$(infra_container gateway)" 10
    warn "The new gateway does not serve; the previous one comes back."
  fi
  start_applied gateway && wait_for_gateway "${to}" || die "The gateway does not serve (log above)."
  die "The gateway of this release does not start on this host; the previous one keeps running."
}

# recreate_databases SERVICE...: with every run paused and the API stopped, whose
# requests the gateway holds for a minute.
recreate_databases() {
  local to="${JOURNAL[to]}" backend failed=0 service
  backend="$(release_container "${to}" backend)"
  if ! work_paused && ! pause_all_work "${backend}"; then
    set_infra_pending 1
    info "Runs are active: $* stay on their version until the next update"
    return 0
  fi
  # What it writes now, it does not have to write while nothing serves.
  [[ " $* " != *" db "* ]] ||
    database_exec db psql -U "$(db_user)" -d "$(db_name)" -Xqc CHECKPOINT >/dev/null 2>&1 || true
  release_compose "${to}" stop recovery execution
  release_compose "${to}" stop backend
  if ! infra_compose up -d --no-deps "$@" || ! wait_for_databases 60 "$@"; then
    warn "$* did not become ready on the new version; the previous one comes back."
    for service in "$@"; do show_container_log "$(infra_container "${service}")" 10; done
    failed=1
    start_applied "$@" && wait_for_databases 180 ||
      die "PostgreSQL or Redis does not start any more (log above)."
  fi
  release_compose "${to}" up -d --no-deps backend
  wait_for_backend "$(release_container "${to}" backend)" ||
    die "The API did not come back after the renewal of $*."
  release_compose "${to}" up -d --no-deps recovery execution
  wait_for_worker "${to}" || die "The worker did not come back after the renewal of $*."
  resume_work "$(release_container "${to}" backend)"
  set_infra_pending "${failed}"
  [[ "${failed}" -eq 0 ]] || die "$* keep the previous version; the next update tries again."
}

step_infra() {
  local service changed=() dir="${RELEASES_DIR}/${JOURNAL[to]}"
  ensure_databases
  install_compose_files "${dir}"
  recreate_gateway
  for service in db redis; do
    if service_changed "${service}" "${dir}/compose.yml"; then changed+=("${service}"); fi
  done
  if [[ "${#changed[@]}" -eq 0 && ! -f "${UPDATE_DIR}/paused" ]]; then
    [[ "$(json_file "${ACTIVE_FILE}" infra_pending)" != true ]] || set_infra_pending 0
    return 0
  fi
  [[ "${#changed[@]}" -gt 0 ]] || changed=(db redis)
  step "Renewing ${changed[*]}"
  recreate_databases "${changed[@]}"
}

# serve_again: a step behind the switch that failed halfway, for example because Docker was
# restarted, may have left something stopped. No other release is there to serve.
serve_again() {
  local to="${JOURNAL[to]}"
  step "Checking that $(release_label "${to}") serves"
  wait_for_docker 180 || die "Docker does not answer."
  drop_lost_containers "${COMPOSE_PROJECT}" "$(release_project "${to}")"
  bring_back_infra
  release_compose "${to}" up -d --no-recreate --no-deps "${RELEASE_SERVICES[@]}" ||
    die "Docker could not start $(release_label "${to}"): $(tail -n 1 "${LOG_FILE}")"
  release_serves "${to}" || die "The API, the web app or the worker does not answer."
}

# replace_lost_containers: those of the new release that Docker lost in a crash behind the
# switch, which no step makes any more.
replace_lost_containers() {
  local to="${JOURNAL[to]}" service lost=()
  for service in "${RELEASE_SERVICES[@]}"; do
    [[ -n "$(release_container "${to}" "${service}")" ]] || lost+=("${service}")
  done
  [[ "${#lost[@]}" -gt 0 ]] || return 0
  serve_again
}

release_serves() { # release_serves ID: until all of it answers, with a pause ended
  local backend
  backend="$(release_container "$1" backend)"
  wait_for_backend "${backend}" || return 1
  if ! wait_for_gateway "$1"; then # perhaps a new one, as in bring_back_infra
    warn "Nothing answers through the gateway; restoring its last working configuration."
    start_applied gateway && wait_for_gateway "$1" || return 1
  fi
  [[ ! -f "${UPDATE_DIR}/paused" ]] || resume_work "${backend}"
  wait_for_worker "$1"
}

# -- what the running containers were made from ------------------------------------------
#
# .env and the Compose files in the installation directory may already have changed when a
# container turns out not to work with them, also in the run before this one. So
# update/applied/SERVICE keeps those that the container of each service was made from.

note_applied() { # note_applied SERVICE FILE...: they work
  local dir="${UPDATE_DIR}/applied/$1" file
  shift
  install -d -m 700 "${dir%/*}" "${dir}"
  for file in "$@"; do
    cmp -s "${INSTALL_DIR}/${file}" "${dir}/${file}" ||
      replace_file "${dir}/${file}" 600 <"${INSTALL_DIR}/${file}"
  done
}

# note_applied_services: at the end of an update, for every container that has what the
# files say now. One that kept its version or its settings keeps its note as well.
note_applied_services() {
  local to="${JOURNAL[to]}" service
  for service in "${RELEASE_SERVICES[@]}"; do
    cmp -s "${INSTALL_DIR}/.env" "${UPDATE_DIR}/applied/${service}/.env" ||
      release_service_changed "${to}" "${service}" || note_applied "${service}" .env
  done
  gateway_changed || note_applied gateway .env "${COMPOSE_FILES[@]}"
  for service in db redis; do
    service_changed "${service}" "${INSTALL_DIR}/compose.yml" || note_applied "${service}" .env "${COMPOSE_FILES[@]}"
  done
}

applied_image() { # applied_image SERVICE: the image its container was made from
  local file="${UPDATE_DIR}/applied/$1/compose.yml"
  [[ ! -f "${file}" ]] || compose_image "${file}" "$1"
}

# applied_compose SERVICE ARGS...: Compose on a service of the infrastructure as it last
# worked. An installation that never noted it has the files from before this update, and
# those of now for a service that this update brought.
applied_compose() {
  local dir service="$1"
  shift
  for dir in "${UPDATE_DIR}/applied/${service}" "${SAVED_DIR}" "${INSTALL_DIR}"; do
    [[ ! -f "${dir}/.env" || ! -f "${dir}/compose.yml" ||
      -z "$(compose_image "${dir}/compose.yml" "${service}")" ]] || break
  done
  compose_from "${dir}" "${dir}/.env" "$@"
}

start_applied() { # start_applied SERVICE...: the infrastructure as it last worked
  local service
  wait_for_docker 180 || return 1
  drop_lost_containers "${COMPOSE_PROJECT}"
  for service in "$@"; do
    applied_compose "${service}" up -d --no-deps "${service}" || return 1
  done
}

bring_back_infra() { # it runs, and what does not work comes back as it last worked
  local service container
  for service in db redis gateway; do
    container="$(infra_container "${service}")"
    container_running "${container}" || docker container start "${container}" >/dev/null ||
      start_applied "${service}" || die "Docker could not start ${service}: $(tail -n 1 "${LOG_FILE}")"
  done
  # A renewal that a crash cut off may have left a new one that runs but does not work.
  wait_for_databases 180 db redis || {
    warn "PostgreSQL or Redis does not answer; restoring both as they last worked."
    start_applied db redis && wait_for_databases 180
  } || die "PostgreSQL or Redis no longer answers."
}

# bring_back_release ID [replaced]: its containers run. After a try of new settings in
# them ("replaced") they get the ones they last worked with.
bring_back_release() {
  local service container env
  for service in "${RELEASE_SERVICES[@]}"; do
    env="${UPDATE_DIR}/applied/${service}/.env"
    if [[ ! -f "${RELEASES_DIR}/$1/compose.release.yml" ]]; then # somebody removed its files
      container="$(release_container "$1" "${service}")"
      [[ -z "${container}" ]] || docker container start "${container}" >/dev/null
    elif [[ "${2:-}" == replaced && -f "${env}" ]]; then
      SETTINGS="${env}" release_compose "$1" up -d --no-deps "${service}"
    else
      release_compose "$1" up -d --no-recreate --no-deps "${service}"
    fi
  done
}

# -- files a rollback restores ---------------------------------------------------------

SAVED_FILES=(.env active.json "${COMPOSE_FILES[@]}" Caddyfile gateway/Caddyfile gateway/active.release)

save_files() {
  local file
  rm -rf "${SAVED_DIR}" "${SAVED_DIR}.partial"
  install -d -m 700 "${SAVED_DIR}.partial" "${SAVED_DIR}.partial/gateway"
  for file in "${SAVED_FILES[@]}"; do
    [[ ! -f "${INSTALL_DIR}/${file}" ]] || cp -pL "${INSTALL_DIR}/${file}" "${SAVED_DIR}.partial/${file}"
  done
  sync
  mv "${SAVED_DIR}.partial" "${SAVED_DIR}"
  flush "${UPDATE_DIR}"
}

restore_files() { # restore_files FILE...: as they were before this update
  local file
  [[ -d "${SAVED_DIR}" ]] || return 0
  for file in "$@"; do
    if [[ ! -f "${SAVED_DIR}/${file}" ]]; then
      rm -f "${INSTALL_DIR}/${file}"
    elif ! cmp -s "${SAVED_DIR}/${file}" "${INSTALL_DIR}/${file}"; then
      replace_file "${INSTALL_DIR}/${file}" <"${SAVED_DIR}/${file}"
    fi
  done
}

# compose_from DIR ENV ARGS...: Compose on the infrastructure with the settings in ENV and
# the files in DIR; the installation directory has those that DIR lacks.
compose_from() {
  local dir="$1" env="$2" names=() files=() name
  shift 2
  IFS=: read -ra names <<<"$(env_value "${env}" COMPOSE_FILE)"
  [[ "${#names[@]}" -gt 0 ]] || names=(compose.yml)
  for name in "${names[@]}"; do
    if [[ -f "${dir}/${name}" ]]; then
      name="${dir}/${name}"
    elif [[ "${name}" != /* ]]; then
      name="${INSTALL_DIR}/${name}"
    fi
    files+=(--file "${name}")
  done
  docker compose --project-directory "${INSTALL_DIR}" --env-file "${env}" "${files[@]}" "$@"
}

# check_infra ID: Compose accepts the infrastructure of a release, which changes only
# after the switch.
check_infra() {
  compose_from "${RELEASES_DIR}/$1" "${INSTALL_DIR}/.env" config --quiet ||
    die "Compose does not accept the infrastructure of $(release_label "$1"): $(tail -n 1 "${LOG_FILE}")"
}
