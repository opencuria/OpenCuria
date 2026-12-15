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
  install_full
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
  expect_out "OpenCuria is up to date (latest)."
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
  expect_out "1) Update to the latest version"
  expect_out "2) Uninstall OpenCuria completely"
  expect_out "Workspaces     2 VMs, 1 running"
  expect_no_out "What should this host run?"
  expect_no_out "Runner token"
  expect_out "OpenCuria is up to date"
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
  sed -i '1s/.*/exited/' "${FAKE}/docker/containers/opencuria_backend"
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

test_update_refuses_pre_1_0_control_plane() {
  install_full
  sed -i '/^REDIS_PASSWORD=/d' /opt/opencuria/.env
  run update
  expect_status 1
  expect_out "This control plane predates OpenCuria 1.0 and cannot be updated"
  expect_out "-s -- uninstall) and install fresh."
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
  touch "${FAKE}/pull_fails"
  run update
  expect_status 1
  expect_out "Could not pull the OpenCuria images (latest)"
}

test_dev_install_and_updates_stay_on_dev() {
  run full --dev --domain opencuria.example.com --admin-email admin@example.com \
    --admin-password correct-horse -y
  expect_status 0
  expect_called "archive/dev.tar.gz"
  [[ "$(env_of /opt/opencuria/.env OPENCURIA_TAG)" == dev ]] || fail "control plane not on dev"
  [[ "$(env_of /opt/opencuria/runner/.env OPENCURIA_TAG)" == dev ]] || fail "runner not on dev"
  : >"${FAKE}/calls"
  run update
  expect_status 0
  expect_out "OpenCuria is up to date (dev)."
  expect_called "archive/dev.tar.gz"
  expect_not_called "archive/main.tar.gz"
  [[ "$(env_of /opt/opencuria/.env OPENCURIA_TAG)" == dev ]] || fail "update left dev"
  run_tty '1\n\n'
  expect_status 0
  expect_out "1) Update to the latest dev build"
  expect_no_out "Leaving dev"
}

test_runner_only_stays_on_dev() {
  run runner --dev --url https://cp.example.com --token abcdefghijklmnop1234 -y
  expect_status 0
  : >"${FAKE}/calls"
  run update
  expect_status 0
  expect_called "archive/dev.tar.gz"
}

test_leaving_dev_warns() {
  run full --dev --domain opencuria.example.com --admin-email admin@example.com \
    --admin-password correct-horse -y
  run update --version latest
  expect_status 0
  expect_out "Leaving dev for latest"
  expect_called "archive/main.tar.gz"
  [[ "$(env_of /opt/opencuria/.env OPENCURIA_TAG)" == latest ]] || fail "still on dev"
}

test_installer_of_target_version_does_the_work() {
  touch "${FAKE}/alt_source"
  run server --dev --domain oc.example.com --admin-email admin@example.com -y
  expect_status 0
  expect_out "archive installer: server --dir /opt/opencuria --version dev --domain oc.example.com --admin-email admin@example.com --yes"
  expect_no_out "OpenCuria is ready."
  expect_no_path /opt/opencuria/.env
  local src
  src="$(out_value 'archive source')"
  [[ -n "${src}" ]] || fail "archive installer got no source directory"
  expect_no_path "${src}"
  # sudo-rs resumes only the process it started when a terminal read stops it.
  expect_replaced yes
}

test_target_installer_on_a_terminal_replaces_the_bootstrap() {
  touch "${FAKE}/alt_source"
  run_tty '' server --dev --domain oc.example.com --admin-email admin@example.com
  expect_status 0
  expect_replaced yes
  expect_no_path "$(out_value 'archive source')"
  expect_no_out "cannot remove its download"
}

test_older_target_installer_without_terminal_runs_as_child() {
  touch "${FAKE}/old_source"
  run server --dev --domain oc.example.com --admin-email admin@example.com -y
  expect_status 0
  expect_out "archive installer: server --dir /opt/opencuria --version dev"
  expect_replaced no
  expect_no_path "$(out_value 'archive source')"
}

test_older_target_installer_on_a_terminal_keeps_its_download() {
  touch "${FAKE}/old_source"
  run_tty '' server --dev --domain oc.example.com --admin-email admin@example.com
  expect_status 0
  expect_replaced yes
  local src
  src="$(out_value 'archive source')"
  expect_out "The installer of dev cannot remove its download; delete ${src} when it is done."
  expect_path "${src}"
  rm -rf "${src}"
}

test_interrupt_removes_the_download() {
  touch "${FAKE}/pull_interrupted"
  run server --domain oc.example.com --admin-email admin@example.com -y
  expect_status 1
  expect_out "Interrupted during: Pulling images."
  expect_no_out "OpenCuria is ready."
}

test_full_commit_sha_selects_the_short_sha_image() {
  touch "${FAKE}/alt_source"
  run server --version 0123456789abcdef0123456789abcdef01234567 --domain oc.example.com \
    --admin-email admin@example.com -y
  expect_status 0
  expect_called "archive/0123456.tar.gz"
  expect_out "archive installer: server --dir /opt/opencuria --version 0123456 "
}

test_unexpected_failure_is_reported() {
  install_full
  touch "${FAKE}/daemon_reload_fails"
  run update
  expect_status 1
  expect_out 'Installing the runner in /opt/opencuria/runner failed: "systemctl daemon-reload" exited with status 1'
  expect_out "run the installer again"
}

test_update_nothing_installed() {
  run update
  expect_status 1
  expect_out "OpenCuria is not installed on this host (/opt/opencuria); nothing to update."
}
