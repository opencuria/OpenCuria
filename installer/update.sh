# Sourced by install.sh: runs an installation or an update step by step, takes it back
# when a step before the switch fails, and finishes what a crash cut off.
# shellcheck shell=bash

UPDATE_STATUS=0   # exit status of the run
PLAN=()           # its steps
SERVER_DOWN=""    # why the new release does not serve after a later step
EXIT_INCOMPLETE=4 # the new version serves, but a step after the switch failed
ROLLED_BACK_ILL=3 # taken back, but the old version does not work

# release_label ID: how messages call a release.
release_label() {
  case "$1" in
    "") printf 'nothing' ;;
    unversioned) printf 'the installed version' ;;
    src-*) printf 'OpenCuria (build %s)' "${1#src-}" ;;
    *) printf 'OpenCuria %s' "$1" ;;
  esac
}

# Without the switch done, nobody depends on the new release yet. An update of the runner
# alone switches in the step "runner".
before_switch() {
  local switch=switch
  if runner_alone; then
    ! runner_switched || return 1
    switch=runner
  elif [[ "${JOURNAL[action]}" != update ]] || ! with_server; then
    return 1
  fi
  [[ "${STEP_INDEX[${JOURNAL[step]}]}" -lt "${STEP_INDEX[${switch}]}" ||
    ( "${JOURNAL[step]}" == "${switch}" && "${JOURNAL[state]}" != "done" ) ]]
}

# A runner that is installed for the first time has nothing to go back to.
runner_alone() { [[ "${MODE}" == runner && -n "${JOURNAL[from]}" ]]; }

runner_switched() { [[ -f "${UPDATE_DIR}/runner/switched" && ! -f "${UPDATE_DIR}/runner/failed" ]]; }

plan_steps() { # the steps after prepare, into PLAN
  PLAN=()
  if with_server; then
    PLAN=(backup migrate start worker switch retire infra)
    [[ "${JOURNAL[action]}" != apply ]] || PLAN=(migrate apply retire infra)
  fi
  if [[ "${WITH_PROXY}" -eq 1 ]]; then PLAN+=(push); fi
  if with_runner; then PLAN+=(runner); fi
  PLAN+=(cleanup)
}

fails_the_run() { # fails_the_run STEP: whether its failure takes back what the run did
  before_switch || [[ "$1" == migrate || "$1" == apply ]] ||
    { [[ "$1" == runner && "${JOURNAL[state]}" == started ]] && runner_alone; }
}

run_update() {
  local step
  open_log "${ACTION}"
  handle_step_signals
  end_orphaned_step
  # Lets the journal grow and a rollback write its files on a full disk.
  { head -c 8388608 /dev/zero >"${UPDATE_DIR}/reserve"; } 2>/dev/null ||
    die "No space left in ${INSTALL_DIR}. Nothing was changed."
  JOURNAL=([action]=update [mode]="${MODE}" [proxy]="${WITH_PROXY}" [from]="${FROM}"
    [to]="${TARGET_VERSION}" [version]="${TARGET_VERSION}" [log]="${LOG_FILE}" [download]="${WORK_DIR}"
    [started]="$(now)" [step]="" [state]="" [failed]="")
  if [[ "${PROXY_NEW}" -eq 1 ]]; then JOURNAL[proxy]=new; fi
  # An installer that was killed at its very end leaves the files for its own rollback.
  rm -rf "${SAVED_DIR}" "${SAVED_DIR}.partial" "${UPDATE_DIR}"/{push,prepared,paused,settings}
  if runner_alone; then note_runner_update preparing; fi
  journal_step prepare started
  run_child step_prepare
  if [[ "${STEP_STATUS}" -ne 0 ]]; then
    give_up
    return 0
  fi
  JOURNAL[to]="$(cat "${UPDATE_DIR}/prepared")"
  JOURNAL[version]="$(release_value "${JOURNAL[to]}" version)"
  if [[ "${JOURNAL[to]}" == "${FROM}" ]]; then JOURNAL[action]=apply; fi
  journal_step prepare "done"
  start_guard
  plan_steps
  for step in "${PLAN[@]}"; do
    if [[ "${INTERRUPTED}" -eq 0 && ("${step}" == push || "${step}" == runner || "${step}" == cleanup) ]]; then
      ensure_admin
    fi
    if [[ "${INTERRUPTED}" -eq 0 ]]; then
      if [[ "${step}" == runner && "${SERVER_READY}" -eq 0 ]] && with_server; then continue; fi
      run_step "${step}" "step_${step}"
      if [[ "${STEP_STATUS}" -eq 0 ]]; then continue; fi
    elif before_switch; then
      STEP_STATUS=1
    fi
    if fails_the_run "${step}"; then
      give_up
      return 0
    fi
    [[ "${INTERRUPTED}" -eq 0 ]] || break
    note_failure "${step}"
    [[ -z "${SERVER_DOWN}" ]] || break
  done
  finish_update
}

# The first account needs the API behind the gateway; the runner needs its token.
ensure_admin() {
  with_server && [[ "${SERVER_READY}" -eq 0 && -z "${ADMIN_FAILED:-}" ]] || return 0
  run_child create_admin
  if [[ "${STEP_STATUS}" -eq 0 ]]; then
    SERVER_READY=1
  else
    ADMIN_FAILED=1
    PASSWORD_GENERATED=0
    note_failure "admin account"
  fi
}

# note_failure STEP: the update goes on without it, unless the step left something stopped
# that does not start again.
note_failure() {
  local reason
  reason="$(failure_reason)"
  if [[ "$1" == retire || "$1" == infra ]]; then
    run_child serve_again
    if [[ "${STEP_STATUS}" -ne 0 ]]; then
      SERVER_DOWN="${reason}; $(failure_reason)"
      return 0
    fi
  fi
  # Noted first: after a crash from here on the next installer brings the runner back.
  [[ "$1" != runner ]] || note_runner_failure "${reason}"
  JOURNAL[failed]+="${JOURNAL[failed]:+; }$1: ${reason}"
  write_journal || true
  [[ "$1" != runner ]] || give_up_runner
}

give_up_runner() { # the previous runner again
  run_child take_back_runner
  [[ "${STEP_STATUS}" -ne 0 ]] || return 0
  JOURNAL[failed]+="; the previous runner does not work either: $(failure_reason)"
  write_journal || true
}

note_runner_failure() {
  local file="${UPDATE_DIR}/runner/failed"
  { install -d -m 700 "${file%/*}" && { printf '%s\n' "$1" | replace_file "${file}" 600 || : >"${file}"; }; } \
    2>/dev/null || true
}

# finish_update: the new release serves. After Ctrl-C the guard, which waits for the end
# of this process, does the rest: a step such as infra must not stay half done.
finish_update() {
  local rest="The remaining steps go"
  trap '' INT TERM
  if [[ "${INTERRUPTED}" -eq 1 ]]; then
    if with_server; then rest="$(release_label "${JOURNAL[to]}") serves; the remaining steps go"; fi
    warn "Interrupted. ${rest} on in the background, see: $(installer_command) status"
    UPDATE_STATUS="${EXIT_INCOMPLETE}"
    return 0
  elif [[ -n "${SERVER_DOWN}" ]]; then
    error "$(release_label "${JOURNAL[to]}") is installed but does not serve: ${SERVER_DOWN}"
    keep_trying "${SERVER_DOWN}"
    UPDATE_STATUS=1
    return 0
  fi
  rm -f "${UPDATE_DIR}/reserve" "${UPDATE_DIR}/prepared" "${UPDATE_DIR}/migrate.out"
  if [[ -n "${JOURNAL[failed]}" ]] && ! with_server; then
    close_journal incomplete "${JOURNAL[failed]}"
    error "${JOURNAL[failed]#*: }"
    info "Run the installer again to retry. Log: ${LOG_FILE}"
    UPDATE_STATUS=1
    return 0
  elif [[ -n "${JOURNAL[failed]}" ]]; then
    close_journal incomplete "${JOURNAL[failed]}"
    warn "$(release_label "${JOURNAL[to]}") serves, but not everything worked: ${JOURNAL[failed]}"
    info "Run the installer again to retry. Log: ${LOG_FILE}"
    UPDATE_STATUS="${EXIT_INCOMPLETE}"
    return 0
  fi
  close_journal "done" ""
}

# keep_trying REASON: what failed may work in a moment, for example when Docker is back. So
# the journal stays open: the guard goes on when this process ends, then the next start of
# the host or the next run of the installer. Only that one gives up, to start afresh.
keep_trying() {
  if [[ -n "${JOURNAL[tried]:-}" && "${GUARD}" -eq 0 ]]; then
    close_journal incomplete "$1"
    info "Check: docker ps -a, docker logs, ${INSTALL_DIR}/releases. Log: ${LOG_FILE}"
    return 0
  fi
  JOURNAL[tried]="$1"
  write_journal || true
  info "This goes on in the background as long as it can help, and when you run the installer again."
  info "Check: $(installer_command) status, docker ps -a. Log: ${LOG_FILE}"
}

# give_up: end an update that failed before the switch, with the old release serving.
give_up() {
  local reason from="${JOURNAL[from]}" to="${JOURNAL[to]}" step="${JOURNAL[step]}" old
  old="$(release_label "${from}")"
  old="${old^}"
  reason="$(failure_reason)"
  rm -f "${UPDATE_DIR}/reserve"
  UPDATE_STATUS=1
  if [[ "${MODE}" == runner ]]; then note_runner_failure "${reason}"; fi
  trap '' INT TERM # taking back takes seconds, and half of it helps nobody
  run_child roll_back
  case "${STEP_STATUS}" in
    0)
      close_journal rolled-back "${reason}"
      if [[ "${from}" == "${to}" ]]; then
        error "Failed: ${reason}"
        info "${old} keeps running as before."
      elif [[ -n "${from}" ]]; then
        error "The update failed in step \"${step}\": ${reason}"
        info "${old} keeps running; the update was taken back."
      else
        error "The installation failed in step \"${step}\": ${reason}"
      fi
      ;;
    "${ROLLED_BACK_ILL}")
      close_journal incomplete "${reason}"
      error "The update failed in step \"${step}\": ${reason}"
      if with_server; then
        error "It was taken back, but the API, the web app or the worker of $(release_label "${from}") does not answer. Check: ${INSTALL_DIR}/releases, docker ps -a, docker logs; then run the installer again."
      else
        error "It was taken back, but the previous runner does not connect either. Check: journalctl -u ${RUNNER_SERVICE} -n 50; then run the installer again."
      fi
      ;;
    *)
      error "The update failed (${reason}) and could not be taken back: $(failure_reason)"
      keep_trying "${reason}"
      return 0
      ;;
  esac
  info "Log: ${LOG_FILE}"
  [[ -z "${to}" || "${to}" == "${from}" ]] || run_child discard_release
  rm -f "${UPDATE_DIR}/reserve" "${UPDATE_DIR}/prepared" "${UPDATE_DIR}/migrate.out"
}

# discard_release: files and images of the release that did not make it.
discard_release() {
  local keep=()
  prune_backups
  lines_to keep "$(kept_releases)"
  # The runner's own update names this directory when systemd starts it again.
  if [[ " ${keep[*]-} " != *" ${JOURNAL[to]} "* && "${MODE}" != runner ]]; then
    remove_tree "${RELEASES_DIR}/${JOURNAL[to]}"
  fi
  rm -rf "${RELEASES_DIR}"/*.partial
  if [[ -d "${RELEASES_DIR}" ]]; then rmdir --ignore-fail-on-non-empty "${RELEASES_DIR}"; fi
  ! docker_ready || remove_images "${keep[@]}"
}

wait_for_docker() { # wait_for_docker SECONDS
  local deadline=$(($(uptime_s) + $1))
  command -v docker >/dev/null || return 1
  until docker_ready; do
    # A host that shuts down starts it no more.
    (($(uptime_s) < deadline)) && [[ "$(systemctl is-system-running 2>/dev/null)" != stopping ]] || return 1
    sleep 2
  done
}

# roll_back: everything as before the update. The database keeps its new schema, which
# the old release understands by rule; it is never restored from the backup.
roll_back() {
  local to="${JOURNAL[to]}" from="${JOURNAL[from]}" at container replaced=""
  rm -f "${UPDATE_DIR}/reserve"
  if with_runner; then take_back_runner; fi
  [[ -d "${SAVED_DIR}" ]] || return 0 # nothing changed yet
  step "Taking back the update"
  at="${STEP_INDEX[${JOURNAL[step]}]}"
  if ! with_server; then
    restore_files .env
    roll_back_push
    return 0
  fi
  wait_for_docker 180 || die "Docker does not answer."
  rm -f "${BACKUP_DIR}"/*.partial
  end_leftover_dump
  docker container rm -f "$(migrate_container)" "$(release_project "${to}")-probe" >/dev/null 2>&1 || true
  remove_half_replaced "${COMPOSE_PROJECT}" "$(release_project "${to}")"
  if ((at >= ${STEP_INDEX[switch]})) && [[ -z "${from}" || "${from}" == unversioned ]]; then
    container="$(infra_container gateway)"
    [[ -z "${container}" ]] || docker container rm -f "${container}" >/dev/null
  fi
  restore_all_files
  rm -f "${GATEWAY_DIR}/Caddyfile.next"
  if [[ -d "${GATEWAY_DIR}" ]]; then rmdir --ignore-fail-on-non-empty "${GATEWAY_DIR}"; fi
  if ((at >= ${STEP_INDEX[switch]})) && [[ -n "${from}" && "${from}" != unversioned ]]; then
    reload_gateway || docker container restart "$(infra_container gateway)" >/dev/null
  fi
  if [[ "${from}" == "${to}" ]]; then
    ((at < ${STEP_INDEX[apply]})) || replaced=replaced
  else
    if ((at >= ${STEP_INDEX[worker]})); then take_back_worker; fi
    if ((at >= ${STEP_INDEX[start]})); then remove_release_containers "${to}"; fi
  fi
  roll_back_push
  case "${from}" in
    "") roll_back_new_server ;;
    unversioned)
      unpin_unversioned_proxy
      start_unversioned
      unversioned_serves || exit "${ROLLED_BACK_ILL}"
      ;;
    *)
      # Also when somebody had removed the file with the name before the update.
      forward_to "${from}"
      bring_back_infra
      bring_back_release "${from}" "${replaced}"
      release_serves "${from}" || exit "${ROLLED_BACK_ILL}"
      ;;
  esac
}

restore_all_files() {
  local file files=()
  for file in "${SAVED_FILES[@]}"; do
    # The database was created with the password in a new .env.
    [[ "${file}" != .env || -f "${SAVED_DIR}/.env" ]] ||
      ! docker volume inspect "${DB_VOLUME}" >/dev/null 2>&1 || continue
    # The old proxy has it mounted: unpin_unversioned_proxy.
    [[ "${file}" != Caddyfile ]] || continue
    files+=("${file}")
  done
  restore_files "${files[@]}"
}

remove_release_containers() { # remove_release_containers ID
  local containers=()
  lines_to containers "$(list_containers --filter "label=com.docker.compose.project=$(release_project "$1")")"
  [[ "${#containers[@]}" -gt 0 ]] || return 0
  docker container stop -t 30 "${containers[@]}" >/dev/null || true
  docker container rm -f "${containers[@]}" >/dev/null
}

# The database of a new installation stays for the next attempt, with .env.
roll_back_new_server() {
  local service container
  for service in db redis; do
    container="$(infra_container "${service}")"
    [[ -n "${container}" ]] || continue
    docker container stop "${container}" >/dev/null || true
    docker container rm -f "${container}" >/dev/null
  done
}

roll_back_push() {
  if [[ "${JOURNAL[proxy]}" == new ]]; then
    rm -rf "${PUSH_DIR}"
  elif [[ "${JOURNAL[proxy]}" == 1 && ",$(env_value "${PUSH_DIR}/.env" COMPOSE_PROFILES)," == *,tls,* ]] &&
    [[ -z "$(container_of "${PUSH_PROJECT}" caddy)" ]]; then
    push_compose --profile tls up -d --no-deps caddy
  fi
}

# -- after a crash ---------------------------------------------------------------------------

# start_over: the guard from its beginning, for as long as Docker is away. Meanwhile
# another installer can have the lock; that one also starts Docker.
start_over() {
  command -v docker >/dev/null || die "Docker is gone. Install it and run the installer again."
  trap - INT TERM HUP PIPE # what is ignored stays ignored across exec
  exec 9>&-
  sleep 2
  exec bash "${RELEASE_DIR}/install.sh" resume --guard --dir "${INSTALL_DIR}" --release "${RELEASE_DIR}"
}

check_server() { # after a crash behind the switch: all of the new release serves
  with_server || return 0
  run_child serve_again
  [[ "${STEP_STATUS}" -eq 0 ]] || SERVER_DOWN="$(failure_reason)"
}

resume_update() {
  local step index checked=0
  [[ "${GUARD}" -eq 1 ]] || take_lock resume
  if ! read_journal; then
    remove_resume_unit
    return 0
  fi
  MODE="${JOURNAL[mode]}" FROM="${JOURNAL[from]}" ACTION=update
  if [[ "${JOURNAL[proxy]}" != 0 ]]; then WITH_PROXY=1; fi
  if needs_docker && [[ "${GUARD}" -eq 0 ]]; then
    start_docker 1
  elif needs_docker && ! wait_for_docker 60; then
    start_over
  fi
  open_log resume
  JOURNAL[log]="${LOG_FILE}"
  handle_step_signals
  end_orphaned_step
  remove_download "${JOURNAL[download]}"
  if [[ -f "${INSTALL_DIR}/.bootstrapped" ]]; then SERVER_READY=1; fi
  VERSION="${INSTALLED_TAG:-latest}" INSTALLED_TAG="${VERSION}"
  PREVIEW_DOMAIN="$(env_value "${INSTALL_DIR}/.env" PREVIEW_DOMAIN)"
  PREVIEW_PORTS="$(env_value "${INSTALL_DIR}/.env" PREVIEW_PORTS)"
  info "An update to $(release_label "${JOURNAL[to]}") was interrupted in step \"${JOURNAL[step]}\""
  if needs_docker; then
    drop_lost_containers "${COMPOSE_PROJECT}" "${PUSH_PROJECT}" \
      "$(release_project "${JOURNAL[from]}")" "$(release_project "${JOURNAL[to]}")"
  fi
  recover_runner
  detect_files
  detect_docker
  runner_resume_settings
  index="${STEP_INDEX[${JOURNAL[step]}]}"
  if before_switch || [[ "${JOURNAL[step]}" == prepare || "${JOURNAL[action]}" == apply &&
    "${index}" -lt "${STEP_INDEX[apply]}" ]]; then
    { cat "${UPDATE_DIR}/runner/failed" 2>/dev/null || printf '%s\n' "${JOURNAL[tried]:-${INTERRUPTED_REASON}}"; } >"${REASON_FILE}"
    give_up
    [[ -f "${JOURNAL_FILE}" ]] || UPDATE_STATUS=0
    return 0
  fi
  if [[ "${JOURNAL[state]}" == "done" ]]; then index=$((index + 1)); fi
  plan_steps
  for step in "${PLAN[@]}"; do
    ((${STEP_INDEX[${step}]} >= index)) || continue
    if [[ "${step}" == retire || "${step}" == infra ]]; then
      # The renewal of the gateway needs the API. What fails here, the check below tells.
      run_child replace_lost_containers
    elif ((checked == 0 && ${STEP_INDEX[${step}]} > ${STEP_INDEX[infra]})); then
      checked=1
      check_server
      [[ -z "${SERVER_DOWN}" ]] || break
    fi
    [[ "${INTERRUPTED}" -eq 0 ]] || break # no signal would end the next step
    if [[ "${step}" == runner && "${SERVER_READY}" -eq 0 ]] && with_server; then
      note_failure "admin account"
      continue
    elif [[ "${step}" == runner && -f "${UPDATE_DIR}/runner/failed" ]]; then
      if [[ "${JOURNAL[failed]}" == *"runner: "* ]]; then
        give_up_runner
      else
        cp "${UPDATE_DIR}/runner/failed" "${REASON_FILE}"
        note_failure runner
      fi
      continue
    fi
    run_step "${step}" "step_${step}"
    if [[ "${STEP_STATUS}" -ne 0 ]] && fails_the_run "${step}"; then
      give_up
      return 0
    fi
    [[ "${INTERRUPTED}" -eq 0 ]] || break
    [[ "${STEP_STATUS}" -eq 0 ]] || note_failure "${step}"
    [[ -z "${SERVER_DOWN}" ]] || break
  done
  ((index <= STEP_INDEX[cleanup])) || check_server # the crash came behind the last step
  finish_update
  [[ "${UPDATE_STATUS}" -ne 0 ]] || info "The interrupted update to $(release_label "${JOURNAL[to]}") is complete"
}
