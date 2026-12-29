# Sourced by install.sh: what the steps of an update do (journal.sh runs them, in the
# order of STEPS). Each one can run again after a crash in the middle of it.
# shellcheck shell=bash

step_prepare() {
  local id
  step "Preparing OpenCuria ${TARGET_VERSION:-(${VERSION})}"
  check_disk
  if with_server; then
    check_memory
    check_major "$(json_file "${ACTIVE_FILE}" version)" "$(json_file "${RELEASE_DIR}/release.json" version)"
    check_gateway_ports
  fi
  if is_source_release; then name_source_release; fi
  pull_images
  if with_server; then
    check_postgres
    check_redis_password
  fi
  id="$(release_id)"
  valid_version "${id}" || [[ "${id}" =~ ^src-[0-9a-f]{12}$ ]] || die "The release has no valid name: ${id}"
  if needs_docker; then
    forget_lost_containers "${COMPOSE_PROJECT}" "${PUSH_PROJECT}" "$(release_project "${id}")" ||
      die "Docker lists containers that it lost in a crash, and Compose fails next to them. Restart Docker when OpenCuria can be unavailable for a few seconds (systemctl restart docker), then run the installer again. Nothing was changed."
  fi
  place_release "${id}"
  if with_runner; then runner_prepare "${id}"; fi
  save_files
  if with_server && [[ "${SERVER_ENV}" -eq 0 ]]; then write_server_env; fi
  if [[ "${PROXY_NEW}" -eq 1 ]]; then write_proxy_env; fi
  if with_server; then note_settings; fi
  printf '%s\n' "${id}" >"${UPDATE_DIR}/prepared"
}

step_start() {
  local to="${JOURNAL[to]}" backend recovery
  if [[ -n "${JOURNAL[from]}" ]]; then
    step "Starting $(release_label "${to}") beside the running version"
  else
    step "Starting $(release_label "${to}")"
  fi
  write_settings
  check_infra "${to}"
  if [[ "${JOURNAL[from]}" == unversioned ]]; then pin_unversioned_proxy; fi
  start_services "${to}" backend webapp recovery
  backend="$(release_container "${to}" backend)"
  wait_for_backend "${backend}" || die "The new API did not become healthy (log above)."
  check_api "${backend}"
  check_webapp "${backend}" "webapp-${to//./-}"
  recovery="$(release_container "${to}" recovery)"
  stays_up "${recovery}" || {
    show_container_log "${recovery}" 15
    die "The new recovery service is not running (log above)."
  }
}

step_switch() {
  local to="${JOURNAL[to]}" from="${JOURNAL[from]}"
  step "Switching to $(release_label "${to}")"
  release_proxy_ports
  point_gateway "${to}"
  [[ -n "$(infra_container gateway)" ]] || create_gateway
  if [[ "${from}" == unversioned ]]; then stop_unversioned; fi
  start_stopped gateway
  wait_for_gateway "${to}" || {
    show_container_log "$(infra_container gateway)" 10
    die "$(release_label "${to}") does not answer through the gateway."
  }
  write_active "${JOURNAL[version]}" "${to}" "${from}" 0
}

# step_apply: the installed version again, with what changed in .env, and whatever was
# missing or stopped. A container of its own tries the settings first.
step_apply() {
  local to="${JOURNAL[to]}" service changed=() probe
  step "Applying the settings of $(release_label "${to}")"
  ensure_databases
  write_settings
  for service in "${RELEASE_SERVICES[@]}"; do
    if release_service_changed "${to}" "${service}"; then changed+=("${service}"); fi
  done
  if [[ " ${changed[*]-} " == *" backend "* && -n "$(release_container "${to}" backend)" ]]; then
    probe="$(release_project "${to}")-probe"
    docker container rm -f "${probe}" >/dev/null 2>&1 || true
    release_compose "${to}" run -d --no-deps --name "${probe}" backend
    wait_for_backend "${probe}" ||
      die "The API does not start with the settings in ${INSTALL_DIR}/.env (log above); it keeps running with the previous ones."
    check_api "${probe}"
    docker container rm -f "${probe}" >/dev/null 2>&1 || true
  fi
  start_services "${to}" backend webapp recovery
  wait_for_backend "$(release_container "${to}" backend)" || die "The API did not become healthy (log above)."
  apply_worker "${changed[@]}"
  point_gateway "${to}"
  [[ -n "$(infra_container gateway)" ]] || create_gateway
  start_stopped gateway
  wait_for_gateway "${to}" || die "OpenCuria does not answer through the gateway."
  write_active "${JOURNAL[version]}" "${to}" "$(json_file "${ACTIVE_FILE}" previous)" \
    "$([[ "$(json_file "${ACTIVE_FILE}" infra_pending)" == true ]] && printf 1 || printf 0)"
}

# release_service_changed RELEASE SERVICE: whether its container is missing or was made
# from other settings, by Compose's own mark of a configuration.
release_service_changed() {
  local container
  container="$(release_container "$1" "$2")"
  [[ -z "${container}" ||
    "$(release_compose "$1" config --hash "$2" | awk '{ print $2 }')" != \
    "$(inspect "${container}" '{{index .Config.Labels "com.docker.compose.config-hash"}}')" ]]
}

# apply_worker CHANGED...: new settings reach the worker once its runs wait at a safe
# point; runs that reach none keep the worker as it is.
apply_worker() {
  local to="${JOURNAL[to]}" worker backend
  worker="$(release_container "${to}" execution)"
  backend="$(release_container "${to}" backend)"
  if [[ " $* " == *" execution "* ]] && container_running "${worker}" && ! work_paused &&
    ! pause_work "${backend}"; then
    info "Runs are active: the worker keeps its settings until you run the update again"
    return 0
  fi
  start_services "${to}" execution
  wait_for_worker "${to}" || die "The worker did not start (log above)."
  # Also a pause that a crash left behind.
  [[ ! -f "${UPDATE_DIR}/paused" ]] || resume_work "${backend}"
}

# step_retire: the replaced releases take no new work. Their API ends; their worker
# finishes its runs and exits.
step_retire() {
  local project id service container states stop=()
  states="$(worker_states "$(release_container "${JOURNAL[to]}" backend)")" || states=""
  for project in $(release_projects); do
    id="$(project_release "${project}")"
    [[ "${id}" != "${JOURNAL[to]}" ]] || continue
    for service in backend webapp recovery; do
      container="$(container_of "${project}" "${service}")"
      if container_running "${container}"; then stop+=("${container}"); fi
    done
    container="$(container_of "${project}" execution)"
    [[ -n "${container}" ]] || continue
    docker container update --restart no "${container}" >/dev/null
    container_running "${container}" || continue
    if grep -q "^${id} standby " <<<"${states}"; then
      stop+=("${container}")
    else
      info "The worker of ${id} finishes its runs and then ends"
    fi
  done
  [[ "${#stop[@]}" -eq 0 ]] || docker container stop "${stop[@]}" >/dev/null
}

# Migrations and tries of settings that a crash left behind.
remove_one_off_containers() {
  local project container
  for project in $(release_projects); do
    for container in $(list_containers --filter "label=com.docker.compose.project=${project}" \
      --filter label=com.docker.compose.oneoff=True); do
      docker container rm -f "${container}" >/dev/null 2>&1 || true
    done
  done
}

step_cleanup() {
  local keep=() previous release dir project reference service old_images=()
  if with_server; then
    for service in db redis gateway; do old_images+=("$(applied_image "${service}")"); done
    note_applied_services
    remove_unversioned
  elif [[ "${JOURNAL[failed]}" == "" && ! -f "${INSTALL_DIR}/.env" ]]; then
    # A host without a control plane notes what it runs only now.
    previous="${JOURNAL[from]}"
    [[ "${previous}" != "${JOURNAL[to]}" ]] || previous="$(json_file "${ACTIVE_FILE}" previous)"
    write_active "${JOURNAL[version]}" "${JOURNAL[to]}" "${previous}" 0
  fi
  point_command
  prune_backups
  if with_runner; then prune_runners; fi
  detect_docker
  if [[ "${DOCKER_STATE}" == up ]]; then
    # shellcheck disable=SC2046 # names without spaces
    forget_lost_containers $(release_projects) || true
  fi
  lines_to keep "$(kept_releases)"
  if [[ "${DOCKER_STATE}" == up ]]; then
    remove_one_off_containers
    for project in $(release_projects); do
      release="$(project_release "${project}")"
      [[ " ${keep[*]} " != *" ${release} "* ]] || continue
      remove_release_containers "${release}"
    done
  fi
  for dir in "${RELEASES_DIR}"/*; do
    release="${dir##*/}"
    [[ -d "${dir}" && " ${keep[*]} " != *" ${release} "* ]] || continue
    if [[ -f "${dir}/compose.yml" ]]; then
      for service in db redis gateway; do old_images+=("$(compose_image "${dir}/compose.yml" "${service}")"); done
    fi
    remove_tree "${dir}"
  done
  [[ "${DOCKER_STATE}" == up ]] || return 0
  remove_images "${keep[@]}"
  for reference in "${old_images[@]}"; do
    [[ -n "${reference}" ]] || continue
    grep -qsF "image: ${reference}" "${RELEASES_DIR}"/*/compose.yml "${UPDATE_DIR}"/applied/*/compose.yml ||
      docker image rm "${reference}" >/dev/null 2>&1 || true # another program uses it
  done
}
