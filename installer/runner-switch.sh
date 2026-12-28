# Sourced by install.sh: replaces the running runner and brings the previous one back
# when the new one does not work.
#
# The two talk through files in the runner's state directory, never through its log:
#   control/drain        ours: start no new image build or capture
#   control/status.json  the runner's, rewritten at least every 10 seconds: version, pid,
#                        connected, builds, ready_to_stop, at
#   control/update.json  ours: how the update goes on; the runner tells its control plane
#
# update/runner/ holds what a restore needs, also after a crash: next (the version to
# start), settings, link, unit and env (what was there before), switched (written before
# the first of them changes) and failed (why the previous version comes back).
# shellcheck shell=bash

RUNNER_BUILD_WAIT=14400   # image builds and captures have to end first
RUNNER_STOP_WAIT=120      # systemd ends the previous one by force after 90 seconds
RUNNER_CONNECT_WAIT=180   # the new version has to reach its control plane
RUNNER_SETTLE=30          # ... and to stay connected
RUNNER_SILENCE=120        # a runner that says nothing for so long hangs
RUNNER_UPDATE_UNIT=opencuria-runner-update # of src/services/self_update.py
RUNNER_STATUS=""          # status.json, as lines of json_flat
RUNNER_FAILURE=""         # why wait_for_runner gave up

runner_control() { # the control directory of the runner, by its settings
  local dir
  dir="$(env_value "${INSTALL_DIR}/runner/.env" RUNNER_STATE_DIR)"
  printf '%s/control' "${dir:-${STATE_DIR}}"
}

# note_runner_update STATE [REASON]: for people who do not see this host, so the reason
# is a sentence without paths and output. Never a cause to fail.
note_runner_update() {
  local dir reason=null target="${JOURNAL[version]:-${TARGET_VERSION:-${LOCAL_VERSION}}}"
  if [[ -n "${OPENCURIA_NEXT_HOP:-}" && ("${MODE}" == runner || "${ACTION}" == runner-update) ]]; then
    # A stop is not the end: the update goes on, and also fails, as the one to its target.
    [[ "$1" != "done" || "${target}" == "${OPENCURIA_NEXT_HOP}" ]] || return 0
    target="${OPENCURIA_NEXT_HOP}"
  fi
  dir="$(runner_control)"
  [[ -z "${2:-}" ]] ||
    reason="\"$(json_escape "$(sed -E -e 's#(^|[ "(])/[^] ,;:")]+#\1[path]#g' \
      -e "s#\(see (the output )?above\)#(see the log of the update on the runner's host)#" -e 's/^./\u&/' <<<"$2" | cut -c 1-500)")\""
  { install -d -m 700 "${dir%/*}" "${dir}" && rm -f "${dir}"/update.json.new.* &&
    printf '{"schema": 1, "target": "%s", "from": "%s", "state": "%s", "reason": %s, "at": "%s"}\n' \
      "${target}" "${JOURNAL[from]:-}" "$1" "${reason}" "$(now)" |
    replace_file "${dir}/update.json" 600; } 2>/dev/null ||
    warn "Could not note the state of the update for the control plane."
}

# begin_runner_update: a runner starts the installer of its next version by itself
# (src/services/self_update.py), without the bootstrap that takes the lock and cleans up
# first. Its control plane also hears of an update that ends before the first step.
begin_runner_update() {
  local last reason
  trap 'end_runner_update $?' EXIT
  take_lock runner-update
  resume_interrupted
  restarted_by_systemd || return 0
  last="$(json_file "${RESULT_FILE}" to)"
  # One more attempt with a version that failed would only restart the runner again.
  if [[ "${last}" == "${TARGET_VERSION}" || "${last}" == "${OPENCURIA_NEXT_HOP:-}" ]] &&
    [[ "$(json_file "${RESULT_FILE}" result)" != "done" ]]; then
    reason="$(json_file "${RESULT_FILE}" reason)"
    [[ "${reason}" == "${INTERRUPTED_REASON}" ]] || die "${reason}"
  fi
  # The one before was already beyond this stop.
  last="$(runner_release)"
  if [[ -n "${OPENCURIA_NEXT_HOP:-}" ]] && valid_version "${last}" && version_less "${TARGET_VERSION}" "${last}"; then
    continue_to_target "${last}"
  fi
}

# restarted_by_systemd: this is not the first start of the unit that the runner started,
# because the installer before was killed.
restarted_by_systemd() {
  [[ "$(systemctl show -p NRestarts --value "${RUNNER_UPDATE_UNIT}" 2>/dev/null)" == [1-9]* ]]
}

end_runner_update() { # end_runner_update STATUS
  if [[ "$1" -ne 0 && "$(json_file "$(runner_control)/update.json" state)" == preparing ]]; then
    note_runner_update failed "${LAST_ERROR:-The installer stopped unexpectedly}"
  fi
  cleanup
}

end_drain() { rm -f "$(runner_control)/drain"; }

runner_active() { systemctl is-active --quiet "${RUNNER_SERVICE}"; }

runner_property() { systemctl show -p "$1" --value "${RUNNER_SERVICE}" 2>/dev/null; }

# read_runner_status: status.json of the process that runs now, into RUNNER_STATUS;
# fails when that process wrote none.
read_runner_status() {
  local pid file
  file="$(runner_control)/status.json"
  RUNNER_STATUS=""
  [[ -f "${file}" ]] && RUNNER_STATUS="$(json_flat <"${file}")" || return 1
  pid="$(runner_property MainPID)" || return 1
  [[ "$(json_get "${RUNNER_STATUS}" schema)" == 1 && "${pid:-0}" != 0 &&
    "$(json_get "${RUNNER_STATUS}" pid)" == "${pid}" ]]
}

runner_connected() { [[ "$(json_get "${RUNNER_STATUS}" connected)" == true ]]; }

# -- before the switch -----------------------------------------------------------------

# wait_for_builds: until the running runner says that a stop interrupts nothing long.
# Commands, terminals and streams survive the restart and are not waited for.
wait_for_builds() {
  local control began heard before builds told=""
  runner_active || return 0
  # LEGACY(runner-directory): a runner from before releases knows no control files.
  [[ "$(active_runner)" != unversioned ]] || return 0
  control="$(runner_control)"
  install -d -m 700 "${control%/*}" "${control}"
  # What is there was written before the runner could see the drain file.
  read_runner_status || true
  before="${RUNNER_STATUS}"
  touch "${control}/drain"
  began="$(uptime_s)" heard="$(uptime_s)"
  while runner_active; do
    if read_runner_status && [[ "${RUNNER_STATUS}" != "${before}" ]]; then
      before="${RUNNER_STATUS}" heard="$(uptime_s)"
      [[ "$(json_get "${RUNNER_STATUS}" ready_to_stop)" != true ]] || return 0
      builds="$(json_get "${RUNNER_STATUS}" builds)"
      if [[ "${builds}" != "${told}" && "${builds}" != 0 ]]; then
        told="${builds}"
        info "Waiting until the running image builds and captures are done (${builds:-some})"
        note_runner_update waiting
      fi
    fi
    if (($(uptime_s) - heard > RUNNER_SILENCE)); then
      warn "The running runner does not answer; it is restarted without waiting for image builds."
      return 0
    fi
    (($(uptime_s) - began < RUNNER_BUILD_WAIT)) ||
      die "Image builds or captures are still running after $((RUNNER_BUILD_WAIT / 3600)) hours. The runner keeps its version; try again later."
    touch "${control}/drain" # a forgotten one must not be honoured forever
    sleep 2
  done
}

runner_unit_text() { # runner_unit_text NAME: the unit of a version
  sed "s|__RUNNER_DIR__|${RUNNERS_DIR}/$1|g" "${RUNNERS_DIR}/$1/systemd/${RUNNER_SERVICE}.service"
}

# runner_env_text NAME: the .env this version gets: the one in use, or the example of a
# new installation, with the values of this run.
runner_env_text() {
  local file="${INSTALL_DIR}/runner/.env" work values=() key value
  [[ -f "${file}" ]] || file="${RUNNERS_DIR}/$1/.env.example"
  while IFS='=' read -r key value; do values+=("${key}" "${value}"); done <"${UPDATE_DIR}/runner/settings"
  work="$(mktemp "${UPDATE_DIR}/runner/env.XXXXXX")" # 0600: it holds the token
  cat "${file}" >"${work}"
  set_env_values "${work}" "${values[@]}"
  cat "${work}"
  rm -f "${work}"
}

# runner_up_to_date NAME: exactly this version runs, with these settings, and is
# connected: a second run, or one after a crash, does not restart it.
runner_up_to_date() {
  local env_file="${RUNNERS_DIR}/$1/.env" started
  [[ "$(active_runner)" == "$1" && -f "${env_file}" && ! -L "${RUNNER_UNIT}" ]] && runner_active || return 1
  cmp -s "${RUNNER_UNIT}" <(runner_unit_text "$1") && cmp -s "${env_file}" <(runner_env_text "$1") || return 1
  started="$(date -d "$(TZ=UTC runner_property ExecMainStartTimestamp)" +%s 2>/dev/null)" || return 1
  (($(stat -c %Y "${env_file}") <= started)) || return 1
  read_runner_status && runner_connected
}

# -- the switch ------------------------------------------------------------------------

# step_runner: the version that "prepare" completed replaces the running one. When this
# fails, take_back_runner brings the previous one back.
step_runner() {
  local saved="${UPDATE_DIR}/runner" next previous
  next="$(cat "${saved}/next")"
  if pin_libvirt_firewall_backend; then
    systemctl restart libvirtd || die "Restarting libvirtd failed. Check: systemctl status libvirtd"
  fi
  systemctl enable --now libvirtd >/dev/null 2>&1 ||
    die "Could not start libvirtd. Check: systemctl status libvirtd"
  # Workspace storage holds tenant data. QEMU only needs to traverse it; the
  # runner keeps the files in it owner-only.
  install -d -m 711 "${DATA_DIR}" "${DATA_DIR}"/{images,base-images,disks,snapshots}
  adopt_runner_directory
  previous="$(active_runner)"
  if runner_up_to_date "${next}"; then
    info "The runner already runs $(release_label "${JOURNAL[to]}") and is connected"
    # One that a crashed installer had just started has to stay so.
    [[ ! -f "${saved}/switched" ]] || expect_runner "${next}"
  else
    step "Installing the runner in ${RUNNERS_DIR}/${next}"
    if [[ ! -f "${saved}/switched" ]]; then
      wait_for_builds
      save_runner "${next}" "${previous}"
    fi
    [[ -z "$(cat "${saved}/link")" ]] || note_runner_update switching
    switch_runner "${next}"
  fi
  [[ ! -e "$(runner_control)/update.json" && -z "${previous}" ]] || note_runner_update "done"
  end_drain
}

# save_runner NEXT PREVIOUS: what take_back_runner needs; "switched" marks it complete.
save_runner() {
  local saved="${UPDATE_DIR}/runner"
  rm -f "${saved}"/{unit,env}
  printf '%s\n' "$2" >"${saved}/link"
  if [[ -f "${RUNNER_UNIT}" && ! -L "${RUNNER_UNIT}" ]]; then cp -p "${RUNNER_UNIT}" "${saved}/unit"; fi
  if [[ "$1" == "$2" ]]; then cp -p "${RUNNERS_DIR}/$2/.env" "${saved}/env"; fi
  flush "${saved}"/* "${saved}"
  : | replace_file "${saved}/switched" 600
}

switch_runner() { # switch_runner NAME
  runner_env_text "$1" | replace_file "${RUNNERS_DIR}/$1/.env" 600
  point_runner "$1"
  runner_unit_text "$1" | write_runner_unit
  step "Starting the runner"
  start_runner || die "Could not start ${RUNNER_SERVICE}. Check: journalctl -u ${RUNNER_SERVICE} -n 50"
  expect_runner "$1"
}

expect_runner() { # expect_runner NAME: the version that just started works
  if ! wait_for_runner "$(cat "${RUNNERS_DIR}/$1/VERSION")"; then
    show_runner_log
    die "${RUNNER_FAILURE}"
  fi
  info "Runner connected to $(env_value "${RUNNERS_DIR}/$1/.env" RUNNER_BACKEND_URL)"
}

write_runner_unit() { # the text on standard input
  # Replacing the file also clears a mask (a symlink to /dev/null).
  [[ ! -L "${RUNNER_UNIT}" ]] || rm -f "${RUNNER_UNIT}"
  replace_file "${RUNNER_UNIT}" 644
}

# start_runner: one job of systemd that stops the running one first, so there are never
# two and a crash of the installer leaves none stopped. Returns once that one is gone,
# which may take a while to put its sessions down; wait_for_runner sees how it goes on.
start_runner() {
  local before deadline
  systemctl daemon-reload || return 1
  systemctl enable --quiet "${RUNNER_SERVICE}" || return 1
  systemctl reset-failed "${RUNNER_SERVICE}" >/dev/null 2>&1 || true
  before="$(runner_property MainPID)"
  systemctl restart --no-block "${RUNNER_SERVICE}" || return 1
  deadline=$(($(uptime_s) + RUNNER_STOP_WAIT))
  while [[ "${before:-0}" != 0 && "$(runner_property MainPID)" == "${before}" ]] &&
    (($(uptime_s) < deadline)); do sleep 0.5; done
}

# wait_for_runner VERSION: until the runner that just started is this version and has been
# connected for RUNNER_SETTLE seconds. The reason of a failure goes to RUNNER_FAILURE.
wait_for_runner() {
  local version="$1" deadline since="" pid="" refused="" restarts late label
  label="$(release_label "${version}")"
  [[ "${version}" != "${LOCAL_VERSION}" ]] || label="The runner"
  deadline=$(($(uptime_s) + RUNNER_CONNECT_WAIT))
  while :; do
    if read_runner_status && [[ "$(json_get "${RUNNER_STATUS}" version)" == "${version}" ]] && runner_connected; then
      if [[ -z "${since}" || "$(json_get "${RUNNER_STATUS}" pid)" != "${pid}" ]]; then
        since="$(uptime_s)" pid="$(json_get "${RUNNER_STATUS}" pid)"
      fi
      if (($(uptime_s) - since >= RUNNER_SETTLE)); then return 0; fi
    else
      since=""
      refused="$(json_get "${RUNNER_STATUS}" error)"
    fi
    restarts="$(runner_property NRestarts)" late=""
    if [[ -z "${since}" ]] && (($(uptime_s) >= deadline)); then late=1; fi
    if ((${restarts:-0} >= (late ? 1 : 3))); then
      RUNNER_FAILURE="${label} stops again and again after its start"
      return 1
    elif [[ -n "${late}" ]]; then
      RUNNER_FAILURE="${label} did not reach its control plane within ${RUNNER_CONNECT_WAIT} seconds${refused:+ (${refused})}"
      return 1
    fi
    sleep 1
  done
}

show_runner_log() { # for the person at the terminal; nothing decides by it
  local line
  while IFS= read -r line; do say "" "    | " "${line}"; done \
    < <(journalctl -u "${RUNNER_SERVICE}" -n 20 --no-pager 2>&1 | cut -c 1-300)
}

# -- the way back ----------------------------------------------------------------------

# take_back_runner: the runner from before this update, if it was replaced, and nothing
# left of the new one. The reason is in update/runner/failed. A runner installed for the
# first time stays: it connects as soon as its control plane lets it.
take_back_runner() {
  local saved="${UPDATE_DIR}/runner" previous=""
  end_drain
  if [[ -f "${saved}/switched" ]]; then
    previous="$(cat "${saved}/link")"
    [[ -n "${previous}" ]] || return 0
    step "Bringing back the previous runner"
    [[ ! -f "${saved}/env" ]] || replace_file "${RUNNERS_DIR}/${previous}/.env" 600 <"${saved}/env"
    point_runner "${previous}"
    if [[ -f "${saved}/unit" ]]; then
      write_runner_unit <"${saved}/unit"
    else
      runner_unit_text "${previous}" | write_runner_unit
    fi
    note_runner_update failed "$(cat "${saved}/failed" 2>/dev/null)"
    start_runner && previous_runner_works "${previous}" || {
      show_runner_log
      note_runner_update failed "$(cat "${saved}/failed" 2>/dev/null). The previous runner does not reach its control plane either"
      warn "The previous runner does not connect either. Check: journalctl -u ${RUNNER_SERVICE} -n 50"
      printf '%s\n' "${RUNNER_FAILURE:-it does not run}" >"${REASON_FILE}" || true
      exit "${ROLLED_BACK_ILL}"
    }
    info "The previous runner is connected again"
  elif [[ -f "${saved}/failed" ]]; then
    note_runner_update failed "$(cat "${saved}/failed")"
  fi
  # Nothing is left to bring back, first of all; the reason stays until the journal closes.
  rm -f "${saved}/switched"
  rm -f "${saved}"/{next,settings,link,unit,env}
  prune_runners
}

previous_runner_works() { # previous_runner_works NAME
  if [[ "$1" == unversioned ]]; then # LEGACY(runner-directory): tells nothing about itself
    sleep 10
    runner_active && [[ "$(runner_property NRestarts)" -eq 0 ]]
  else
    wait_for_runner "$(cat "${RUNNERS_DIR}/$1/VERSION")"
  fi
}
