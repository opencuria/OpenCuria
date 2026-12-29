# Sourced by test-install.sh: updates of the control plane, everything that can fail in
# one, and what stays afterwards. An installation is on 1.43 and updates to 1.44.
# shellcheck shell=bash

update_state() { # update_state KEY: of the last run
  sed -n "s/.*\"$1\": \"\([^\"]*\)\".*/\1/p" /opt/opencuria/update/last.json
}

expect_active_worker() {
  [[ "$(cat "${FAKE}/docker/active-worker")" == "$1" ]] ||
    fail "the worker of $(cat "${FAKE}/docker/active-worker") is active, expected $1"
}

# failing_update STEP REASON [VERSION]: an update that ends in STEP. The installed version
# serves all the time and nothing of the new one is left.
failing_update() {
  local version="${3:-1.44}" settings
  settings="$(cat /opt/opencuria/.env)"
  pointer main "${version}"
  watch_outages
  run update
  expect_status 1
  expect_out "The update failed in step \"$1\": $2"
  expect_out "OpenCuria 1.43 keeps running; the update was taken back."
  expect_out "Log: /opt/opencuria/update/log/"
  expect_serving 1.43
  expect_no_outage
  expect_active_worker 1.43
  expect_container opencuria-1-43-execution-1
  expect_container opencuria-1-43-recovery-1
  expect_no_container "^opencuria-${version//./-}-"
  expect_no_path "/opt/opencuria/releases/${version}"
  ! grep -rqF "ghcr.io/opencuria/backend@sha256:$(digest "backend ${version}")" "${FAKE}/docker/images" ||
    fail "the images of ${version} are left"
  [[ "$(cat /opt/opencuria/.env)" == "${settings}" ]] || fail ".env changed"
  [[ "$(update_state result)" == rolled-back ]] || fail "last.json says $(update_state result)"
}

# The same update again, now that nothing is in its way.
then_updates() {
  rm -f "${FAKE}"/fail/*
  run update
  expect_status 0
  expect_serving 1.44
  expect_no_outage
  expect_active_worker 1.44
}

test_update_serves_all_the_time() {
  install_server
  pointer main 1.44
  watch_outages
  run update
  expect_status 0
  expect_out "Update from OpenCuria 1.43 to 1.44"
  expect_out "OpenCuria 1.44 is installed."
  expect_serving 1.44
  expect_no_outage
  expect_active_worker 1.44
  expect_no_out "finishes its runs"
  [[ "$(cat "${FAKE}/migrations")" == 1.43$'\n'1.44 ]] || fail "the migrations did not run once"
  expect_no_path "${FAKE}/caddy_reloads"
  # The old version waits for a rollback by hand; it does not run.
  expect_path /opt/opencuria/releases/1.43
  ! grep -lq '"running": true' "${FAKE}"/docker/containers/opencuria-1-43-* 2>/dev/null ||
    fail "containers of 1.43 still run"
  [[ "$(update_state result)" == "done" ]] || fail "last.json says $(update_state result)"
  expect_count /opt/opencuria/backups 1
  [[ "$(stat -c %a /opt/opencuria/backups /opt/opencuria/backups/*.dump | tr '\n' ' ')" == "700 600 " ]] ||
    fail "others can read the backup"
}

test_updates_keep_the_previous_release_and_three_backups() {
  local version
  install_server
  for version in 1.44 1.45 1.46 1.50; do
    pointer main "${version}"
    run update
    expect_status 0
    expect_serving "${version}"
    sleep 1 # backups are named by the second
  done
  [[ "$(ls /opt/opencuria/releases | tr '\n' ' ')" == "1.46 1.50 " ]] ||
    fail "releases kept: $(ls /opt/opencuria/releases | tr '\n' ' ')"
  expect_no_container '^opencuria-1-4[345]-'
  expect_count /opt/opencuria/backups 3
  ! grep -rqF "$(digest "backend 1.45")" "${FAKE}/docker/images" || fail "images of 1.45 are left"
  grep -rqF "$(digest "backend 1.46")" "${FAKE}/docker/images" || fail "images of 1.46 are gone"
  expect_foreign_intact
}

test_failed_updates_keep_the_backup_before_the_first_one() {
  local first try
  install_server
  pointer main 1.44
  breaks crash-backend 1.44
  for try in 1 2 3 4; do
    run update
    expect_status 1
    [[ "${try}" -gt 1 ]] || first="$(ls /opt/opencuria/backups)"
    sleep 1 # backups are named by the second
  done
  expect_count /opt/opencuria/backups 3
  expect_path "/opt/opencuria/backups/${first}"
  then_updates
  expect_count /opt/opencuria/backups 3
  expect_path "/opt/opencuria/backups/${first}"
}

# -- before anything changes ----------------------------------------------------------------

test_update_needs_disk_space() {
  install_server
  echo 800 >"${FAKE}/free_mb"
  failing_update prepare "Not enough disk space in /"
  expect_out "800 MB are free, the update needs 3512 MB"
  rm "${FAKE}/free_mb"
  then_updates
}

# The installed version again makes no backup and pulls nothing.
test_settings_need_no_disk_space_for_a_backup() {
  install_server
  echo 20000 >"${FAKE}/db_mb"
  echo 15000 >"${FAKE}/free_mb"
  failing_update prepare "Not enough disk space in /"
  pointer main 1.43
  echo SMTP_HOST=mail.example.com >>/opt/opencuria/.env
  run update
  expect_status 0
  expect_serving 1.43
}

test_update_needs_memory_for_two_versions() {
  install_server
  failing_update prepare "Not enough memory" 1.53
  expect_out "the update needs 99999999 MB to run the new version beside the old one"
}

test_update_never_changes_the_postgres_major() {
  install_server
  failing_update prepare "This release ships PostgreSQL 17, but the installation runs 16." 1.52
}

test_update_finds_a_taken_port_first() {
  install_server
  # The admin moved the web app to a port that another program has.
  fake_docker add other_app nginx:latest "" "" 9090
  sed -i '/^WEBAPP_PORT=/d' /opt/opencuria/.env
  echo WEBAPP_PORT=127.0.0.1:9090 >>/opt/opencuria/.env
  failing_update prepare "Something else on this host listens on port 9090"
}

test_missing_image_keeps_the_installed_version() {
  install_server
  breaks pull
  failing_update prepare "Could not pull ghcr.io/opencuria/backend (1.44): Error response from daemon: pull access denied"
  then_updates
}

test_major_update_needs_every_runner_on_the_last_version() {
  install_server
  failing_update prepare "Could not ask the running control plane for the versions of its runners, which 2.0 requires." 2.0
  printf '{"schema": 1, "runners": [%s, %s, %s]}' \
    '{"id": "a", "name": "berlin", "version": "1.42", "online": true}' \
    '{"id": "b", "name": "new york", "version": null, "online": false}' \
    '{"id": "c", "name": "paris", "version": "1.43", "online": true}' >"${FAKE}/runner_versions"
  failing_update prepare "OpenCuria 2.0 needs every runner on 1.43 first." 2.0
  expect_out "try again: berlin (1.42), new york (unknown version). Nothing was changed."
  echo '{"schema": 1, "runners": [{"id": "c", "name": "paris", "version": "1.43", "online": false}]}' \
    >"${FAKE}/runner_versions"
  run update
  expect_status 0
  expect_serving 2.0
}

# What a new major version drops, a worker from before the last minor one still uses.
test_major_update_waits_for_the_workers_of_older_releases() {
  install_server
  echo '{"schema": 1, "runners": []}' >"${FAKE}/runner_versions"
  echo "2 stubborn" >"${FAKE}/runs/1.43"
  pointer main 2.0 '["1.46"]'
  run update
  expect_status 1
  expect_out "The worker of 1.43 is still finishing its runs; OpenCuria 2.0 waits for it"
  expect_out "OpenCuria 2.0 needs every run on 1.46 first, but the worker of 1.43 is still finishing some."
  expect_serving 1.46
  expect_container opencuria-1-43-execution-1
  [[ "$(tail -n 1 "${FAKE}/migrations")" == 1.46 ]] || fail "2.0 migrated beside the worker of 1.43"
  rm "${FAKE}/runs/1.43"
  run update
  expect_status 0
  expect_serving 2.0
  expect_active_worker 2.0
}

# -- failures before the switch -------------------------------------------------------------

test_failed_backup_ends_the_update() {
  install_server
  breaks backup
  failing_update backup "The backup of the database failed: pg_dump: error: connection to server on socket"
  expect_count /opt/opencuria/backups 0
  # Its message has several lines and a tab.
  python3 -m json.tool /opt/opencuria/update/last.json >/dev/null || fail "last.json is no JSON"
  run status
  expect_status 0
  expect_out "failed and taken back: The backup of the database failed: pg_dump:"
  then_updates
}

test_bad_migration_ends_the_update() {
  install_server
  breaks migrate 'django.db.utils.ProgrammingError: column "x" does not exist'
  failing_update migrate 'The migration of the database failed (try 1): django.db.utils.ProgrammingError: column "x" does not exist'
  expect_no_out "trying again"
  then_updates
}

test_migration_waits_for_a_locked_table() {
  local locked='canceling statement due to lock timeout'
  install_server
  pointer main 1.44
  breaks migrate "${locked}" "${locked}" 'connection to server at "db" was closed'
  watch_outages
  run update
  expect_status 0
  expect_serving 1.44
  expect_no_outage
  [[ "$(grep -c "The database is busy; trying again" <<<"${OUT}")" -eq 3 ]] || fail "not three more tries"
  expect_called "-e PGOPTIONS=-c lock_timeout=5s"
}

test_migration_gives_up_on_a_table_that_stays_locked() {
  local locked='canceling statement due to lock timeout'
  install_server
  breaks migrate "${locked}" "${locked}" "${locked}" "${locked}" "${locked}"
  failing_update migrate "The migration of the database failed (try 5): ${locked}"
  then_updates
}

test_api_that_does_not_start_ends_the_update() {
  install_server
  breaks crash-backend 1.44
  failing_update start "The new API did not become healthy (log above)."
  expect_out "log of opencuria-1-44-backend-1"
  then_updates
}

test_api_that_never_gets_healthy_ends_the_update() {
  install_server
  breaks unhealthy 1.44
  failing_update start "The new API did not become healthy (log above)."
  then_updates
}

test_api_without_its_database_ends_the_update() {
  install_server
  breaks smoke
  failing_update start "The API is up but answers a request to PostgreSQL and Redis with status 500."
  then_updates
}

test_broken_web_app_ends_the_update() {
  install_server
  breaks webapp 1.44
  failing_update start "The new web app does not answer (status 502)."
  then_updates
}

test_recovery_service_that_crashes_ends_the_update() {
  install_server
  breaks crash-recovery 1.44
  failing_update start "The new recovery service is not running (log above)."
  then_updates
}

test_docker_that_starts_no_container_ends_the_update() {
  install_server
  breaks compose-up opencuria-1-44
  failing_update start "Docker could not start backend webapp recovery of OpenCuria 1.44: compose up failed"
  then_updates
}

test_worker_that_crashes_ends_the_update() {
  install_server
  breaks crash-execution 1.44
  failing_update worker "The new worker did not take over the work (log above)."
  expect_out "log of opencuria-1-44-execution-1"
  then_updates
}

test_worker_that_never_reports_ends_the_update() {
  install_server
  breaks manage-execution_status 1.44
  failing_update worker "The new worker did not take over the work (log above)."
  then_updates
}

test_infrastructure_that_compose_rejects_ends_the_update() {
  install_server
  breaks compose-config opencuria
  failing_update start "Compose does not accept the infrastructure of OpenCuria 1.44: compose config failed"
  then_updates
}

test_invalid_gateway_configuration_ends_the_update() {
  install_server
  failing_update switch "Caddy does not accept the configuration of the gateway (see above)." 1.54
  expect_out "Error: adapting config using caddyfile"
  expect_no_path "${FAKE}/caddy_reloads"
}

test_release_that_fails_behind_the_gateway_is_taken_back() {
  install_server
  # It answers its own check, but not on the ports of this host.
  replace_command curl <<EOF
[[ "\$*" != *127.0.0.1:8080* || "\$(cat /opt/opencuria/gateway/active.release)" != 1-44 ]] || exit 7
exec "${STUBS}/curl" "\$@"
EOF
  failing_update switch "OpenCuria 1.44 does not answer through the gateway."
  rm "${BIN}/curl" && ln -s "${STUBS}/curl" "${BIN}/curl"
  then_updates
}

test_full_disk_ends_the_update() {
  local used spare
  install_server
  used="$(du -s --block-size=1024 /opt | cut -f1)"
  for spare in 8196 8208 8240 8300 8400; do # the reserve takes 8192
    mount -o "remount,size=$((used + spare))k" /opt
    pointer main 1.44
    watch_outages
    run update
    mount -o remount,size=1g /opt
    expect_status 1
    expect_out "no space left in /opt/opencuria"
    expect_out "OpenCuria 1.43 keeps running"
    expect_serving 1.43
    expect_no_outage
    expect_active_worker 1.43
    expect_no_path /opt/opencuria/releases/1.44
  done
  then_updates
}

test_old_version_that_does_not_come_back_is_reported() {
  install_server
  pointer main 1.44
  breaks unhealthy
  run update
  expect_status 1
  expect_out 'The update failed in step "start": The new API did not become healthy'
  expect_out "It was taken back, but the API, the web app or the worker of OpenCuria 1.43 does not answer. Check:"
  expect_no_path /opt/opencuria/update/journal.json
  [[ "$(update_state result)" == incomplete ]] || fail "last.json says $(update_state result)"
  rm "${FAKE}/fail/unhealthy"
  run update
  expect_status 0
  expect_serving 1.44
}

test_docker_that_dies_is_taken_back_later() {
  local again
  install_server
  pointer main 1.44
  echo "DOWN --name opencuria-1-44-migrate" >"${FAKE}/kill_at"
  run update
  expect_status 1
  expect_out "could not be taken back: Docker does not answer."
  expect_out "This goes on in the background as long as it can help, and when you run the installer again."
  run status
  expect_status 0
  grep -qE "to OpenCuria 1.44 (was interrupted in|running since .*:) step migrate" <<<"${OUT}" || fail "no word of the update"
  # However long Docker is away, also when it dies again while the update is taken back.
  for again in "container rm" ""; do
    sleep 6
    expect_path /opt/opencuria/update/journal.json
    expect_count /opt/opencuria/update/log "$([[ -n "${again}" ]] && echo 2 || echo 3)"
    [[ -z "${again}" ]] || echo "DOWN ${again}" >"${FAKE}/kill_at"
    touch "${FAKE}/docker/up"
    fake_docker reboot
    while [[ -f "${FAKE}/kill_at" ]] && pgrep -f 'install\.sh resume' >/dev/null; do sleep 0.1; done
    expect_no_path "${FAKE}/kill_at"
  done
  wait_for_installers
  expect_serving 1.43
  run status
  expect_out "failed and taken back: The migration of the database failed"
  updates_to 1.44
}

# A host that shuts down has stopped Docker for good and must not wait for the installer.
test_update_does_not_hold_up_a_reboot() {
  install_server
  pointer main 1.44
  echo stopping >"${FAKE}/system_state"
  echo "DOWN --name opencuria-1-44-migrate" >"${FAKE}/kill_at"
  (
    while ! grep -qsF "Taking back the update" /opt/opencuria/update/log/*.log; do sleep 0.05; done
    /bin/sleep 0.8
    touch "${FAKE}/docker/up"
    fake_docker reboot
  ) &
  run update
  expect_status 1
  expect_out "could not be taken back: Docker does not answer."
  wait_for_installers
  expect_serving 1.43
  expect_active_worker 1.43
}

# A host without a running Docker gets one from the installer, while the guard waits.
test_installer_starts_docker_for_an_interrupted_update() {
  install_server
  pointer main 1.44
  echo "DOWN --name opencuria-1-44-migrate" >"${FAKE}/kill_at"
  run update
  expect_status 1
  updates_to 1.44
  expect_out 'An update to OpenCuria 1.44 was interrupted in step "migrate"'
}

test_interrupted_update_is_taken_back() {
  local signal
  install_server
  for signal in SIGINT SIGTERM; do
    echo "${signal} up -d --no-deps execution" >"${FAKE}/kill_at"
    failing_update worker "the installer was interrupted"
  done
  # A closed terminal is no reason to stop.
  echo "SIGHUP up -d --no-deps execution" >"${FAKE}/kill_at"
  then_updates
}

# -- after the switch -------------------------------------------------------------------------

test_interrupt_after_the_switch_goes_on_in_the_background() {
  install_server
  pointer main 1.44
  watch_outages
  echo "SIGINT retire started after" >"${FAKE}/kill_journal"
  run update
  expect_status 4
  expect_out "OpenCuria 1.44 serves; the remaining steps go on in the background, see: sudo opencuria status"
  wait_for_installers
  expect_serving 1.44
  expect_no_outage
  [[ "$(update_state result)" == "done" ]] || fail "last.json says $(update_state result)"
}

test_failure_after_the_switch_is_reported_and_repeated() {
  install_server
  pointer main 1.51
  breaks start "redis:7-alpine@sha256:$(digest redis)"
  run update
  expect_status 4
  expect_out "OpenCuria 1.51 serves, but not everything worked: infra: redis keep the previous version; the next update tries again."
  expect_out "Run the installer again to retry."
  expect_serving 1.51
  expect_container opencuria_redis
  grep -q '"infra_pending": true' /opt/opencuria/active.json || fail "the renewal is not pending"
  run status
  expect_out "Pending        newer PostgreSQL or Redis"
  rm "${FAKE}/fail/start"
  run update
  expect_status 0
  grep -q '"infra_pending": false' /opt/opencuria/active.json || fail "the renewal is still pending"
  grep -qF "$(digest redis)" "${FAKE}/docker/containers/opencuria_redis" || fail "redis was not renewed"
  expect_serving 1.51
}

test_lost_containers_stop_the_update_before_it_starts() {
  local lost
  install_server
  pointer main 1.44
  # A power failure while Docker renewed containers, outside of an update.
  for lost in lost-1 lost-2; do
    echo "{\"name\": \"${lost}\", \"image\": \"redis\", \"project\": \"opencuria\", \"service\": \"redis\"}" |
      install -D -m 600 /dev/stdin "${FAKE}/docker/lost/${lost}"
    mkdir -p "/var/lib/docker/containers/${lost}"
  done
  for _ in 1 2; do
    run update
    expect_status 1
    expect_out "Docker lists containers that it lost in a crash, and Compose fails next to them."
    expect_out "Nothing was changed."
    expect_serving 1.43
    expect_not_called "compose[opencuria-1-44]"
  done
  "${BIN}/systemctl" restart docker
  run update
  expect_status 0
  expect_serving 1.44
}

expect_new_redis() {
  expect_status 0
  grep -qF "$(digest redis)" "${FAKE}/docker/containers/opencuria_redis" || fail "redis was not renewed"
  grep -q '"infra_pending": false' /opt/opencuria/active.json || fail "the renewal is still pending"
  expect_no_path "${FAKE}/docker/paused"
  expect_serving 1.51
  expect_active_worker 1.51
}

expect_old_redis() { # the runs go on, and the next update tries again
  expect_status 0
  expect_out "Runs are active: redis stay on their version until the next update"
  expect_not_called "compose[opencuria-1-51] stop"
  expect_no_path "${FAKE}/docker/paused"
  expect_no_path /opt/opencuria/update/paused
  grep -q '"infra_pending": true' /opt/opencuria/active.json || fail "the renewal is not pending"
  expect_serving 1.51
}

test_new_redis_waits_for_active_runs() {
  install_server
  pointer main 1.51
  echo "2 stubborn" >"${FAKE}/runs/1.51"
  run update
  expect_old_redis
  echo 2 >"${FAKE}/runs/1.51" # these reach a point to pause at
  run update
  expect_new_redis
}

test_new_redis_moves_the_runs_of_the_old_worker_first() {
  local down up
  install_server
  pointer main 1.51
  echo 2 >"${FAKE}/runs/1.43"
  run update
  expect_new_redis
  grep -q '"running": false' "${FAKE}/docker/containers/opencuria-1-43-execution-1" ||
    fail "the old worker did not end"
  # The gateway holds requests only for a minute: nothing else happens without the API.
  down="$(grep -nF 'compose[opencuria-1-51] stop' "${FAKE}/calls" | cut -d ' ' -f 2- | tr '\n' ';')"
  up="$(sed -n '/\[opencuria-1-51\] stop backend/,$p' "${FAKE}/calls" | grep -oE '\[opencuria-1-51\] up .*' | tr '\n' ';')"
  [[ "${down}" == "stop recovery execution;stop backend;" ]] || fail "stopped: ${down}"
  [[ "${up}" == "[opencuria-1-51] up -d --no-deps backend;[opencuria-1-51] up -d --no-deps recovery execution;" ]] ||
    fail "started: ${up}"
}

test_new_redis_never_ends_the_runs_of_the_old_worker() {
  local worker="${FAKE}/docker/containers/opencuria-1-43-execution-1"
  install_server
  pointer main 1.51
  echo "2 stubborn" >"${FAKE}/runs/1.43"
  run update
  expect_old_redis
  grep -q '"running": true' "${worker}" || fail "the old worker was ended"
  # Its runs have moved, but it still has something to do.
  rm "${FAKE}/runs/1.43"
  breaks drain
  run update
  expect_old_redis
  grep -q '"running": true' "${worker}" || fail "the old worker was ended"
  rm "${FAKE}/fail/drain"
  run update
  expect_new_redis
}

test_new_gateway_image_is_taken_over() {
  install_server
  pointer main 1.50
  run update
  expect_status 0
  expect_serving 1.50
  grep -qF "$(digest caddy)" "${FAKE}/docker/containers/opencuria_gateway" || fail "the gateway was not renewed"
}

test_gateway_that_does_not_serve_comes_back() {
  install_server
  pointer main 1.50
  breaks gateway "caddy:2-alpine@sha256:$(digest caddy)"
  run update
  expect_status 4
  expect_out "The new gateway does not serve; the previous one comes back."
  expect_out "infra: The gateway of this release does not start on this host; the previous one keeps running."
  expect_serving 1.50
}

test_old_worker_finishes_its_runs() {
  local worker="${FAKE}/docker/containers/opencuria-1-43-execution-1"
  install_server
  pointer main 1.44
  echo 3 >"${FAKE}/runs/1.43"
  watch_outages
  run update
  expect_status 0
  expect_out "The worker of 1.43 finishes its runs and then ends"
  expect_serving 1.44
  expect_active_worker 1.44
  grep -q '"running": true.*"restart": "no"' "${worker}" || fail "the old worker does not finish its runs"
  run status
  expect_out "Serving        OpenCuria 1.44: 4 running containers, worker active, 0 active runs"
  expect_out "Finishing      OpenCuria 1.43: 1 running container, worker draining, 3 active runs"
  # The next update does not wait for it either.
  pointer main 1.45
  run update
  expect_status 0
  expect_serving 1.45
  expect_no_outage
  expect_path /opt/opencuria/releases/1.43
  grep -q '"running": true' "${worker}" || fail "the second update ended the old worker"
  rm "${FAKE}/runs/1.43"
  pointer main 1.46
  run update
  expect_status 0
  expect_no_path "${worker}"
  expect_no_path /opt/opencuria/releases/1.43
}

# -- the installed version again ------------------------------------------------------------

test_update_without_a_new_version_applies_env() {
  install_server
  echo SMTP_HOST=mail.example.com >>/opt/opencuria/.env
  echo 2 >"${FAKE}/runs/1.43"
  : >"${FAKE}/calls"
  run update
  expect_status 0
  expect_out "Applying the settings of OpenCuria 1.43"
  expect_serving 1.43
  expect_called "run -d --no-deps --name opencuria-1-43-probe backend"
  expect_called "manage.py execution_pause"
  expect_called "manage.py execution_resume"
  expect_count /opt/opencuria/backups 0
  # Without a change nothing is touched.
  : >"${FAKE}/calls"
  watch_outages
  run update
  expect_status 0
  expect_no_outage
  expect_not_called "opencuria-1-43-probe backend"
  expect_not_called "execution_pause"
  # Runs that do not pause keep the worker as it is.
  echo SMTP_PORT=2525 >>/opt/opencuria/.env
  echo "1 stubborn" >"${FAKE}/runs/1.43"
  rm "${FAKE}/watch"
  run update
  expect_status 0
  expect_out "Runs are active: the worker keeps its settings until you run the update again"
  expect_no_path "${FAKE}/docker/paused"
}

test_broken_env_does_not_reach_the_running_version() {
  install_server
  echo SMTP_HOST=broken.example >>/opt/opencuria/.env
  watch_outages
  run update
  expect_status 1
  expect_out "Failed: The API does not start with the settings in /opt/opencuria/.env (log above); it keeps running with the previous ones."
  expect_out "OpenCuria 1.43 keeps running as before."
  expect_serving 1.43
  expect_no_outage
  expect_active_worker 1.43
  # The new version does not start with them either.
  pointer main 1.44
  run update
  expect_status 1
  expect_out "The new API did not become healthy"
  expect_serving 1.43
  expect_no_outage
}

test_update_repairs_what_is_missing() {
  install_server
  fake_docker container rm -f opencuria-1-43-webapp-1 opencuria_gateway
  fake_docker container stop opencuria-1-43-execution-1 opencuria_db
  run update
  expect_status 0
  expect_serving 1.43
  expect_container opencuria-1-43-execution-1
}

# -- one at a time, and what a person sees ------------------------------------------------------

test_second_installer_is_refused() {
  local first
  install_server
  pointer main 1.44
  echo "SIGSTOP pull ghcr.io/opencuria/webapp" >"${FAKE}/kill_at"
  (run update; [[ "${STATUS}" -eq 0 ]] || { echo "${OUT}"; exit 1; }) &
  first=$!
  while [[ -f "${FAKE}/kill_at" ]]; do sleep 0.1; done
  : >"${FAKE}/calls"
  run update
  expect_status 75
  expect_out "Another installer is running on this host: update since 20"
  expect_out "Nothing was changed."
  run uninstall -y
  expect_status 75
  run status
  expect_status 0
  expect_out "Update         to OpenCuria 1.44 running since 20"
  expect_not_called "docker pull"
  kill -CONT "$(cut -d' ' -f1 /opt/opencuria/update/lock)"
  wait "${first}" || fail "the first installer failed"
  expect_serving 1.44
}

test_second_installer_waits_for_the_name_of_the_first() {
  local first
  install_server
  # The first has only just taken the lock: the file still names the one before it.
  echo "999999 update 2026-01-01T00:00:00Z" >/opt/opencuria/update/lock
  (
    exec 9>>/opt/opencuria/update/lock
    flock 9
    : >"${FAKE}/locked"
    sleep 0.2
    echo "${BASHPID} update 2026-01-02T00:00:00Z" >/opt/opencuria/update/lock
    exec sleep 1000
  ) &
  first=$!
  while [[ ! -f "${FAKE}/locked" ]]; do sleep 0.1; done
  run update
  kill "${first}"
  expect_status 75
  expect_out "Another installer is running on this host: update since 2026-01-02T00:00:00Z"
}

test_status_shows_versions_and_backups() {
  install_server
  run status
  expect_status 0
  expect_out "Version        OpenCuria 1.43, channel latest, since 20"
  expect_no_out "Backups"
  pointer main 1.44
  run update
  : >"${FAKE}/calls"
  run status
  expect_status 0
  expect_out "Version        OpenCuria 1.44, channel latest, since 20"
  expect_out "Before         OpenCuria 1.43"
  expect_out "Last run       to OpenCuria 1.44 at 20"
  expect_out "Serving        OpenCuria 1.44: 4 running containers, worker active, 0 active runs"
  expect_out "Backups        of the database before each update"
  expect_out "pg_restore -U opencuria -d opencuria --exit-on-error"
  expect_not_called "curl"
  expect_not_called "compose["
  breaks unhealthy 1.45
  pointer main 1.45
  run update
  run status
  expect_out "Last run       to OpenCuria 1.45 at 20"
  expect_out "failed and taken back: The new API did not become healthy"
}

test_logs_are_kept_for_twenty_runs() {
  local i
  install_server
  for i in {10..45}; do touch "/opt/opencuria/update/log/20250101-0000${i}-update.log"; done
  run update
  expect_status 0
  expect_count /opt/opencuria/update/log 20
  [[ "$(stat -c %a /opt/opencuria/update/log)" == 700 ]] || fail "others can read the logs"
}
