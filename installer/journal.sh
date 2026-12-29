# Sourced by install.sh: the journal of an update, the shell each step runs in and
# what happens when either of them dies.
# shellcheck shell=bash

# The steps in their order. The journal names a step before it starts and again once
# it is done. A failure or a crash before "switch" is done takes the update back; from
# then on it only goes forward.
STEPS=(prepare backup migrate start worker switch apply retire infra push runner cleanup)
JOURNAL_KEYS=(action mode proxy from to version step state failed tried log download started at)
declare -A JOURNAL=() STEP_INDEX=()
for STEP in "${!STEPS[@]}"; do STEP_INDEX[${STEPS[STEP]}]="${STEP}"; done

STEP_STATUS=0  # exit status of the last step
STEP_SHELL=""  # process of the step's shell, set inside it
STEP_PID=""    # the same, seen from outside
INTERRUPTED=0  # SIGINT or SIGTERM arrived
INTERRUPTED_REASON="the installer was interrupted"
DISK_FULL=0    # the record of a step could not be written
NO_RECORD=73   # exit status of a step's shell for the same
GUARD_PID=""
REASON_FILE="" # why a step failed, written by die
RESUME_UNIT=/etc/systemd/system/opencuria-update-resume.service

now() { date -u +%Y-%m-%dT%H:%M:%SZ; }

# -- journal -----------------------------------------------------------------------

write_journal() (
  trap '' INT TERM # Ctrl-C reaches the commands below as well
  JOURNAL[at]="$(now)"
  {
    printf '{\n  "schema": 1'
    for key in "${JOURNAL_KEYS[@]}"; do
      printf ',\n  "%s": "%s"' "${key}" "$(json_escape "${JOURNAL[${key}]:-}")"
    done
    printf '\n}\n'
  } | replace_file "${JOURNAL_FILE}" 600
)

read_journal() { # fails without an open journal
  local flat key
  [[ -f "${JOURNAL_FILE}" ]] || return 1
  flat="$(json_flat <"${JOURNAL_FILE}")" && [[ "$(json_get "${flat}" schema)" == 1 ]] ||
    die "Cannot read ${JOURNAL_FILE}, the record of an interrupted update."
  JOURNAL=()
  for key in "${JOURNAL_KEYS[@]}"; do JOURNAL[${key}]="$(json_get "${flat}" "${key}")"; done
  key="${JOURNAL[step]:-none}"
  [[ -n "${STEP_INDEX[${key}]:-}" ]] || die "Unknown step in ${JOURNAL_FILE}: ${key}"
}

# journal_step NAME started|done: what could not be written did not happen.
journal_step() {
  local step="${JOURNAL[step]}" state="${JOURNAL[state]}"
  JOURNAL[step]="$1" JOURNAL[state]="$2"
  write_journal && return 0
  JOURNAL[step]="${step}" JOURNAL[state]="${state}"
  return 1
}

# close_journal RESULT REASON: done, rolled-back or incomplete. What the run did is on
# disk before the journal goes: after a crash, whatever Docker lost has to be mended.
close_journal() {
  rm -rf "${UPDATE_DIR}/runner"
  sync
  printf '{"schema": 1, "result": "%s", "from": "%s", "to": "%s", "step": "%s", "reason": "%s", "at": "%s", "log": "%s"}\n' \
    "$1" "${JOURNAL[from]}" "${JOURNAL[to]}" "${JOURNAL[step]}" "$(json_escape "$2")" "$(now)" \
    "${JOURNAL[log]}" | replace_file "${RESULT_FILE}" 600
  rm -f "${JOURNAL_FILE}"
  flush "${UPDATE_DIR}"
  rm -rf "${SAVED_DIR}" "${UPDATE_DIR}"/{push,step,environment,settings}
  remove_resume_unit
  stop_guard
}

# Commands print into the log of the run; the terminal shows what the installer says.
open_log() { # open_log NAME
  install -d -m 700 "${UPDATE_DIR}" "${UPDATE_DIR}/log"
  LOG_FILE="${UPDATE_DIR}/log/$(date -u +%Y%m%d-%H%M%S)-$1.log"
  (umask 077 && : >>"${LOG_FILE}")
  REASON_FILE="${UPDATE_DIR}/reason"
  rm -f "${REASON_FILE}"
  find "${UPDATE_DIR}/log" -name '*.log' | sort | head -n "-${LOGS_KEPT}" | xargs -r rm -f
}

failure_reason() {
  if [[ "${INTERRUPTED}" -eq 1 ]]; then
    printf '%s' "${INTERRUPTED_REASON}"
  elif [[ -s "${REASON_FILE}" ]]; then
    head -n 1 "${REASON_FILE}"
  elif [[ "${DISK_FULL}" -eq 1 ]] || ! head -c 65536 /dev/zero >"${REASON_FILE}"; then
    printf 'no space left in %s' "${INSTALL_DIR}"
  else
    printf 'the installer stopped unexpectedly'
  fi 2>/dev/null
  rm -f "${REASON_FILE}"
}

# -- steps ---------------------------------------------------------------------------

# run_child FUNCTION: FUNCTION in a shell and process group of its own, into
# STEP_STATUS. Ctrl-C reaches only the installer, which then ends the group; and when
# the installer itself is killed, the next one finds the group in update/step and ends
# it. Never call this in a condition: that would turn errexit off inside FUNCTION.
run_child() {
  rm -f "${REASON_FILE}"
  set -m
  (
    STEP_SHELL="${BASHPID}"
    # Before it gives up the lock: without this record nobody could end the step of an
    # installer that was killed.
    printf '%s %s\n' "${STEP_SHELL}" "$(process_start "${STEP_SHELL}")" >"${UPDATE_DIR}/step" || exit "${NO_RECORD}"
    exec 9>&-
    "$1"
  ) </dev/null >>"${LOG_FILE}" 2>&1 &
  STEP_PID=$!
  set +m
  # A signal ends wait early.
  while :; do
    STEP_STATUS=0
    wait "${STEP_PID}" 2>/dev/null || STEP_STATUS=$?
    kill -0 "${STEP_PID}" 2>/dev/null || break
  done
  if [[ "${STEP_STATUS}" -eq "${NO_RECORD}" ]]; then DISK_FULL=1; fi
  STEP_PID=""
  rm -f "${UPDATE_DIR}/step"
}

run_step() { # run_step NAME FUNCTION, result in STEP_STATUS
  note_step "$1" started || return 0
  run_child "$2"
  [[ "${STEP_STATUS}" -ne 0 ]] || note_step "$1" "done" || return 0
}

# note_step NAME started|done: a step that cannot be noted, on a full disk, has failed.
note_step() {
  journal_step "$1" "$2" 2>/dev/null && return 0
  STEP_STATUS=1 DISK_FULL=1
  return 1
}

process_start() { # start time of a process, which tells a reused PID apart
  { sed 's/.*) //' "/proc/$1/stat" | cut -d' ' -f20; } 2>/dev/null || true
}

end_group() { # end_group PID: end a process group, by force after 15 seconds
  local deadline=$(($(uptime_s) + 15))
  kill -TERM -- "-$1" 2>/dev/null || return 0
  while kill -0 -- "-$1" 2>/dev/null; do
    if (($(uptime_s) >= deadline)); then
      kill -KILL -- "-$1" 2>/dev/null || true
      deadline=$(($(uptime_s) + 15))
    fi
    sleep 0.2
  done
}

# The step of an installer that was killed goes on without it: end it first. Files it
# was about to rename (replace_file) stay behind.
end_orphaned_step() {
  local pid="" start=""
  find "${INSTALL_DIR}/" -maxdepth 3 -type f -name '*.new.[0-9]*' -delete
  rm -f "${RUNNER_UNIT}".new.[0-9]*
  [[ -f "${UPDATE_DIR}/step" ]] || return 0
  read -r pid start <"${UPDATE_DIR}/step" || true
  if [[ "${pid}" =~ ^[0-9]+$ && -n "${start}" && "$(process_start "${pid}")" == "${start}" ]]; then
    info "Ending the step the interrupted installer left behind"
    end_group "${pid}"
  fi
  rm -f "${UPDATE_DIR}/step"
}

on_step_signal() {
  trap '' INT TERM # what follows is quick, and half of it helps nobody
  INTERRUPTED=1
  [[ -z "${STEP_PID}" ]] || end_group "${STEP_PID}"
}

# A closed terminal must not end an update half-way; Ctrl-C and SIGTERM end the
# running step, which then counts as failed.
handle_step_signals() {
  trap '' HUP PIPE
  trap on_step_signal INT TERM
}

# -- when the installer dies -------------------------------------------------------------

# start_guard: a second installer that waits for the lock. It gets it when this one is
# done, and finds nothing to do, or when it was killed, and cleans up at once. It is a unit
# of systemd: whatever ends the whole session of this installer leaves it alone, and it
# starts again when it fails or is killed itself and after a crash of the host.
start_guard() {
  local dir="${RELEASES_DIR}/${JOURNAL[to]}"
  if ! has_systemd || ! start_resume_unit "${dir}"; then
    setsid bash "${dir}/install.sh" resume --guard --dir "${INSTALL_DIR}" --release "${dir}" \
      9>&- 3>&- </dev/null >/dev/null 2>&1 &
    GUARD_PID=$!
  fi
}

start_resume_unit() { # start_resume_unit RELEASE_DIR
  local name
  # Where the commands find Docker and the network; the unit has no environment of its own.
  for name in PATH HOME "${!DOCKER_@}" "${!OPENCURIA_@}" "${!PIP_@}" {http,https,all,no}_proxy {HTTP,HTTPS,ALL,NO}_PROXY; do
    [[ "${!name:-}" == *$'\n'* ]] || declare -p "${name}" 2>/dev/null || true
  done | sed -n 's/^declare -x //p' | replace_file "${UPDATE_DIR}/environment" 600 # a proxy may have a password
  cat >"${RESUME_UNIT}" <<EOF
# Written by install.sh for the time of an update and removed at its end.
[Unit]
Description=OpenCuria: finish or take back an interrupted update
After=docker.service network-online.target
Wants=network-online.target
ConditionPathExists=${JOURNAL_FILE}
CollectMode=inactive-or-failed
StartLimitIntervalSec=600
StartLimitBurst=10

[Service]
EnvironmentFile=-${UPDATE_DIR}/environment
ExecStart=/bin/bash $1/install.sh resume --guard --dir ${INSTALL_DIR} --release $1
Restart=on-failure
RestartSec=1

[Install]
WantedBy=multi-user.target
EOF
  systemctl enable --quiet "${RESUME_UNIT##*/}" >/dev/null 2>&1 ||
    warn "Could not enable ${RESUME_UNIT##*/}: after a crash of this host run the installer again."
  flush "${RESUME_UNIT}" "${RESUME_UNIT%/*}" "${RESUME_UNIT%/*}/multi-user.target.wants"
  systemctl reset-failed "${RESUME_UNIT##*/}" >/dev/null 2>&1 || true # also what counts for the limit
  systemctl restart --no-block "${RESUME_UNIT##*/}" >/dev/null 2>&1
}

stop_guard() {
  [[ -n "${GUARD_PID}" ]] || return 0
  kill -KILL -- "-${GUARD_PID}" 2>/dev/null || true
  wait "${GUARD_PID}" 2>/dev/null || true
  GUARD_PID=""
}

remove_resume_unit() {
  local now=--now
  [[ -e "${RESUME_UNIT}" ]] || return 0
  [[ "${GUARD}" -eq 0 ]] || now="" # this is its own process
  systemctl disable --quiet ${now} "${RESUME_UNIT##*/}" >/dev/null 2>&1 || true
  rm -f "${RESUME_UNIT}"
  systemctl daemon-reload >/dev/null 2>&1 || true
}

wait_for_installer() { # the guard: until the installer that started it is gone
  exec 9>>"${INSTALL_DIR}/update/lock"
  trap 'exit 0' INT TERM # that one is done
  until flock 9; do sleep 1; done 2>/dev/null
  trap on_interrupt INT TERM
  take_lock resume
}
