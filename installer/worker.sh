# Sourced by install.sh: the workers that execute agent runs. Two releases' workers live
# side by side while an update hands over; the database knows which one is active.
# shellcheck shell=bash

WORKER_START_LIMIT=300 # seconds until a new worker is active
PAUSE_LIMIT=600        # seconds the running work gets to reach a point to pause at
OLD_WORKER_LIMIT=1800  # seconds a new major version waits for the workers of older releases

# worker_states CONTAINER: "RELEASE STATE RUNS" of every live worker, asked in a backend
# container; fails when the backend does not answer.
worker_states() {
  local out flat i
  out="$(manage "$1" execution_status 2>/dev/null)" && flat="$(json_flat <<<"${out}")" || return 1
  for ((i = 0; i < 100; i++)); do
    [[ -n "$(json_get "${flat}" "workers/${i}/state")" ]] || break
    [[ "$(json_get "${flat}" "workers/${i}/alive")" == true ]] || continue
    printf '%s %s %s\n' "$(json_get "${flat}" "workers/${i}/release")" \
      "$(json_get "${flat}" "workers/${i}/state")" "$(json_get "${flat}" "workers/${i}/runs")"
  done
}

# wait_for_worker RELEASE: until its worker is ready and has the work. It takes it by
# itself, but not when its release had to give it back before: then it stands by, so
# that a restarted container never takes the work from the release that serves.
wait_for_worker() {
  local deadline=$(($(uptime_s) + WORKER_START_LIMIT)) container backend restarts before states
  container="$(release_container "$1" execution)"
  backend="$(release_container "$1" backend)"
  before="$(inspect "${container}" '{{.RestartCount}}')"
  while :; do
    states="$(worker_states "${backend}")" || states=""
    if grep -q "^$1 active " <<<"${states}"; then return 0; fi
    ! grep -q "^$1 standby " <<<"${states}" || manage "${backend}" execution_activate "$1" || true
    restarts="$(inspect "${container}" '{{.RestartCount}}')"
    if [[ -z "${restarts}" ]] || (($(uptime_s) >= deadline || restarts >= ${before:-0} + 3)); then
      show_container_log "${container}" 15
      return 1
    fi
    sleep 1
  done
}

step_worker() {
  local to="${JOURNAL[to]}" old
  step "Starting the new worker"
  if [[ "${JOURNAL[from]}" == unversioned ]]; then
    # LEGACY(single-compose-project): a worker from before releases cannot share the
    # work with another one, so it stops first.
    old="$(infra_container execution)"
    [[ -z "${old}" ]] || docker container stop -t 60 "${old}" >/dev/null
  elif [[ -n "${JOURNAL[from]}" ]]; then
    # The old one ends once it is replaced and has no runs; Docker would start it again.
    old="$(release_container "${JOURNAL[from]}" execution)"
    [[ -z "${old}" ]] || docker container update --restart no "${old}" >/dev/null
  fi
  start_services "${to}" execution
  # One of a release that another one replaced meanwhile would not start again.
  docker container update --restart unless-stopped "$(release_container "${to}" execution)" >/dev/null
  wait_for_worker "${to}" || die "The new worker did not take over the work (log above)."
}

# take_back_worker: the old release's worker gets the work again.
take_back_worker() {
  local from="${JOURNAL[from]}" to="${JOURNAL[to]}" new old backend
  new="$(release_container "${to}" execution)"
  if [[ -n "${from}" && "${from}" != unversioned ]]; then
    backend="$(release_container "${from}" backend)"
    old="$(release_container "${from}" execution)"
    if [[ -n "${old}" ]]; then
      docker container update --restart unless-stopped "${old}" >/dev/null
      docker container start "${old}" >/dev/null || true
    fi
    # Without a live worker of the old release there is nothing to activate yet: it
    # takes over by itself once the new one is gone.
    manage "${backend}" execution_activate "${from}" ||
      info "The worker of ${from} takes over once the new one has stopped"
  fi
  if container_running "${new}"; then docker container stop "${new}" >/dev/null || true; fi
}

# old_workers_ended SECONDS RELEASE: the workers of releases before it end when they have
# no runs.
old_workers_ended() {
  local deadline=$(($(uptime_s) + $1))
  while [[ -n "$(draining_releases "$2")" ]]; do
    (($(uptime_s) < deadline)) || return 1
    sleep 2
  done
}

# pause_work CONTAINER: no worker starts anything new and what runs waits at a safe
# point. Fails, with the work going on, when a run reaches none in time. The file
# "paused" tells the next attempt after a crash that a pause was asked for or reached.
pause_work() {
  local container="$1" deadline=$(($(uptime_s) + PAUSE_LIMIT)) states
  echo asked | replace_file "${UPDATE_DIR}/paused" 600
  LIMIT=60 manage "${container}" execution_pause --seconds "$((PAUSE_LIMIT + 600))" ||
    { resume_work "${container}"; return 1; }
  while :; do
    # RUNS counts what still executes, not what waits.
    if states="$(worker_states "${container}")" && ! grep -qv ' 0$' <<<"${states:-none 0}"; then
      echo reached | replace_file "${UPDATE_DIR}/paused" 600
      return 0
    fi
    (($(uptime_s) < deadline)) || break
    sleep 3
  done
  resume_work "${container}"
  return 1
}

# pause_all_work CONTAINER: ... and the workers of earlier releases have ended: during a
# pause their runs move to the new one, which goes on with them afterwards.
pause_all_work() {
  pause_work "$1" || return 1
  if old_workers_ended 60 "${JOURNAL[to]}"; then return 0; fi
  resume_work "$1"
  return 1
}

work_paused() { [[ "$(cat "${UPDATE_DIR}/paused" 2>/dev/null)" == reached ]]; }

resume_work() { # resume_work CONTAINER
  local i
  for i in 1 2 3; do
    ! LIMIT=60 manage "$1" execution_resume || { rm -f "${UPDATE_DIR}/paused"; return 0; }
    sleep $((i * 2))
  done
  rm -f "${UPDATE_DIR}/paused"
  warn "Could not end the pause of the running work; it ends by itself within 20 minutes."
}
