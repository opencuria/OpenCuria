# Sourced by test-install.sh: the runner's versions side by side, its switch and the way
# back, on a host of its own and next to a control plane.
# shellcheck shell=bash

CONTROL=/var/lib/opencuria-runner/control

# A runner of version 1.43 on a host of its own.
install_runner() { saved runner make_runner; }
make_runner() {
  run runner --url https://cp.example.com --token abcdefghijklmnop1234 -y
  [[ "${STATUS}" -eq 0 ]] || fail "fixture: runner install failed"
}

new_control_plane() { # new_control_plane VERSION: what the runner may become
  echo "$1" >"${FAKE}/control_plane"
}

runner_update_state() { # runner_update_state KEY: what the runner tells its control plane
  sed -n "s/.*\"$1\": \"\([^\"]*\)\".*/\1/p" "${CONTROL}/update.json" 2>/dev/null
}

expect_runner_update_state() { # expect_runner_update_state STATE TARGET [REASON]
  [[ "$(runner_update_state state) $(runner_update_state target)" == "$1 $2" ]] ||
    fail "the update is $(runner_update_state state) $(runner_update_state target), expected $1 $2"
  [[ -z "${3:-}" || "$(runner_update_state reason)" == *"$3"* ]] ||
    fail "the reason is \"$(runner_update_state reason)\", expected \"$3\""
  ! grep -q '/opt/\|/var/' "${CONTROL}/update.json" || fail "the state names paths of this host"
}

# expect_runner VERSION: exactly this version runs, complete, and nothing else is left.
expect_runner() {
  local name dir
  name="$(readlink /opt/opencuria/runner)"
  dir="/opt/opencuria/${name}"
  [[ "$(cat "${dir}/VERSION")" == "$1" ]] || fail "the runner is ${name:-missing}, expected $1"
  [[ "${1}" == unversioned || -f "${dir}/.ready" ]] || fail "${dir} is not complete"
  grep -qx "WorkingDirectory=${dir}" /etc/systemd/system/opencuria-runner.service ||
    fail "the unit names $(grep ^WorkingDirectory /etc/systemd/system/opencuria-runner.service)"
  [[ "$(grep '^runner starts' "${FAKE}/calls" /dev/null | tail -n 1)" == *"${dir}" ||
    "$(grep -c '^runner starts' "${FAKE}/calls")" -eq 0 ]] || fail "another version was started last"
  [[ "$(stat -c %a "${dir}/.env")" == 600 ]] || fail "others can read ${dir}/.env"
  expect_no_path /etc/systemd/system/opencuria-update-resume.service
  expect_only_active_runner
}

expect_only_active_runner() {
  expect_count /opt/opencuria/runners 1
  expect_path /opt/opencuria/runner/.env
  [[ "$(cat "${FAKE}/systemd/opencuria-runner")" == active ]] || fail "the runner does not run"
  expect_path "${FAKE}/systemd/opencuria-runner.enabled"
  expect_no_path "${CONTROL}/drain"
  expect_no_path /opt/opencuria/update/runner
  expect_no_path /opt/opencuria/update/journal.json
  expect_no_path /opt/opencuria/runner.next
  expect_no_path /opt/opencuria/runner.new
  expect_no_path /opt/opencuria/runner.old
}

runner_starts() { grep -c '^runner starts' "${FAKE}/calls" || true; } # since the fixture

# fail_runner HOW [VERSION...]: these versions (default: 1.44) do not work.
fail_runner() { printf '%s %s\n' "${*:2}" "$1" | sed 's/^ /1.44 /' >"${FAKE}/fail/runner"; }

# runner_update VERSION [TARGET]: what src/services/self_update.py starts, with the release
# that it checked and put below releases/; it is a stop on the way to TARGET.
runner_update() {
  local dir="/opt/opencuria/releases/$1"
  if [[ ! -d "${dir}" ]]; then
    mkdir -p "${dir}"
    tar -xzf "${RELEASES}/v$1/opencuria-$1.tar.gz" -C "${dir}" --strip-components=1
    cp "${RELEASES}/v$1"/release.json{,.sig} "${dir}/"
  fi
  mkdir -p "${CONTROL}"
  printf '{"schema": 1, "target": "%s", "from": "1.43", "state": "preparing", "reason": null, "at": "2026-01-01T00:00:00Z"}\n' \
    "${2:-$1}" >"${CONTROL}/update.json"
  OPENCURIA_NEXT_HOP="${2:-}" run runner-update --yes --dir /opt/opencuria --release "${dir}"
}

# -- layout ---------------------------------------------------------------------------

test_runner_versions_lie_side_by_side() {
  install_runner
  expect_runner 1.43
  [[ "$(readlink /opt/opencuria/runner)" == runners/1.43 ]] || fail "the link is $(readlink /opt/opencuria/runner)"
  expect_path /opt/opencuria/runner/release-keys/test.pem
  expect_no_path "${CONTROL}/update.json"
  echo "RUNNER_LOG_LEVEL=DEBUG" >>/opt/opencuria/runner/.env
  new_control_plane 1.44
  pointer main 1.46
  run update
  expect_status 0
  expect_out "The control plane at https://cp.example.com runs 1.44: the runner gets the same version"
  expect_runner 1.44
  expect_runner_update_state "done" 1.44
  [[ "$(runner_starts)" -eq 1 ]] || fail "the runner started $(runner_starts) times"
  [[ "$(env_of /opt/opencuria/runner/.env RUNNER_LOG_LEVEL)" == DEBUG ]] || fail "a setting is lost"
  [[ "$(env_of /opt/opencuria/runner/.env RUNNER_API_TOKEN)" == abcdefghijklmnop1234 ]] || fail "the token is lost"
  expect_not_called "apt-get" # the packages are there
  grep -q '"release": "1.44", "previous": "1.43"' /opt/opencuria/active.json || fail "active.json is wrong"
}

test_runner_on_the_same_version_is_not_restarted() {
  install_runner
  run update
  expect_status 0
  expect_out "The runner already runs OpenCuria 1.43 and is connected"
  [[ "$(runner_starts)" -eq 0 ]] || fail "it was restarted for nothing"
  expect_runner 1.43
  # A changed .env is a reason.
  sed -i 's/^RUNNER_LOG_LEVEL=.*/RUNNER_LOG_LEVEL=DEBUG/' /opt/opencuria/runner/.env
  touch -d '+5 seconds' /opt/opencuria/runner/.env
  run update
  expect_status 0
  [[ "$(runner_starts)" -eq 1 ]] || fail "the changed settings were not applied"
}

test_new_token_that_fails_gives_the_old_one_back() {
  install_runner
  fail_runner "refused" 1.43
  run runner --url https://cp.example.com --token zyxwvutsrqponmlk4321 -y
  expect_status 1
  [[ "$(env_of /opt/opencuria/runner/.env RUNNER_API_TOKEN)" == abcdefghijklmnop1234 ]] ||
    fail "the token that worked is lost"
  rm "${FAKE}/fail/runner"
  run runner --url https://cp.example.com --token zyxwvutsrqponmlk4321 -y
  expect_status 0
  [[ "$(env_of /opt/opencuria/runner/.env RUNNER_API_TOKEN)" == zyxwvutsrqponmlk4321 ]] || fail "no new token"
  expect_runner 1.43
}

test_damaged_runner_is_rebuilt_beside_the_running_one() {
  install_runner
  rm /opt/opencuria/runner/.venv/bin/python
  run update
  expect_status 0
  [[ "$(readlink /opt/opencuria/runner)" == runners/1.43.b ]] || fail "the link is $(readlink /opt/opencuria/runner)"
  expect_runner 1.43
  run update
  expect_status 0
  expect_out "The runner already runs OpenCuria 1.43"
  new_control_plane 1.44
  run update
  expect_status 0
  expect_runner 1.44
}

# LEGACY(runner-directory)
old_runner() { # a runner as the installer from before releases left it
  install_runner
  rm -rf /opt/opencuria/{releases,active.json,update,runner} "${CONTROL}"
  mv /opt/opencuria/runners/1.43 /opt/opencuria/runner
  rm -rf /opt/opencuria/{runners,runner/{.ready,VERSION,release-keys}}
  sed -i 's|/opt/opencuria/runners/1.43|/opt/opencuria/runner|' /etc/systemd/system/opencuria-runner.service
  echo "RUNNER_LOG_LEVEL=DEBUG" >>/opt/opencuria/runner/.env
  cp /etc/systemd/system/opencuria-runner.service /root/old.service
}

test_runner_directory_from_before_releases_moves() { # LEGACY(runner-directory)
  old_runner
  mkdir -p /var/lib/opencuria-runner && touch /var/lib/opencuria-runner/journal.sqlite3
  run update
  expect_status 0
  expect_out "running agent commands end"
  expect_runner 1.43
  [[ "$(env_of /opt/opencuria/runner/.env RUNNER_LOG_LEVEL)" == DEBUG ]] || fail "a setting is lost"
  expect_path /var/lib/opencuria-runner/journal.sqlite3
}

test_runner_directory_from_before_releases_comes_back() { # LEGACY(runner-directory)
  old_runner
  new_control_plane 1.44
  fail_runner silent
  run update
  expect_status 1
  expect_out "The installed version keeps running; the update was taken back."
  cmp -s /root/old.service /etc/systemd/system/opencuria-runner.service || fail "the unit is not the one before"
  [[ "$(readlink /opt/opencuria/runner)" == runners/unversioned ]] || fail "the link is $(readlink /opt/opencuria/runner)"
  [[ "$(grep '^runner starts' "${FAKE}/calls" | tail -n 1)" == "runner starts /opt/opencuria/runner" ]] ||
    fail "the old runner was not started"
  expect_only_active_runner
  rm "${FAKE}/fail/runner"
  run update
  expect_status 0
  expect_runner 1.44
}

test_data_inside_the_runner_directory_stops_the_update() {
  install_runner
  new_control_plane 1.44
  echo "RUNNER_STATE_DIR=/opt/opencuria/runner/state" >>/opt/opencuria/runner/.env
  run update
  expect_status 1
  expect_out "RUNNER_STATE_DIR in /opt/opencuria/runner/.env names a place inside the runner's own directory"
  [[ "$(runner_starts)" -eq 0 ]] || fail "the runner was touched"
}

test_runner_link_is_restored() {
  install_runner
  rm /opt/opencuria/runner
  run update
  expect_status 0
  expect_out "Restored /opt/opencuria/runner after an interrupted update"
  expect_runner 1.43
}

# -- which version ----------------------------------------------------------------------

test_runner_is_never_newer_than_its_control_plane() {
  install_runner
  pointer main 1.44
  run update --version 1.44
  expect_status 1
  expect_out "A runner is never newer than its control plane: the control plane at https://cp.example.com runs 1.43, this is 1.44."
  : >"${FAKE}/control_plane"
  run update
  expect_status 1
  expect_out "the control plane at https://cp.example.com is older than the first release"
  expect_runner 1.43
  [[ "$(runner_starts)" -eq 0 ]] || fail "the runner was touched"
  # A build without a version belongs to a developer.
  echo 0.0-local >"${FAKE}/control_plane"
  run update
  expect_status 0
  expect_runner 1.44
}

test_runner_older_than_its_control_plane_is_fine() {
  install_runner
  new_control_plane 1.46
  run update --version 1.44
  expect_status 0
  expect_runner 1.44
}

test_runner_of_another_control_plane_keeps_its_version() {
  install_full
  pointer main 1.44
  sed -i 's|^RUNNER_BACKEND_URL=.*|RUNNER_BACKEND_URL=https://cp.example.com|' /opt/opencuria/runner/.env
  run update
  expect_status 0
  expect_out "The runner on this host keeps its version: the control plane at https://cp.example.com runs 1.43"
  expect_serving 1.44
  expect_runner 1.43
}

test_runner_passes_through_a_stop() {
  install_runner
  new_control_plane 1.46
  pointer main 1.46 '["1.44"]'
  runner_update 1.44
  expect_status 0
  expect_runner 1.44
  runner_update 1.45 1.46
  expect_status 0
  expect_out "Going on to the next release"
  expect_runner 1.46
  expect_runner_update_state "done" 1.46
}

# An update that is not over does not say so at a stop, and one that fails there failed as
# a whole: the control plane does not begin it again and again.
test_runner_that_stays_at_a_stop() {
  install_runner
  new_control_plane 1.46
  pointer main 1.46
  fail_runner silent
  runner_update 1.44 1.46
  expect_status 1
  expect_runner 1.43
  expect_runner_update_state failed 1.46 "OpenCuria 1.44 did not reach its control plane"
  rm "${FAKE}/fail/runner"
  new_control_plane 1.99 # nobody can download it
  pointer main 1.99
  runner_update 1.44 1.99
  expect_status 1
  expect_out "Could not download OpenCuria 1.99"
  expect_runner 1.44
  expect_runner_update_state switching 1.99
}

test_runner_is_not_downgraded() {
  install_runner
  new_control_plane 1.45
  run update
  expect_runner 1.45
  runner_update 1.44
  expect_status 1
  expect_out "OpenCuria 1.45 is installed, newer than 1.44. Downgrades are not supported; nothing was changed."
  expect_runner 1.45
  expect_runner_update_state failed 1.44 "Downgrades are not supported"
}

# What this host sets for the installer also goes for the runner's own update.
test_runner_learns_where_releases_come_from() {
  local pointers=https://mirror.example.com/pointers
  install_runner
  new_control_plane 1.44
  OPENCURIA_RELEASE_POINTERS="${pointers}" run update
  expect_status 0
  expect_called "${pointers}/main.json"
  [[ "$(env_of /opt/opencuria/runner/.env OPENCURIA_RELEASE_POINTERS)" == "${pointers}" ]] || fail "it is not noted"
  ! grep -q OPENCURIA_RELEASE_FILES /opt/opencuria/runner/.env || fail "nobody set another address for the files"
}

# -- the switch and the way back ------------------------------------------------------------

test_runner_update_waits_for_image_builds() {
  install_runner
  new_control_plane 1.44
  echo 4 >"${FAKE}/builds"
  run update
  expect_status 0
  expect_out "Waiting until the running image builds and captures are done (4)"
  expect_runner 1.44
  touch "${FAKE}/builds_stay"
  echo 4 >"${FAKE}/builds"
  : >"${FAKE}/calls"
  new_control_plane 1.45
  run update
  expect_status 1
  expect_out "Image builds or captures are still running after"
  expect_runner 1.44
  [[ "$(runner_starts)" -eq 0 ]] || fail "a build was interrupted"
  expect_runner_update_state failed 1.45 "try again later"
}

test_runner_that_never_connects_goes_back() {
  local how
  for how in silent crashing short-lived; do
    reset_host
    install_runner
    new_control_plane 1.44
    fail_runner "${how}"
    run update
    expect_status 1
    expect_out "OpenCuria 1.43 keeps running; the update was taken back."
    expect_runner 1.43
    expect_runner_update_state failed 1.44
    [[ "$(runner_starts)" -eq 2 ]] || fail "${how}: $(runner_starts) starts, expected 1.44 and 1.43"
    grep -q '"result": "rolled-back"' /opt/opencuria/update/last.json || fail "last.json is wrong"
  done
  expect_out "stops again and again after its start"
  rm "${FAKE}/fail/runner"
  run update
  expect_status 0
  expect_runner 1.44
  expect_runner_update_state "done" 1.44
}

test_runner_that_does_not_start_is_never_switched_to() {
  install_runner
  new_control_plane 1.44
  # shellcheck disable=SC2016
  replace_command python3 <<'EOF'
[[ "$1" == -m ]] || { echo 1; exit 0; }
mkdir -p "$3/bin"
printf '#!/bin/sh\ncase "$*" in *--help) echo "ImportError: libvirt"; exit 1 ;; esac\n' >"$3/bin/python"
chmod +x "$3/bin/python"
EOF
  printf '#!/bin/sh\ncase "$*" in *pip*) exit 1 ;; esac\n' >/opt/opencuria/runner/.venv/bin/python
  run update
  expect_status 1
  expect_out "The new runner does not start on this host"
  expect_runner 1.43
  [[ "$(runner_starts)" -eq 0 ]] || fail "the runner was touched"
  expect_runner_update_state failed 1.44 "does not start on this host (see the log of the update on the runner's host)"
}

test_neither_runner_connects() {
  install_runner
  new_control_plane 1.44
  fail_runner "refused" all
  run update
  expect_status 1
  expect_out "It was taken back, but the previous runner does not connect either."
  expect_runner_update_state failed 1.44 "The previous runner does not reach its control plane either"
  [[ "$(readlink /opt/opencuria/runner)" == runners/1.43 ]] || fail "the link is $(readlink /opt/opencuria/runner)"
  rm "${FAKE}/fail/runner"
  run update
  expect_status 0
  expect_runner 1.44
}

test_failing_runner_beside_a_new_control_plane() {
  install_full
  pointer main 1.44
  fail_runner silent
  watch_outages
  run update
  expect_status 4
  expect_out "OpenCuria 1.44 serves, but not everything worked: runner: OpenCuria 1.44 did not reach its control plane"
  expect_serving 1.44
  expect_runner 1.43
  expect_no_outage
  expect_runner_update_state failed 1.44
  rm "${FAKE}/fail/runner"
  run update
  expect_status 0
  expect_runner 1.44
  expect_runner_update_state "done" 1.44
}

test_failed_control_plane_leaves_the_runner_alone() {
  install_full
  pointer main 1.44
  breaks unhealthy 1.44
  run update
  expect_status 1
  expect_serving 1.43
  expect_runner 1.43
  [[ "$(runner_starts)" -eq 0 ]] || fail "the runner was touched"
  expect_no_path "${CONTROL}/update.json"
}

test_runner_update_without_room() {
  install_runner
  new_control_plane 1.44
  echo 900 >"${FAKE}/free_mb"
  run update
  expect_status 1
  expect_out "Not enough disk space in /opt/opencuria: 900 MB are free, the update needs 1200 MB. Nothing was changed."
  expect_runner 1.43
  expect_runner_update_state failed 1.44 "Not enough disk space in [path]"
  # Something else fills the disk while the version is built.
  rm "${FAKE}/free_mb"
  # shellcheck disable=SC2016
  replace_command python3 <<'EOF'
[[ "$1" == -m ]] || { echo 1; exit 0; }
mkdir -p "$3/bin"
printf '#!/bin/sh\necho 0 >"${FAKE}/free_mb"\nexit 1\n' >"$3/bin/python"
chmod +x "$3/bin/python"
EOF
  printf '#!/bin/sh\nexit 1\n' >/opt/opencuria/runner/.venv/bin/python
  run update
  expect_status 1
  expect_runner 1.43
  expect_runner_update_state failed 1.44 "Installing the runner's Python packages failed: the disk is full."
}

# -- crashes ---------------------------------------------------------------------------

# runner_crash_tests: one line per crash, "test_runner_killed LAYOUT journal|call MOMENT",
# MOMENT as the stubs of sync and systemctl read it.
runner_crash_tests() {
  local signal step state layout
  for signal in SIGKILL POWER; do
    for step in prepare runner cleanup; do
      for state in started "done"; do printf "test_runner_killed alone journal ${signal} ${step} ${state} after\n"; done
    done
    printf "test_runner_killed alone journal ${signal} closed done after\n"
    # In the middle of replacing a file.
    [[ "${signal}" != POWER ]] ||
      printf "test_runner_killed alone journal POWER write %s before\n" opencuria-runner.service .env
    for layout in alone directory full; do
      printf "test_runner_killed ${layout} call ${signal} %s\n" "before daemon-reload" \
        "after daemon-reload" "before restart --no-block opencuria-runner" \
        "after restart --no-block opencuria-runner" "before show -p MainPID --value opencuria-runner" \
        "before show -p NRestarts --value opencuria-runner"
    done
    # In the middle of the way back.
    for state in before after; do
      printf "test_runner_killed failing call ${signal} %s restart --no-block opencuria-runner\n" "${state}"
    done
  done
}

# test_runner_killed LAYOUT journal|call MOMENT...
test_runner_killed() {
  local layout="$1" crashed
  case "${layout}" in
    alone | failing) install_runner ;;
    directory) old_runner ;; # LEGACY(runner-directory)
    full) install_full; pointer main 1.44; add_control_dir ;;
  esac
  : >"${FAKE}/calls"
  new_control_plane 1.44
  [[ "${layout}" != failing ]] || fail_runner silent
  if [[ "$2" == journal ]]; then
    printf '%s\n' "${*:3}" >"${FAKE}/kill_journal"
  else
    printf '%s\n' "${*:3}" >"${FAKE}/kill_systemctl"
    # The first restart is that of the new version, the second one the way back.
    [[ "${layout}" != failing ]] || echo 1 >"${FAKE}/kill_systemctl_later"
  fi
  run update
  [[ "$3" != POWER ]] || boot
  wait_for_installers
  crashed="${OUT}"
  rm -rf "${INSTALL_TMP}"/opencuria-install.*
  expect_no_path "${FAKE}/kill_journal"
  expect_no_path "${FAKE}/kill_systemctl"
  # One complete version runs without anybody's help, and its state is no promise. Before
  # the end of "prepare" nothing changed yet and only the next run cleans up; the runner
  # itself tells that such an update failed (src/services/self_update.py).
  [[ -x "/opt/opencuria/runner/.venv/bin/python" ]] || fail "the runner is not complete"
  if [[ "$*" == *" prepare "* ]]; then
    [[ "$(readlink /opt/opencuria/runner)" == runners/1.43 && "$(runner_starts)" -le 1 ]] || fail "the runner was touched"
  else
    expect_only_active_runner
    [[ "$(runner_update_state state)" =~ ^(done|failed|)$ ]] || fail "the update is $(runner_update_state state) forever"
    [[ "$(runner_update_state state)" != failed || "$(runner_update_state reason)" =~ ^[A-Z] ]] || fail "the reason is not a sentence"
  fi
  rm -f "${FAKE}/fail/runner"
  run update
  OUT="${crashed}"$'\n== next run\n'"${OUT}"
  expect_status 0
  expect_runner 1.44
  [[ -z "$(find /opt/opencuria "${CONTROL}" /etc/systemd/system -name '*.new.*' -o -name '*.partial')" ]] || fail "half a file is left"
}

add_control_dir() { mkdir -p "${CONTROL}"; }

# It is connected when the installer comes back after the power loss, but not for long.
test_a_short_lived_runner_does_not_pass_after_a_power_loss() {
  install_runner
  new_control_plane 1.44
  fail_runner short-lived
  echo "POWER after restart --no-block opencuria-runner" >"${FAKE}/kill_systemctl"
  run update
  expect_no_path "${FAKE}/kill_systemctl"
  boot
  wait_for_installers
  expect_out "The runner already runs OpenCuria 1.44 and is connected"
  expect_runner 1.43
  expect_only_active_runner
  expect_runner_update_state failed 1.44 "stops again and again after its start"
}

# -- the update that a runner starts by itself ---------------------------------------------------

test_runner_updates_itself() {
  install_runner
  new_control_plane 1.44
  runner_update 1.44
  expect_status 0
  expect_runner 1.44
  expect_command /opt/opencuria/releases/1.44
  expect_runner_update_state "done" 1.44
  runner_update 1.44
  expect_status 0
  [[ "$(runner_starts)" -eq 1 ]] || fail "a second call restarted the runner"
  expect_runner_update_state "done" 1.44
}

test_runner_next_to_a_control_plane_updates_itself() {
  install_full
  pointer main 1.44
  fail_runner silent
  run update
  expect_status 4
  rm "${FAKE}/fail/runner"
  : >"${FAKE}/calls"
  runner_update 1.44
  expect_status 0
  expect_runner 1.44
  expect_serving 1.44
  expect_not_called "docker compose"
  expect_runner_update_state "done" 1.44
}

test_runner_update_newer_than_the_control_plane_is_refused() {
  install_full
  runner_update 1.44
  expect_status 1
  expect_out "A runner is never newer than its control plane"
  expect_runner 1.43
  expect_serving 1.43
  expect_runner_update_state failed 1.44 "never newer"
}

# systemd starts an installer that was killed again (src/services/self_update.py).
test_killed_runner_update_starts_again() {
  install_runner
  new_control_plane 1.44
  # Taking the failed version back goes on, but it is not tried once more.
  fail_runner silent
  echo "SIGKILL before restart --no-block opencuria-runner" >"${FAKE}/kill_systemctl"
  echo 1 >"${FAKE}/kill_systemctl_later"
  runner_update 1.44
  wait_for_installers
  expect_no_path "${FAKE}/kill_systemctl"
  echo 1 >"${FAKE}/updater_restarts"
  : >"${FAKE}/calls"
  runner_update 1.44
  expect_status 1
  expect_out "OpenCuria 1.44 did not reach its control plane"
  expect_not_called "runner starts /opt/opencuria/runners/1.44"
  expect_runner 1.43
  expect_runner_update_state failed 1.44 "did not reach its control plane"
  # The next call of the control plane is a first start again. One that was only cut
  # off goes on.
  rm "${FAKE}/fail/runner" "${FAKE}/updater_restarts"
  echo "SIGKILL runner started after" >"${FAKE}/kill_journal"
  runner_update 1.44
  wait_for_installers
  expect_no_path "${FAKE}/kill_journal"
  expect_runner 1.43
  echo 1 >"${FAKE}/updater_restarts"
  runner_update 1.44
  expect_status 0
  expect_runner 1.44
  expect_runner_update_state "done" 1.44
}

# It died beyond the stop that the unit names; the guard brought that version to its end.
test_killed_runner_update_goes_on_from_a_later_stop() {
  install_runner
  new_control_plane 1.46
  pointer main 1.46 '["1.45"]'
  echo "SIGKILL before restart --no-block opencuria-runner" >"${FAKE}/kill_systemctl"
  echo 1 >"${FAKE}/kill_systemctl_later"
  runner_update 1.44 1.46
  wait_for_installers
  expect_no_path "${FAKE}/kill_systemctl"
  expect_runner 1.45
  expect_runner_update_state switching 1.46
  echo 1 >"${FAKE}/updater_restarts"
  runner_update 1.44 1.46
  expect_status 0
  expect_out "Going on to the next release"
  expect_runner 1.46
  expect_runner_update_state "done" 1.46
}

test_two_runner_updates_at_once() {
  install_runner
  new_control_plane 1.44
  exec 8>>/opt/opencuria/update/lock
  flock 8
  # The lock names a process that holds it at descriptor 9, as an installer does.
  (exec 9>&8 8>&- && sleep 1000) &
  local holder="$!"
  echo "${holder} update 2026-01-01T00:00:00Z" >/opt/opencuria/update/lock
  exec 8>&-
  runner_update 1.44
  expect_status 75
  expect_out "Another installer is running on this host"
  expect_runner_update_state failed 1.44 "Another installer is running"
  kill "${holder}"
  runner_update 1.44
  expect_status 0
  expect_runner 1.44
}

test_runner_status_tells_version_and_update() {
  install_runner
  new_control_plane 1.44
  run update
  run status
  expect_status 0
  expect_out "Runner runs    OpenCuria 1.44, connected"
  expect_out "Runner update  to OpenCuria 1.44 at"
}

test_uninstall_removes_every_runner_version() {
  install_runner
  mkdir -p /opt/opencuria/runners/1.42 /opt/opencuria/runners/1.44/.venv /opt/opencuria/runtimes
  touch "${FAKE}/manual_runner" /etc/systemd/system/opencuria-runner.service.new.77
  mkdir -p "${FAKE}"/{libvirt/filters,nft}
  touch "${FAKE}"/libvirt/filters/{opencuria-workspace,mine} "${FAKE}/nft/inet "{opencuria_guest_input,mine}
  rm /opt/opencuria/runner
  add_workspace 3333 running
  run uninstall --yes
  expect_status 0
  [[ "$(ls "${FAKE}/libvirt/filters" "${FAKE}/nft" | grep -c .)" -eq 4 ]] ||
    fail "left: $(ls "${FAKE}/libvirt/filters" "${FAKE}/nft")"
  expect_called "pkill -TERM"
  expect_no_path /opt/opencuria/runners
  expect_no_path /opt/opencuria/releases
  expect_no_path /etc/systemd/system/opencuria-runner.service
  expect_no_path /etc/systemd/system/opencuria-runner.service.new.77
  expect_no_path /var/lib/opencuria-runner
  expect_path /opt/opencuria/runtimes
}
