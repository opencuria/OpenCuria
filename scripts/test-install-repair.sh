# Sourced by test-install.sh: failures on top of failures, installations that somebody
# or something damaged, and hosts and settings out of the ordinary. Whatever happens, a
# complete version serves and the next run reaches the goal.
# shellcheck shell=bash

change_env() { # change_env LINE: as an admin edits the file
  sed -i "/^${1%%=*}=/d" /opt/opencuria/.env
  printf '%s\n' "$1" >>/opt/opencuria/.env
}

updates_to() { # updates_to VERSION: one clean run
  run update
  expect_status 0
  expect_serving "$1"
  expect_active_worker "$1"
}

# -- the infrastructure ------------------------------------------------------------------------

test_databases_and_gateway_come_back_every_time() {
  local try
  install_server
  pointer main 1.51
  breaks start "redis:7-alpine@sha256:$(digest redis)"
  for try in 1 2 3; do
    run update
    expect_status 4
    expect_out "redis keep the previous version; the next update tries again."
    expect_serving 1.51
    expect_active_worker 1.51
    expect_container opencuria_redis
  done
  rm "${FAKE}/fail/start"
  updates_to 1.51
  pointer main 1.55 # a gateway that does not serve, with the new Redis
  breaks gateway "caddy:2-alpine@sha256:$(digest caddy)"
  for try in 4 5; do
    run update
    expect_status 4
    expect_out "The gateway of this release does not start on this host; the previous one keeps running."
    expect_serving 1.55
  done
  rm "${FAKE}/fail/gateway"
  updates_to 1.55
}

# Nothing serves while the installer waits for a new container that ends again and again.
test_renewed_container_that_keeps_crashing_is_not_waited_for() {
  install_server
  pointer main 1.51
  breaks crash "redis:7-alpine@sha256:$(digest redis)"
  run update
  expect_status 4
  expect_out "redis keep the previous version; the next update tries again."
  expect_serving 1.51
  # Between the start of the new one and the return of the old one.
  [[ "$(sed '1,/up -d --no-deps redis/d; /up -d --no-deps redis/,$d' "${FAKE}/calls" | grep -c 'redis-cli ping')" -le 1 ]] ||
    fail "the installer waited for the new Redis"
  rm "${FAKE}/fail/crash"
  updates_to 1.51
  pointer main 1.55
  breaks crash "caddy:2-alpine@sha256:$(digest caddy)"
  run update
  expect_status 4
  expect_out "The gateway of this release does not start on this host; the previous one keeps running."
  expect_serving 1.55
  [[ "$(sed '1,/up -d --no-deps gateway/d; /up -d --no-deps gateway/,$d' "${FAKE}/calls" | grep -c 'cat /etc/caddy/active.release')" -le 1 ]] ||
    fail "the installer waited for the new gateway"
}

test_gateway_image_that_does_not_run_replaces_nothing() {
  install_server
  pointer main 1.50
  breaks run "caddy:2-alpine@sha256:$(digest caddy)"
  watch_outages
  run update
  expect_status 4
  expect_out "The gateway of this release does not work with its configuration (see above); the previous one keeps running."
  expect_serving 1.50
  expect_no_outage
}

test_changed_ports_reach_the_gateway() {
  install_server
  change_env WEBAPP_PORT=127.0.0.1:9090
  updates_to 1.43
  grep -qF 9090 "${FAKE}/docker/containers/opencuria_gateway" || fail "the port did not change"
  change_env BACKEND_PORT=127.0.0.1:9000
  pointer main 1.44
  updates_to 1.44
  grep -qF 9000 "${FAKE}/docker/containers/opencuria_gateway" || fail "the port did not change"
  # Docker opens this address for IPv6 alone: 127.0.0.1 does not lead there.
  change_env 'BACKEND_PORT=[::]:9001'
  updates_to 1.44
  grep -qF '[::]:9001' "${FAKE}/docker/containers/opencuria_gateway" || fail "the address did not change"
}

test_address_of_another_host_never_reaches_the_gateway() {
  install_server
  change_env BACKEND_PORT=203.0.113.7:8000
  watch_outages
  run update
  expect_status 1
  expect_out "203.0.113.7"
  expect_out "Nothing was changed."
  expect_serving 1.43
  expect_no_outage
}

test_removed_containers_of_the_infrastructure_come_back() {
  install_server
  fake_docker container rm -f opencuria_gateway opencuria_redis
  pointer main 1.44
  updates_to 1.44
  fake_docker container rm -f opencuria_gateway
  pointer main 1.45
  breaks crash-backend 1.45
  run update
  expect_status 1
  expect_out "OpenCuria 1.44 keeps running; the update was taken back."
  expect_serving 1.44
}

# Docker is restarted, for example by an upgrade of its package, while the databases change.
test_docker_that_restarts_during_a_renewal_costs_no_service() {
  local call
  install_server
  tar -cf "${WORK}/before.tar" -C / opt run/fake etc/systemd
  for call in "up -d --no-deps redis" "up -d --no-deps backend" "up -d --no-deps recovery execution"; do
    reset_host
    tar -xf "${WORK}/before.tar" -C /
    pointer main 1.51
    # The last of them belongs to the renewal.
    printf 'WAIT stop backend\nDOWN %s\n' "${call}" >"${FAKE}/kill_at"
    (
      while [[ -f "${FAKE}/docker/up" ]]; do sleep 0.02; done
      sleep 0.5
      touch "${FAKE}/docker/up"
      fake_docker reboot
    ) &
    run update
    wait_for_installers
    expect_no_path "${FAKE}/kill_at"
    wait $! || true
    expect_serving 1.51
    expect_active_worker 1.51
    updates_to 1.51
  done
}

# Compose creates the new container before it removes the old one.
test_killed_between_two_containers() {
  local moment
  install_server
  for moment in opencuria_gateway opencuria_db opencuria_redis; do
    fake_docker container stop opencuria-1-43-webapp-1 >/dev/null
    pointer main 1.56 # brings all three
    echo "SIGKILL replacing ${moment}" >"${FAKE}/kill_at"
    run update
    wait_for_installers
    expect_no_path "${FAKE}/kill_at"
    expect_serving 1.56
    updates_to 1.56
    expect_no_container '^0+_'
    [[ "$(find "${FAKE}/docker/containers" -name "*${moment}" | wc -l)" -eq 1 ]] || fail "not one ${moment}"
    # Back to the old ones for the next round.
    reset_host
    install_server
  done
}

test_killed_while_settings_are_applied() {
  local service
  for service in backend recovery execution; do
    reset_host
    install_server
    change_env SMTP_HOST=mail.example.com
    echo "SIGKILL replacing opencuria-1-43-${service}-1" >"${FAKE}/kill_at"
    run update
    wait_for_installers
    expect_no_path "${FAKE}/kill_at"
    expect_serving 1.43
    updates_to 1.43
    expect_no_container '^0+_'
  done
}

# The installer that goes on after a crash takes settings back as well.
test_killed_while_broken_settings_are_applied() {
  install_server
  change_env SMTP_SENDER=broken.example
  echo "SIGKILL replacing opencuria-1-43-recovery-1" >"${FAKE}/kill_at"
  run update
  wait_for_installers
  expect_no_path "${FAKE}/kill_at"
  expect_serving 1.43
  expect_active_worker 1.43
  grep -qF '"result": "rolled-back"' /opt/opencuria/update/last.json || fail "the settings were not taken back"
}

# -- settings ------------------------------------------------------------------------------------

# The API starts with the new settings, the worker does not.
test_settings_that_break_the_worker_are_taken_back() {
  local before
  install_server
  change_env SMTP_SENDER=good@example.com
  updates_to 1.43
  before="$(sed 's/.*"hash": "\([0-9a-f]*\)".*/\1/' "${FAKE}/docker/containers/opencuria-1-43-execution-1")"
  change_env SMTP_SENDER=broken.example
  run update
  expect_status 1
  expect_out "Failed: The worker did not start"
  expect_out "OpenCuria 1.43 keeps running as before."
  expect_serving 1.43
  expect_container opencuria-1-43-execution-1
  expect_active_worker 1.43
  [[ "$(sed 's/.*"hash": "\([0-9a-f]*\)".*/\1/' "${FAKE}/docker/containers/opencuria-1-43-execution-1")" == "${before}" ]] ||
    fail "the worker does not run with the settings from before"
  [[ "$(env_of /opt/opencuria/.env SMTP_SENDER)" == broken.example ]] || fail "the admin's change is gone"
  change_env SMTP_SENDER=better@example.com
  updates_to 1.43
}

# The API starts and answers its health check, but no request that needs Redis.
test_settings_that_break_requests_never_go_live() {
  install_server
  change_env SMTP_HOST=mail.example.com
  breaks smoke
  watch_outages
  run update
  expect_status 1
  expect_out "The API is up but answers a request to PostgreSQL and Redis with status 500."
  expect_out "OpenCuria 1.43 keeps running as before."
  expect_not_called "opencuria-1-43] up -d --no-deps backend webapp recovery"
  rm "${FAKE}/fail/smoke"
  expect_serving 1.43
  expect_no_outage
  change_env REDIS_PASSWORD=another
  run update
  expect_status 1
  expect_out "REDIS_PASSWORD in /opt/opencuria/.env is not the password that Redis runs with."
  expect_out "Nothing was changed."
  expect_serving 1.43
}

test_env_is_read_the_way_compose_reads_it() {
  install_server
  sed -i -e 's/^COMPOSE_PROFILES=.*/COMPOSE_PROFILES="proxy" # HTTPS/' -e 's/^PUBLIC_URL=\(.*\)/export PUBLIC_URL=\1   # ours/' \
    /opt/opencuria/.env
  printf 'WEBAPP_PORT = 127.0.0.1:9090 # mine\r\n' >>/opt/opencuria/.env
  updates_to 1.43
  grep -qx 'https://opencuria.example.com {' /opt/opencuria/gateway/Caddyfile || fail "the public site is gone"
  grep -qF 9090 "${FAKE}/docker/containers/opencuria_gateway" || fail "the port did not change"
  # shellcheck disable=SC2016
  change_env 'PUBLIC_URL=https://${DOMAIN}'
  watch_outages
  run update
  expect_status 1
  expect_out "PUBLIC_URL"
  expect_out "Nothing was changed."
  expect_serving 1.43
  expect_no_outage
}

test_environment_of_the_caller_does_not_reach_compose() {
  install_server
  : >"${FAKE}/calls"
  DB_NAME=other PUBLIC_URL=https://other.example DB_PASSWORD=other LIMIT=never CDPATH=/ run update
  expect_status 0
  expect_serving 1.43
  expect_not_called "opencuria-1-43-probe backend"
  pointer main 1.44
  DB_NAME=other PUBLIC_URL=https://other.example DB_PASSWORD=other LIMIT=never CDPATH=/ run update
  expect_status 0
  expect_serving 1.44
}

test_http_proxy_of_the_host_is_not_asked_for_this_host() {
  install_server
  pointer main 1.44
  http_proxy=http://proxy.corp.example:3128 https_proxy=http://proxy.corp.example:3128 run update
  expect_status 0
  expect_serving 1.44
}

test_compose_files_of_the_admin() {
  install_server
  printf 'services:\n  gateway:\n    labels:\n      mine: "1"\n' | tee /srv/mine.yml >/opt/opencuria/compose.mine.yml
  change_env COMPOSE_FILE=compose.yml:compose.public.yml:compose.https.yml:compose.mine.yml:/srv/mine.yml
  pointer main 1.50
  updates_to 1.50
  [[ "$(env_of /opt/opencuria/.env COMPOSE_FILE)" == compose.yml:compose.public.yml:compose.https.yml:compose.mine.yml:/srv/mine.yml ]] ||
    fail "the admin's files are gone: $(env_of /opt/opencuria/.env COMPOSE_FILE)"
}

# -- files somebody removed, and directories ----------------------------------------------------------

test_missing_files_of_the_serving_release() {
  local missing
  local -A installer=(
    [releases/1.43]="curl -fsSL https://opencuria.dev/install.sh | sudo bash -s --"
    [gateway/active.release]="sudo opencuria"
  )
  for missing in "${!installer[@]}"; do
    reset_host
    install_server
    rm -r "/opt/opencuria/${missing}"
    pointer main 1.44
    breaks crash-backend 1.44
    run update
    expect_status 1
    expect_out "OpenCuria 1.43 keeps running; the update was taken back."
    expect_settled 1.43
    expect_active_worker 1.43
    expect_count /opt/opencuria/backups 1
    run status
    expect_out "      ${installer["${missing}"]} update"
    rm "${FAKE}/fail/crash-backend"
    updates_to 1.44
  done
}

test_installation_in_another_directory() {
  run server --dir /srv/opencuria --domain opencuria.example.com --admin-email admin@example.com \
    --admin-password correct-horse -y
  expect_status 0
  pointer main 1.44
  # Without --dir it is found by its containers.
  run update
  expect_status 0
  expect_out "Found the installation in /srv/opencuria"
  [[ "$(cat /srv/opencuria/gateway/active.release)" == 1-44 ]] || fail "it was not updated"
  expect_command /srv/opencuria/releases/1.44
  # The command knows where it belongs, also when Docker cannot tell.
  rm "${FAKE}/docker/up"
  run_command status
  expect_status 0
  expect_out "Version        OpenCuria 1.44"
  expect_no_path /opt/opencuria/.env
}

test_installation_behind_a_link() {
  install_server
  mv /opt/opencuria /srv/disk
  ln -s /srv/disk /opt/opencuria
  touch /opt/opencuria/.env.new.4711 /opt/opencuria/gateway/Caddyfile.new.4711
  pointer main 1.44
  updates_to 1.44
  [[ -L /opt/opencuria ]] || fail "the link is gone"
  [[ -z "$(find /srv/disk -name '*.new.4711')" ]] || fail "half a file is left"
  run_command update
  expect_status 0
  expect_out "Files:     /opt/opencuria"
  expect_serving 1.44
}

# The signature covers release.json alone: half of a release would pass for a whole one.
test_killed_while_a_release_is_deleted() {
  install_server
  pointer main 1.44
  breaks migrate "ProgrammingError"
  # The host loses power when one module of the installer is gone.
  replace_command rm <<'EOF'
PATH="${PATH#*:}" # the real one
if [[ "$1" == -rf && "$*" == */releases/1.44* && -d "${*: -1}" ]]; then
  rm "${*: -1}/installer/main.sh"
  kill -KILL -1 $$
fi
exec rm "$@"
EOF
  run update
  boot
  rm -r "${BIN}/rm" "${FAKE}/fail/migrate" "${INSTALL_TMP}"/opencuria-install.*
  expect_serving 1.43
  updates_to 1.44
  expect_path /opt/opencuria/releases/1.44/installer/main.sh
  [[ -z "$(compgen -G '/opt/opencuria/releases/*.partial')" ]] || fail "half a release is left"
}

# -- moments of a crash ----------------------------------------------------------------------------------

# Killed at the very end of an update, its files for a rollback are still there; the next
# update must not go back to them.
test_old_rollback_files_are_never_used() {
  install_server
  pointer main 1.44
  echo "SIGKILL closed done after" >"${FAKE}/kill_journal"
  run update
  wait_for_installers
  rm -rf "${INSTALL_TMP}"/opencuria-install.*
  expect_no_path "${FAKE}/kill_journal"
  pointer main 1.45
  breaks pull
  run update
  expect_status 1
  [[ "$(fake_docker serving)" == 1.44 ]] || fail "$(fake_docker serving) serves, expected 1.44"
  rm "${FAKE}/fail/pull"
  updates_to 1.45
}

# Before its journal an installer that is killed leaves only its download. That of one that
# may still be working stays.
test_old_downloads_are_removed() {
  install_server
  pointer main 1.44
  mkdir -p "${INSTALL_TMP}"/opencuria-install.{killed,working,foreign}/release
  touch -d '2 days ago' "${INSTALL_TMP}"/opencuria-install.{killed,foreign}
  chown nobody "${INSTALL_TMP}/opencuria-install.foreign"
  updates_to 1.44
  expect_no_path "${INSTALL_TMP}/opencuria-install.killed"
  rmdir "${INSTALL_TMP}"/opencuria-install.{working,foreign}/release ||
    fail "the download of another one is gone"
  rmdir "${INSTALL_TMP}"/opencuria-install.{working,foreign}
}

# An installer that is killed the moment it has started a step's shell.
test_step_without_its_installer_is_found() {
  install_server
  pointer main 1.44
  replace_command sed <<EOF
if [[ "\$*" == */proc/*/stat* && -f "${FAKE}/kill_now" ]]; then
  rm "${FAKE}/kill_now"
  read -r pid _ </opt/opencuria/update/lock
  kill -KILL "\${pid}"
fi
exec "${HOST_BIN}/sed" "\$@"
EOF
  replace_command docker <<EOF
if [[ "\$1" == pull && ! -f "${FAKE}/pulling" ]]; then
  touch "${FAKE}/pulling"
  /bin/sleep 300
fi
exec "${STUBS}/docker" "\$@"
EOF
  touch "${FAKE}/kill_now"
  # Not "run", which waits until the step has closed its output.
  PATH="${INSTALLER_PATH}" TMPDIR="${INSTALL_TMP}" \
    setsid -w bash "${STARTER}" "${INSTALLER}" update </dev/null >"${FAKE}/killed" 2>&1 || true
  expect_no_path "${FAKE}/kill_now"
  # The step goes on without it: the next installer has to find and end it.
  while [[ ! -f "${FAKE}/pulling" ]]; do sleep 0.05; done
  updates_to 1.44
  expect_out "Ending the step the interrupted installer left behind"
}

# A full memory or the end of the session kills every process of the installer, while
# Redis is away and nothing serves.
test_guard_outlives_the_session_of_the_installer() {
  install_server
  pointer main 1.44
  updates_to 1.44
  [[ "$(cat "${FAKE}/unit.log")" == "exit 0" ]] || fail "the guard says: $(cat "${FAKE}/unit.log")"
  pointer main 1.51
  echo "SESSION after compose up -d --no-deps redis" >"${FAKE}/kill_at"
  run update
  expect_no_path "${FAKE}/kill_at"
  wait_for_installers
  expect_serving 1.51
  expect_active_worker 1.51
  expect_no_path /opt/opencuria/update/journal.json
  expect_no_path /etc/systemd/system/opencuria-update-resume.service
}

test_guard_that_fails_tries_again() {
  install_server
  pointer main 1.44
  echo "SIGKILL switch started before" >"${FAKE}/kill_journal"
  # For a second after its first question Docker answers the guard nothing.
  replace_command docker <<EOF
if [[ "\$1" != info && ! -f "${FAKE}/kill_journal" ]] &&
  { [[ ! -f "${FAKE}/asked" ]] || ((\$(cat "${FAKE}/asked") >= \$(date +%s) - 1)); }; then
  [[ -f "${FAKE}/asked" ]] || date +%s >"${FAKE}/asked"
  echo "error during connect: EOF" >&2
  exit 1
fi
exec "${STUBS}/docker" "\$@"
EOF
  run update
  wait_for_installers
  expect_path "${FAKE}/asked"
  expect_serving 1.43
  expect_active_worker 1.43
}

test_guard_finds_the_docker_of_the_installer() {
  install_server
  pointer main 1.44
  replace_command docker <<EOF
[[ "\${DOCKER_HOST:-}" == "unix:///srv/docker \"2\" \\\$.sock" ]] ||
  { echo "Cannot connect to the Docker daemon at unix:///var/run/docker.sock." >&2; exit 1; }
exec "${STUBS}/docker" "\$@"
EOF
  echo "SIGKILL switch started before" >"${FAKE}/kill_journal"
  DOCKER_HOST='unix:///srv/docker "2" $.sock' run update
  wait_for_installers
  expect_serving 1.43
  expect_active_worker 1.43
  expect_no_path /opt/opencuria/update/environment
}

test_guard_without_systemd() {
  rmdir /run/systemd/system
  install_server
  pointer main 1.44
  echo "SIGKILL retire started after" >"${FAKE}/kill_journal"
  run update
  wait_for_installers
  expect_serving 1.44
  expect_no_path /opt/opencuria/update/journal.json
}

# Ctrl-C reaches the whole process group, also the commands that write the journal.
test_interrupt_while_the_journal_is_written() {
  local step
  for step in worker switch retire; do
    reset_host
    install_server
    pointer main 1.44
    watch_outages
    echo "GROUP-INT ${step} done before" >"${FAKE}/kill_journal"
    run update
    wait_for_installers
    expect_no_path "${FAKE}/kill_journal"
    expect_no_outage
    if [[ "${step}" == worker ]]; then
      expect_status 1
      expect_out "OpenCuria 1.43 keeps running; the update was taken back."
      expect_serving 1.43
    else
      expect_status 4
      expect_out "OpenCuria 1.44 serves; the remaining steps go on in the background"
      expect_serving 1.44
    fi
  done
}

test_docker_that_comes_back_ends_the_rollback() {
  install_server
  pointer main 1.44
  echo "DOWN --name opencuria-1-44-migrate" >"${FAKE}/kill_at"
  (
    while [[ -f "${FAKE}/docker/up" ]]; do sleep 0.02; done
    while ! grep -qsF "could not be taken back" /opt/opencuria/update/log/*.log; do sleep 0.05; done
    touch "${FAKE}/docker/up"
    fake_docker reboot
  ) &
  run update
  expect_status 1
  expect_out "could not be taken back: Docker does not answer."
  # Nobody runs the installer again.
  wait_for_installers
  expect_serving 1.43
  expect_active_worker 1.43
}

# A hiccup of Docker must not look like containers that it lost: their files would go.
test_unanswered_question_about_containers_deletes_nothing() {
  local name
  install_server
  for name in "${FAKE}/docker/containers"/*; do mkdir -p "/var/lib/docker/containers/${name##*/}"; done
  pointer main 1.44
  # The question that follows the list which is searched for lost containers.
  replace_command docker <<EOF
if [[ "\$*" == "container ls "*--no-trunc* && ! -f "${FAKE}/asked" ]]; then
  touch "${FAKE}/asked" "${FAKE}/hiccup"
elif [[ "\$1 \$2 \$4" == "container inspect {{.Id}}" && -f "${FAKE}/hiccup" ]]; then
  rm "${FAKE}/hiccup"
  echo "error during connect: EOF" >&2
  exit 1
fi
exec "${STUBS}/docker" "\$@"
EOF
  updates_to 1.44
  expect_path "${FAKE}/asked"
  expect_no_path "${FAKE}/hiccup"
  for name in opencuria_{db,redis,gateway} opencuria-1-43-{backend,execution}-1; do
    expect_path "/var/lib/docker/containers/${name}"
  done
}

test_output_that_nobody_reads_is_no_failure() {
  install_server
  pointer main 1.44
  set +e
  PATH="${INSTALLER_PATH}" TMPDIR="${INSTALL_TMP}" \
    setsid -w bash "${STARTER}" "${INSTALLER}" update </dev/null 2>/dev/null > >(head -n 1 >/dev/null)
  STATUS=$?
  set -e
  expect_status 0
  expect_serving 1.44
}

# Docker writes a container down some time after it made it: a power failure behind the
# switch may take one of the new release along, which the steps behind it do not make.
test_container_lost_after_the_switch_comes_back() {
  local case version step service
  # 1.50 brings a new gateway, whose renewal needs the API, and 1.51 a new Redis.
  for case in "1.44 switch execution" "1.44 switch backend" "1.50 switch backend" \
    "1.51 switch backend" "1.44 cleanup backend"; do
    read -r version step service <<<"${case}"
    reset_host
    install_server
    pointer main "${version}"
    echo "POWER ${step} done after" >"${FAKE}/kill_journal"
    run update
    expect_no_path "${FAKE}/kill_journal"
    start_fake_docker
    fake_docker lose "opencuria-${version/./-}-${service}-1"
    boot
    wait_for_installers
    expect_serving "${version}"
    expect_active_worker "${version}"
    expect_container "opencuria-${version/./-}-${service}-1"
    [[ "$(update_state result)" == "done" ]] || fail "${case}: last.json says $(update_state result)"
    updates_to "${version}"
  done
}

# An installation that never finished an update has no note of what worked, and its files
# from before had no .env or no gateway.
test_infrastructure_lost_in_the_first_update_comes_back() {
  local case layout service command
  for case in "fresh gateway" "fresh redis" "unversioned gateway"; do
    read -r layout service <<<"${case}"
    reset_host
    command=("${SERVER_ARGS[@]}")
    if [[ "${layout}" == unversioned ]]; then
      unversioned_server
      unversioned_proxy
      command=(update)
    fi
    echo "POWER cleanup started after" >"${FAKE}/kill_journal"
    run "${command[@]}"
    expect_no_path "${FAKE}/kill_journal"
    start_fake_docker
    fake_docker lose "opencuria_${service}"
    boot
    wait_for_installers
    expect_serving 1.43
    expect_active_worker 1.43
    expect_container "opencuria_${service}"
    [[ "$(update_state result)" == "done" ]] || fail "${case}: last.json says $(update_state result)"
    updates_to 1.43
  done
}

# Killed when the new container runs but nobody has seen yet whether it works. The next
# installer finds nothing to renew.
test_interrupted_renewal_that_does_not_work_is_undone() {
  local case version service fault image
  for case in "1.50 gateway gateway caddy:2" "1.50 gateway crash caddy:2" "1.51 redis crash redis:7"; do
    read -r version service fault image <<<"${case}"
    reset_host
    install_server
    pointer main "${version}"
    breaks "${fault}" "${image}-alpine@sha256:$(digest "${image%:*}")"
    echo "SIGKILL after compose up -d --no-deps ${service}" >"${FAKE}/kill_at"
    run update
    wait_for_installers
    expect_no_path "${FAKE}/kill_at"
    expect_serving "${version}"
    expect_active_worker "${version}"
    expect_container "opencuria_${service}"
    rm "${FAKE}/fail/${fault}"
    updates_to "${version}"
    grep -qF "$(digest "${image%:*}")" "${FAKE}/docker/containers/opencuria_${service}" ||
      fail "${case}: it was not renewed"
  done
}

# What an installer without that left behind: an update that finds it and fails repairs it.
test_rollback_brings_back_the_gateway_that_worked() {
  install_server
  sed -i -E "s/(caddy:2-alpine@sha256:)[0-9a-f]+/\1$(digest caddy)/; s/(\"hash\": \")[0-9a-f]+/\1/" \
    "${FAKE}/docker/containers/opencuria_gateway"
  breaks gateway "caddy:2-alpine@sha256:$(digest caddy)"
  [[ -z "$(fake_docker serving)" ]] || fail "the gateway of this test works"
  run update
  expect_status 1
  expect_out "Failed: OpenCuria does not answer through the gateway."
  expect_out "OpenCuria 1.43 keeps running as before."
  expect_serving 1.43
  updates_to 1.43
}

# With the host the API starts again, and that may take longer than a new gateway gets.
test_new_gateway_waits_for_an_api_that_still_starts() {
  install_server
  pointer main 1.50
  echo "POWER switch done after" >"${FAKE}/kill_journal"
  echo 3 >"${FAKE}/slow_boot"
  run update
  expect_no_path "${FAKE}/kill_journal"
  boot
  wait_for_installers
  expect_serving 1.50
  [[ "$(update_state result)" == "done" ]] || fail "last.json says $(update_state result)"
  grep -qF "$(digest caddy)" "${FAKE}/docker/containers/opencuria_gateway" || fail "the gateway was not renewed"
}

# A signal while the installer brings back what Docker lost: no other step starts, because
# from there on nothing would end it.
test_interrupt_after_a_crash_starts_no_step() {
  install_server
  pointer main 1.51
  echo "POWER retire done after" >"${FAKE}/kill_journal"
  run update
  expect_no_path "${FAKE}/kill_journal"
  start_fake_docker
  fake_docker lose opencuria-1-51-backend-1
  echo "SIGTERM up -d --no-recreate --no-deps" >"${FAKE}/kill_at"
  boot
  expect_no_path "${FAKE}/kill_at"
  expect_out "OpenCuria 1.51 serves; the remaining steps go on in the background"
  [[ "$(sed -n 's/^  "step": "\(.*\)",$/\1/p' /opt/opencuria/update/journal.json)" == retire ]] ||
    fail "another step was started"
  updates_to 1.51
}

# Whoever finishes the update does not know the options it was started with.
test_options_survive_a_crash() {
  local options
  make_push_keys
  for options in "--proxy --proxy-domain push.example.com --fcm-key ${FCM_KEY}" \
    "--preview-domain preview.opencuria.example.com"; do
    reset_host
    make_push_keys
    install_server
    echo "SIGKILL apply started after" >"${FAKE}/kill_journal"
    # shellcheck disable=SC2086 # several words
    run update ${options}
    wait_for_installers
    expect_no_path "${FAKE}/kill_journal"
    expect_settled 1.43
    if [[ "${options}" == --proxy* ]]; then
      [[ "$(env_of /opt/opencuria/.env PUSH_PROXY_URL)" == https://push.example.com ]] ||
        fail "the control plane does not send through its push proxy"
      expect_proxy_colocated
    else
      [[ "$(env_of /opt/opencuria/.env PREVIEW_DOMAIN)" == preview.opencuria.example.com ]] ||
        fail "the preview domain is lost"
    fi
  done
}
