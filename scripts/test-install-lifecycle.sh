# Sourced by test-install.sh: installs, reruns, updates and uninstalls of a
# control plane, dev builds and the installer of the target version.
# shellcheck shell=bash

test_fresh_without_terminal_needs_action() {
  run
  expect_status 1
  expect_out "No terminal to ask on: pass an action"
  expect_no_path /opt/opencuria
}

test_fresh_full_install() {
  make_full
  expect_fully_installed
  expect_out "OpenCuria is ready."
  [[ "$(env_of /opt/opencuria/runner/.env RUNNER_BACKEND_URL)" == http://127.0.0.1:8000 ]] ||
    fail "runner does not use the local control plane"
  [[ "$(env_of /opt/opencuria/runner/.env RUNNER_ALLOW_INSECURE_BACKEND)" == false ]] ||
    fail "the local runner allows a plain HTTP remote control plane"
  [[ "$(env_of /opt/opencuria/.env PUBLIC_URL)" == https://opencuria.example.com ]] ||
    fail "wrong PUBLIC_URL"
  [[ "$(env_of /opt/opencuria/.env REDIS_PASSWORD)" =~ ^[A-Za-z0-9]{32}$ ]] ||
    fail "no generated Redis password"
  grep -q -- "--runner-name" "${FAKE}/bootstrap" || fail "bootstrap did not register the runner"
  [[ "$(env_of /opt/opencuria/.env PUSH_PROXY_URL)" == https://push.opencuria.dev ]] ||
    fail "push proxy URL missing from .env"
  expect_no_path /opt/opencuria/secrets
}

# The installer that checks the next release is the one of the installed release: nothing
# from a branch runs on the host any more.
test_the_command_on_the_host_updates_it() {
  install_server
  expect_command /opt/opencuria/releases/1.43
  pointer main 1.45 '["1.44"]'
  run_command update
  expect_status 0
  expect_out "Update it: sudo opencuria update"
  expect_serving 1.45
  expect_not_called "archive/"
  expect_not_called "opencuria.dev"
  run_command uninstall --yes
  expect_status 0
  expect_out "Files: /opt/opencuria"
  expect_no_path "${COMMAND}"
  expect_no_path /opt/opencuria
}

test_a_command_of_another_program_stays() {
  local text="sudo /opt/opencuria/releases/1.43/install.sh"
  echo "another program" >"${COMMAND}"
  run server --domain opencuria.example.com --admin-email admin@example.com -y
  expect_status 0
  expect_out "${COMMAND} belongs to something else and stays as it is."
  expect_out "The installer on this host: ${text}"
  expect_out "Update it: ${text} update"
  run uninstall --yes
  expect_status 0
  [[ "$(cat "${COMMAND}")" == "another program" ]] || fail "the other program is gone"
}

test_a_command_that_cannot_be_written_stops_nothing() {
  install_server
  rm "${COMMAND}"
  pointer main 1.44
  printf '%s\n' '[[ "$*" != */usr/local/sbin/* ]] || exit 1' "exec $(command -v ln) \"\$@\"" |
    replace_command ln
  run update
  expect_status 0
  expect_out "Could not create ${COMMAND}."
  expect_out "Update it: sudo /opt/opencuria/releases/1.44/install.sh update"
  rm "${BIN}/ln"
  run update
  expect_status 0
  expect_serving 1.44
}

test_update_keeps_a_chosen_push_proxy_url() {
  install_full
  sed -i 's|^PUSH_PROXY_URL=.*|PUSH_PROXY_URL=|' /opt/opencuria/.env
  run update
  expect_status 0
  [[ "$(grep -c '^PUSH_PROXY_URL=' /opt/opencuria/.env)" -eq 1 &&
    -z "$(env_of /opt/opencuria/.env PUSH_PROXY_URL)" ]] ||
    fail "update replaced a deliberately empty push proxy URL"
}

test_rerun_without_terminal_updates_and_keeps_config() {
  install_full
  local db_password token
  db_password="$(env_of /opt/opencuria/.env DB_PASSWORD)"
  token="$(env_of /opt/opencuria/runner/.env RUNNER_API_TOKEN)"
  rm -f "${FAKE}/bootstrap"
  run
  expect_status 0
  expect_out "updating it"
  expect_out "OpenCuria 1.43 is installed: apply the settings in /opt/opencuria/.env"
  expect_no_out "What should this host run?"
  [[ "$(env_of /opt/opencuria/.env DB_PASSWORD)" == "${db_password}" ]] || fail "DB password changed"
  [[ "$(env_of /opt/opencuria/runner/.env RUNNER_API_TOKEN)" == "${token}" ]] || fail "token changed"
  expect_no_path "${FAKE}/bootstrap"
  expect_path /var/lib/opencuria/disks/1111.qcow2
  expect_fully_installed
}

test_rerun_menu_offers_update_and_uninstall() {
  install_full
  run_tty '1\n\n'
  expect_status 0
  expect_out "OpenCuria is installed on this host:"
  expect_out "1) Update to version 1.43 again (applies a changed .env, repairs)"
  expect_out "2) Uninstall OpenCuria completely"
  expect_out "Workspaces     2 VMs, 1 running"
  expect_no_out "What should this host run?"
  expect_no_out "Runner token"
  expect_out "OpenCuria 1.43 is installed."
  expect_fully_installed
}

test_menu_uninstall_removes_everything() {
  install_full
  mkdir -p /opt/opencuria/secrets/push
  run_tty '2\nuninstall\n'
  expect_status 0
  expect_out 'Type "uninstall" to delete everything'
  expect_out "Workspaces: 2 VMs (1 running) and 2 networks"
  expect_out "OpenCuria has been removed from this host."
  expect_no_out "delete it under Settings > Runners" # the control plane is gone too
  expect_uninstalled
  expect_called "undefine opencuria-workspace-1111 --managed-save"
  expect_not_called ".tar.gz"
  run uninstall --yes
  expect_status 0
  expect_out "nothing to remove"
}

test_menu_uninstall_needs_exact_confirmation() {
  install_full
  run_tty '2\nyes\n'
  expect_status 1
  expect_out "Aborted; nothing was changed."
  expect_fully_installed
  expect_path "${FAKE}/libvirt/domains/opencuria-workspace-1111"
}

test_uninstall_without_terminal_needs_yes() {
  install_full
  run uninstall
  expect_status 1
  expect_out "confirm with --yes"
  expect_fully_installed
}

test_uninstall_after_manual_stops() {
  install_full
  rm -f "${FAKE}/docker/up" "${FAKE}/libvirt/up"
  echo inactive >"${FAKE}/systemd/opencuria-runner"
  sed -i 's/"running": true, "status": "running"/"running": false, "status": "exited"/' \
    "${FAKE}/docker/containers/opencuria-1-43-backend-1"
  touch "${FAKE}/manual_runner" "${FAKE}/old_virsh"
  run uninstall --yes
  expect_status 0
  expect_out "Starting Docker"
  expect_out "Starting libvirt"
  expect_called "pkill -TERM"
  expect_uninstalled
}

test_uninstall_stops_when_docker_cannot_start() {
  install_full
  rm -f "${FAKE}/docker/up"
  touch "${FAKE}/docker_broken"
  run uninstall --yes
  expect_status 1
  expect_out "Docker is not running and could not be started: Job for docker.service failed"
  expect_path /opt/opencuria/.env
  expect_path "${FAKE}/libvirt/domains/opencuria-workspace-1111"
  expect_path "${FAKE}/docker/volumes/opencuria_pgdata"
  expect_not_called "systemctl stop opencuria-runner"
}

test_uninstall_without_compose_files() {
  install_full
  rm -f /opt/opencuria/.env /opt/opencuria/compose.yml /opt/opencuria/.bootstrapped
  run uninstall --yes
  expect_status 0
  expect_uninstalled
}

test_uninstall_keeps_foreign_files_and_custom_paths() {
  install_full
  mkdir -p /opt/opencuria/runtimes /srv/opencuria-disks /srv/snapshots
  touch /srv/snapshots/keep
  {
    echo "RUNNER_QEMU_DISK_DIR=/srv/opencuria-disks"
    echo 'RUNNER_QEMU_SNAPSHOT_DIR="/srv/snapshots"'
  } >>/opt/opencuria/runner/.env
  run uninstall --yes
  expect_status 0
  expect_out "Kept /opt/opencuria: it holds other files (runtimes"
  expect_out "Kept /srv/snapshots"
  expect_path /opt/opencuria/runtimes
  expect_no_path /opt/opencuria/.env
  expect_no_path /opt/opencuria/runner
  expect_no_path /srv/opencuria-disks
  expect_path /srv/snapshots/keep
}

PIN=$'\n# Set by the OpenCuria installer: works next to Docker.\nfirewall_backend = "iptables"'
ORIGINAL_NETWORK_CONF=$'# libvirt network settings\n#firewall_backend = "nftables"'

test_uninstall_keeps_libvirt_pin_next_to_docker() {
  install_full
  printf '%s\n' "${PIN}" >>/etc/libvirt/network.conf
  run uninstall --yes
  expect_status 0
  grep -q 'firewall_backend = "iptables"' /etc/libvirt/network.conf ||
    fail "pin removed although Docker stays"
}

test_uninstall_removes_libvirt_pin_without_docker() {
  run runner --url https://cp.example.com --token abcdefghijklmnop1234 -y
  printf '%s\n' "${PIN}" >>/etc/libvirt/network.conf
  rm -f "${BIN}/docker"
  run uninstall --yes
  expect_status 0
  [[ "$(cat /etc/libvirt/network.conf)" == "${ORIGINAL_NETWORK_CONF}" ]] ||
    fail "network.conf not restored: $(cat /etc/libvirt/network.conf)"
}

test_uninstall_leftovers_only() {
  reset_host
  add_workspace 3333 running
  run
  expect_status 1
  run_tty '3\nhttps://cp.example.com\n\n'
  expect_out "Found remains of an earlier installation"
  run uninstall -y
  expect_status 0
  expect_no_path /var/lib/opencuria
  expect_count "${FAKE}/libvirt/domains" 1
}

test_update_after_manual_stops() {
  install_full
  rm -f "${FAKE}/docker/up" "${FAKE}/libvirt/up"
  echo inactive >"${FAKE}/systemd/opencuria-runner"
  rm -f "${FAKE}/systemd/opencuria-runner.enabled"
  run update
  expect_status 0
  expect_out "Starting Docker"
  expect_path "${FAKE}/docker/up"
  expect_path "${FAKE}/libvirt/up"
  expect_path "${FAKE}/systemd/opencuria-runner.enabled"
  expect_fully_installed
}

test_update_refuses_without_env_but_with_database() {
  install_full
  rm -f /opt/opencuria/.env
  run update
  expect_status 1
  expect_out "Found the control plane database (Docker volume opencuria_pgdata) but not /opt/opencuria/.env"
  expect_not_called "docker compose"
}

test_update_rejects_incomplete_env() {
  install_full
  sed -i '/^DB_PASSWORD=/d' /opt/opencuria/.env
  run update
  expect_status 1
  expect_out "/opt/opencuria/.env has no DB_PASSWORD"
}

test_update_refuses_a_control_plane_without_a_redis_password() {
  install_full
  sed -i '/^REDIS_PASSWORD=/d' /opt/opencuria/.env
  run update
  expect_status 1
  expect_out "This control plane is from before 29 November 2026 and cannot be updated"
  expect_out "uninstall it (sudo opencuria uninstall) and install fresh."
  expect_not_called "docker compose"
}

test_update_recreates_missing_database() {
  install_full
  rm -f "${FAKE}/docker/volumes/opencuria_pgdata" "${FAKE}/bootstrap"
  run update
  expect_status 0
  expect_out "a new, empty database is created"
  expect_out "Password:"
  grep -q -- "--admin-email admin@example.com" "${FAKE}/bootstrap" ||
    fail "bootstrap did not reuse the admin email"
  grep -q -- "--runner-name" "${FAKE}/bootstrap" || fail "local runner not registered again"
}

test_update_unmasks_runner() {
  install_full
  ln -sf /dev/null /etc/systemd/system/opencuria-runner.service
  run update
  expect_status 0
  [[ -f /etc/systemd/system/opencuria-runner.service &&
    ! -L /etc/systemd/system/opencuria-runner.service ]] || fail "unit is still masked"
}

test_update_recovers_interrupted_swap() {
  install_full
  mv /opt/opencuria/runner /opt/opencuria/runner.new
  run update
  expect_status 0
  expect_out "Restored /opt/opencuria/runner after an interrupted update"
  expect_path /opt/opencuria/runner/.env
  expect_no_path /opt/opencuria/runner.new
}

test_update_pull_failure_is_reported() {
  install_full
  breaks pull
  pointer main 1.44
  watch_outages
  run update
  expect_status 1
  expect_out "Could not pull ghcr.io/opencuria/backend (1.44): Error response from daemon: pull access denied"
  expect_out "OpenCuria 1.43 keeps running; the update was taken back."
  expect_serving 1.43
  expect_no_outage
}

test_dev_install_and_updates_stay_on_dev() {
  run full --dev --domain opencuria.example.com --admin-email admin@example.com \
    --admin-password correct-horse -y
  expect_status 0
  expect_called "releases/dev.json"
  expect_serving 1.45-dev.7
  [[ "$(env_of /opt/opencuria/.env OPENCURIA_TAG)" == dev ]] || fail "control plane not on dev"
  [[ "$(env_of /opt/opencuria/runner/.env OPENCURIA_TAG)" == dev ]] || fail "runner not on dev"
  : >"${FAKE}/calls"
  pointer dev 1.46-dev.1
  run update
  expect_status 0
  expect_out "OpenCuria 1.46-dev.1 is installed."
  expect_serving 1.46-dev.1
  expect_called "releases/dev.json"
  expect_not_called "releases/main.json"
  [[ "$(env_of /opt/opencuria/.env OPENCURIA_TAG)" == dev ]] || fail "update left dev"
  run_tty '1\n\n'
  expect_status 0
  expect_out "1) Update to version 1.46-dev.1 again"
}

test_runner_only_stays_on_dev() {
  echo 1.45-dev.7 >"${FAKE}/control_plane"
  run runner --url https://cp.example.com --token abcdefghijklmnop1234 -y
  expect_status 0
  [[ "$(cat /opt/opencuria/runner/VERSION)" == 1.45-dev.7 ]] || fail "the runner is $(cat /opt/opencuria/runner/VERSION)"
  : >"${FAKE}/calls"
  run update
  expect_status 0
  expect_called "releases/dev.json"
}

test_leaving_dev_needs_a_newer_release() {
  run full --dev --domain opencuria.example.com --admin-email admin@example.com \
    --admin-password correct-horse -y
  run update --version latest
  expect_status 1
  expect_out "OpenCuria 1.45-dev.7 is installed, newer than 1.43. Downgrades are not supported; nothing was changed."
  expect_serving 1.45-dev.7
  pointer main 1.45
  run update --version latest
  expect_status 0
  expect_serving 1.45
  [[ "$(env_of /opt/opencuria/.env OPENCURIA_TAG)" == latest ]] || fail "still on dev"
}

test_installer_of_target_version_does_the_work() {
  pointer dev 1.60-dev.1
  run server --dev --domain oc.example.com --admin-email admin@example.com -y
  expect_status 0
  expect_out "release installer: server --dev --domain oc.example.com --admin-email admin@example.com -y --dir /opt/opencuria --release ${INSTALL_TMP}/"
  expect_no_out "OpenCuria is ready."
  expect_no_path /opt/opencuria/.env
  # sudo-rs resumes only the process it started when a terminal read stops it.
  expect_replaced
}

test_target_installer_on_a_terminal_replaces_the_bootstrap() {
  pointer dev 1.60-dev.1
  run_tty '' server --dev --domain oc.example.com --admin-email admin@example.com
  expect_status 0
  expect_replaced
}

test_interrupt_removes_the_download() {
  echo "SIGINT pull ghcr.io" >"${FAKE}/kill_at"
  run server --domain oc.example.com --admin-email admin@example.com -y
  expect_status 1
  expect_out 'The installation failed in step "prepare": the installer was interrupted'
  expect_no_out "OpenCuria is ready."
}

test_interrupt_while_the_account_is_created_starts_no_step() {
  echo "SIGTERM manage.py bootstrap_deployment" >"${FAKE}/kill_at"
  run server --domain oc.example.com --admin-email admin@example.com -y
  expect_status 4
  expect_no_path "${FAKE}/kill_at"
  # The last step would have made the command "opencuria".
  expect_out "OpenCuria 1.43 serves; the remaining steps go on in the background, see: sudo /opt/opencuria/releases/1.43/install.sh status"
  wait_for_installers
  [[ "$(update_state result)" == incomplete ]] || fail "last.json says $(update_state result)"
  run server --domain oc.example.com --admin-email admin@example.com -y
  expect_status 0
  expect_out "OpenCuria is ready."
}

test_full_commit_sha_selects_the_short_sha_image() {
  touch "${FAKE}/unsigned"
  run server --version 0123456789abcdef0123456789abcdef01234567 --domain oc.example.com \
    --admin-email admin@example.com -y
  expect_status 0
  expect_called "archive/0123456.tar.gz"
  expect_called "docker pull ghcr.io/opencuria/backend:0123456"
}

test_unexpected_failure_is_reported() {
  install_full
  pointer main 1.44
  # shellcheck disable=SC2016
  printf '%s\n' '[[ "$*" != *releases/1.44.partial ]] || exit 7' "exec $(command -v cp) \"\$@\"" |
    replace_command cp
  run update
  expect_status 1
  expect_out 'Preparing OpenCuria 1.44 failed: "cp -a "${RELEASE_DIR}" "${dir}.partial"" exited with status 7 (release.sh line'
  expect_serving 1.43
}

test_runner_service_failure_keeps_the_new_control_plane() {
  install_full
  pointer main 1.44
  touch "${FAKE}/daemon_reload_fails"
  run update
  expect_status 4
  expect_out "OpenCuria 1.44 serves, but not everything worked: runner: Could not start opencuria-runner."
  expect_serving 1.44
  rm "${FAKE}/daemon_reload_fails"
  run update
  expect_status 0
  expect_fully_installed
}

test_update_nothing_installed() {
  run update
  expect_status 1
  expect_out "OpenCuria is not installed on this host (/opt/opencuria); nothing to update."
}
