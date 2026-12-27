# Sourced by test-install.sh: the installer is killed, or the host loses power, before and
# after every entry of the journal and at random moments. Then exactly one complete
# version serves, the old or the new one, and the next run reaches the new one.
# shellcheck shell=bash

CRASH_STEPS=(prepare backup migrate start worker switch retire infra cleanup)
CRASH_LAYOUTS=(server unversioned apply fresh redis gateway)

# crash_tests: one line per crash, "test_killed LAYOUT MOMENT", MOMENT as the stubs of
# sync and docker read it. SEED chooses the random ones.
crash_tests() {
  local step state when i signal layout
  for step in "${CRASH_STEPS[@]}"; do
    for state in started "done"; do
      for when in before after; do
        printf 'test_killed server journal SIGKILL %s %s %s\n' "${step}" "${state}" "${when}"
      done
    done
    printf 'test_killed server journal POWER %s started after\n' "${step}"
    printf 'test_killed server journal POWER %s done before\n' "${step}"
  done
  printf 'test_killed server journal %s closed done after\n' SIGKILL POWER
  for step in start worker switch retire infra; do
    printf 'test_killed unversioned journal %s done before\n' "SIGKILL ${step}" "POWER ${step}"
  done
  printf 'test_killed %s call migration\n' "server SIGKILL" "server POWER"
  # Docker loses the containers that it was removing.
  printf 'test_killed %s call POWER after container rm\n' server unversioned
  printf 'test_killed %s call POWER after compose up -d --no-deps %s\n' gateway gateway redis redis
  # The work waits: whoever finishes the update ends the pause.
  for layout in apply redis; do
    printf "test_killed ${layout} call SIGKILL %s\n" "manage.py execution_resume" \
      "after container exec opencuria-1-$([[ "${layout}" == apply ]] && echo 43 || echo 51)-backend-1 python manage.py execution_pause"
  done
  RANDOM="${SEED}"
  for ((i = 0; i < 40; i++)); do
    signal=SIGKILL
    ((RANDOM % 2)) || signal=POWER
    printf 'test_killed %s call %s call %s %s\n' "${CRASH_LAYOUTS[i % 6]}" "${signal}" \
      "$((RANDOM % 150 + 1))" "$( ((RANDOM % 2)) && echo before || echo after)"
  done
}

# boot: the host starts again: Docker with the containers that ran, then the unit that
# finishes an interrupted update.
boot() {
  local unit=/etc/systemd/system/opencuria-update-resume.service command
  start_fake_docker
  "${BIN}/systemctl" start docker
  fake_docker reboot
  [[ ! -f "${FAKE}/systemd/opencuria-runner.enabled" ]] || "${BIN}/systemctl" start opencuria-runner
  [[ -f "${unit}" && -f /opt/opencuria/update/journal.json ]] || return 0
  expect_path "${FAKE}/systemd/opencuria-update-resume.enabled"
  read -ra command <<<"$(sed -n 's/^ExecStart=//p' "${unit}")"
  set +e
  OUT+=$'\n== boot\n'"$(PATH="${INSTALLER_PATH}" TMPDIR="${INSTALL_TMP}" setsid -w "${command[@]}" 2>&1 </dev/null)"
  set -e
}

wait_for_installers() { # until the guard of a killed installer has cleaned up
  local deadline=$((SECONDS + 60))
  while pgrep -f 'install\.sh (resume|update|server)' >/dev/null; do
    ((SECONDS < deadline)) || { fail "an installer does not end"; return 0; }
    sleep 0.2
  done
}

# test_killed LAYOUT journal|call MOMENT...
test_killed() {
  local layout="$1" from=1.43 to=1.44 command=(update) crashed serving
  case "${layout}" in
    server) install_server ;;
    unversioned) unversioned_server; unversioned_proxy; from=unversioned ;;
    gateway) install_server; to=1.50 ;;
    redis) install_server; to=1.51 ;;
    apply) install_server; echo SMTP_HOST=mail.example.com >>/opt/opencuria/.env; to=1.43 ;;
    fresh) command=("${SERVER_ARGS[@]}"); from="" ;;
  esac
  pointer main "${to}"
  if [[ "$2" == journal ]]; then
    printf '%s\n' "${*:3}" >"${FAKE}/kill_journal"
  else
    printf '%s\n' "${*:3}" >"${FAKE}/kill_at"
  fi
  rm -f "${FAKE}/docker/count"
  [[ "${layout}" != server ]] || watch_outages
  run "${command[@]}"
  [[ "$3" != POWER ]] || boot
  wait_for_installers
  crashed="${OUT}"
  # Killed without an open journal, it leaves its download to the cleaning of /tmp.
  if [[ "$2" == call || "$4" == closed ]]; then rm -rf "${INSTALL_TMP}"/opencuria-install.*; fi
  # Something complete serves again, without anybody's help.
  serving="$(fake_docker serving)"
  [[ "${serving}" == "${from}" || "${serving}" == "${to}" ]] ||
    fail "after the crash ${serving:-nothing} serves, expected ${from:-nothing} or ${to}"
  if [[ -n "${serving}" && "${serving}" != unversioned ]]; then expect_active_worker "${serving}"; fi
  # A random moment may lie behind the end of the update, a chosen one never.
  [[ "$*" == *" call "[0-9]* ]] || expect_no_path "${FAKE}/kill_$([[ "$2" == call ]] && echo at || echo journal)"
  rm -f "${FAKE}"/kill_{at,journal}
  run "${command[@]}"
  OUT="${crashed}"$'\n== next run\n'"${OUT}"
  expect_status 0
  expect_serving "${to}"
  expect_active_worker "${to}"
  [[ "${layout}" != server ]] || expect_no_outage
  expect_no_container '^opencuria(_|-)(backend|webapp|execution|recovery|proxy)'
  expect_path /opt/opencuria/.bootstrapped
  expect_no_path "${FAKE}/docker/paused"
  [[ -z "$(compgen -G '/opt/opencuria/*/*.partial')" ]] || fail "half a file is left"
  [[ -z "$(find /opt/opencuria -name '*.new.*')" ]] || fail "half a file is left: $(find /opt/opencuria -name '*.new.*')"
}
