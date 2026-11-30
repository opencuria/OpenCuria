#!/usr/bin/env bash
# Exercises install.sh against stubbed Docker, libvirt, systemd, apt and curl.
# Runs in a private mount namespace with tmpfs over every host path the
# installer touches, so the host stays unchanged. Needs root:
#
#   sudo scripts/test-install.sh [TEST_NAME...]

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTALLER="${REPO_DIR}/install.sh"
SANDBOX_DIRS=(/opt /var/lib /etc/systemd/system /etc/libvirt /root /run /srv)
MARKER=".install-test-sandbox"

if [[ -z "${INSTALL_TEST_SANDBOX:-}" ]]; then
  [[ "${EUID}" -eq 0 ]] || { echo "Run as root: it needs a private mount namespace." >&2; exit 1; }
  exec env INSTALL_TEST_SANDBOX=1 unshare --mount --propagation private "${BASH}" "$0" "$@"
fi

for dir in "${SANDBOX_DIRS[@]}"; do
  mkdir -p "${dir}"
  mount -t tmpfs tmpfs "${dir}"
  touch "${dir}/${MARKER}"
done

WORK="$(mktemp -d)"
trap 'rm -rf "${WORK}"' EXIT
export FAKE="/run/fake" STUBS="${WORK}/stubs" BIN="${WORK}/bin"
mkdir -p "${STUBS}" "${BIN}"

# -- source archive ---------------------------------------------------------------

# The installer re-runs the install.sh of the archive, here the one under test.
mkdir -p "${WORK}/src/OpenCuria-main/runner/systemd"
cp "${INSTALLER}" "${REPO_DIR}/compose.yml" "${REPO_DIR}/Caddyfile" "${WORK}/src/OpenCuria-main/"
cp "${REPO_DIR}/runner/.env.example" "${REPO_DIR}/runner/requirements.txt" \
  "${WORK}/src/OpenCuria-main/runner/"
cp "${REPO_DIR}/runner/systemd/opencuria-runner.service" \
  "${WORK}/src/OpenCuria-main/runner/systemd/"
tar -czf "${WORK}/source.tar.gz" -C "${WORK}/src" OpenCuria-main
export SOURCE_TGZ="${WORK}/source.tar.gz"

# Another version whose installer only reports how it was called (FAKE/alt_source).
mkdir -p "${WORK}/alt/OpenCuria-main"
cp -r "${WORK}/src/OpenCuria-main/runner" "${REPO_DIR}/compose.yml" "${WORK}/alt/OpenCuria-main/"
cat >"${WORK}/alt/OpenCuria-main/install.sh" <<'EOF'
#!/usr/bin/env bash
printf 'archive installer: %s\n' "$*"
printf 'archive source: %s\n' "${OPENCURIA_INSTALLER_SOURCE}"
EOF
tar -czf "${WORK}/alt.tar.gz" -C "${WORK}/alt" OpenCuria-main
export ALT_SOURCE_TGZ="${WORK}/alt.tar.gz"

# shellcheck source=scripts/test-install-host.sh
source "${REPO_DIR}/scripts/test-install-host.sh"

# -- fixtures and assertions --------------------------------------------------------

OUT="" STATUS=0 FAILURES=0 CURRENT=""

reset_host() {
  local dir
  for dir in "${SANDBOX_DIRS[@]}"; do
    [[ -f "${dir}/${MARKER}" ]] || { echo "Refusing to clean ${dir}: not a sandbox" >&2; exit 1; }
    find "${dir}" -mindepth 1 -maxdepth 1 ! -name "${MARKER}" -exec rm -rf {} +
  done
  mkdir -p /run/systemd/system "${FAKE}"/docker/{containers,volumes,networks,images} \
    "${FAKE}"/libvirt/{domains,networks}
  touch "${FAKE}/docker/up" "${FAKE}/libvirt/up"
  ln -sf "${STUBS}/docker" "${BIN}/docker"
  ln -sf "${STUBS}/virsh" "${BIN}/virsh"
  printf '# libvirt network settings\n#firewall_backend = "nftables"\n' >/etc/libvirt/network.conf
  # Resources of other software must survive every uninstall.
  printf 'running\nnginx:latest\n' >"${FAKE}/docker/containers/other_web"
  echo nginx:latest >"${FAKE}/docker/images/nginx01"
  touch "${FAKE}/docker/volumes/other_data"
  echo running >"${FAKE}/libvirt/domains/other-vm"
  echo active >"${FAKE}/libvirt/networks/default"
}

add_workspace() { # add_workspace ID STATE
  echo "$2" >"${FAKE}/libvirt/domains/opencuria-workspace-$1"
  echo active >"${FAKE}/libvirt/networks/opencuria-ws-$1"
  mkdir -p /var/lib/opencuria/disks
  touch "/var/lib/opencuria/disks/$1.qcow2"
}

run() { # run ARGS...: no terminal
  set +e
  OUT="$(PATH="${BIN}:${PATH}" bash "${INSTALLER}" "$@" 2>&1 </dev/null)"
  STATUS=$?
  set -e
}

run_tty() { # run_tty INPUT ARGS...: answers INPUT on a terminal
  local input="$1"
  shift
  set +e
  OUT="$(printf '%b' "${input}" |
    PATH="${BIN}:${PATH}" script -qec "bash ${INSTALLER} $*" /dev/null 2>&1)"
  STATUS=$?
  set -e
}

fail() {
  FAILURES=$((FAILURES + 1))
  printf '  FAIL %s: %s\n' "${CURRENT}" "$*"
  printf '%s\n' "${OUT}" | sed 's/^/      | /' | tail -n 40
}

expect_status() { [[ "${STATUS}" -eq "$1" ]] || fail "exit status ${STATUS}, expected $1"; }
expect_out() { grep -qF -- "$1" <<<"${OUT}" || fail "output lacks: $1"; }
expect_no_out() { ! grep -qF -- "$1" <<<"${OUT}" || fail "output contains: $1"; }
expect_path() { [[ -e "$1" || -L "$1" ]] || fail "missing: $1"; }
expect_no_path() { [[ ! -e "$1" && ! -L "$1" ]] || fail "still present: $1"; }
expect_called() { grep -qF -- "$1" "${FAKE}/calls" || fail "not called: $1"; }
expect_not_called() { ! grep -qF -- "$1" "${FAKE}/calls" 2>/dev/null || fail "called: $1"; }
expect_count() { # expect_count DIR N
  local n
  n="$(find "$1" -mindepth 1 -maxdepth 1 | wc -l)"
  [[ "${n}" -eq "$2" ]] || fail "$1 holds ${n} entries, expected $2"
}
env_of() { sed -n "s/^$2=//p" "$1" | tail -n 1; }

expect_foreign_intact() {
  expect_path "${FAKE}/docker/containers/other_web"
  expect_path "${FAKE}/docker/images/nginx01"
  expect_path "${FAKE}/docker/volumes/other_data"
  expect_path "${FAKE}/libvirt/domains/other-vm"
  expect_path "${FAKE}/libvirt/networks/default"
}

expect_fully_installed() {
  expect_path /opt/opencuria/.env
  expect_path /opt/opencuria/.bootstrapped
  expect_path /opt/opencuria/runner/.env
  expect_path /etc/systemd/system/opencuria-runner.service
  expect_path "${FAKE}/docker/volumes/opencuria_pgdata"
  [[ "$(cat "${FAKE}/systemd/opencuria-runner" 2>/dev/null)" == active ]] ||
    fail "runner service is not active"
}

expect_uninstalled() {
  expect_no_path /opt/opencuria
  expect_no_path /var/lib/opencuria
  expect_no_path /var/lib/opencuria-runner
  expect_no_path /root/.local/share/opencuria
  expect_no_path /etc/systemd/system/opencuria-runner.service
  expect_count "${FAKE}/docker/containers" 1
  expect_count "${FAKE}/docker/volumes" 1
  expect_count "${FAKE}/docker/networks" 0
  expect_count "${FAKE}/libvirt/domains" 1
  expect_count "${FAKE}/libvirt/networks" 1
  if find "${FAKE}/docker/images" -type f -exec cat {} + | grep -q '^ghcr.io/opencuria/'; then
    fail "OpenCuria images remain"
  fi
  expect_foreign_intact
}

# A full installation with two workspaces, the way the runner leaves them.
install_full() {
  run full --domain opencuria.example.com --admin-email admin@example.com \
    --admin-password correct-horse -y
  [[ "${STATUS}" -eq 0 ]] || { fail "fixture: full install failed"; return 0; }
  add_workspace 1111 running
  add_workspace 2222 "shut off"
  mkdir -p /var/lib/opencuria-runner /root/.local/share/opencuria/ssh
  touch /var/lib/opencuria-runner/journal.sqlite3 /root/.local/share/opencuria/ssh/runner_key
  : >"${FAKE}/calls"
}

# -- tests ------------------------------------------------------------------------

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
  src="$(sed -n 's/^archive source: //p' <<<"${OUT}")"
  [[ -n "${src}" ]] || fail "archive installer got no source directory"
  expect_no_path "${src}"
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

test_runner_only_lifecycle() {
  run runner --url https://cp.example.com --token abcdefghijklmnop1234 -y
  expect_status 0
  expect_no_path /opt/opencuria/.env
  [[ "$(env_of /opt/opencuria/runner/.env RUNNER_BACKEND_URL)" == https://cp.example.com ]] ||
    fail "runner URL not written"
  # Workspace storage: QEMU may traverse, other local users cannot list or read.
  local dir
  for dir in /var/lib/opencuria /var/lib/opencuria/{images,base-images,disks,snapshots}; do
    [[ "$(stat -c %a "${dir}")" == 711 ]] || fail "${dir} is not 0711"
  done
  grep -qx 'UMask=0077' /etc/systemd/system/opencuria-runner.service ||
    fail "runner unit does not keep new files private"
  touch "${FAKE}/backend_down"
  run update
  expect_status 1
  expect_out "Cannot reach the control plane at https://cp.example.com"
  rm -f "${FAKE}/backend_down"
  run_tty '1\n\n'
  expect_status 0
  expect_no_out "Control plane URL"
  expect_out "Runner         /opt/opencuria/runner (service active, control plane https://cp.example.com)"
  run uninstall -y
  expect_status 0
  expect_out "delete it under Settings > Runners"
  expect_no_path /opt/opencuria
  expect_count "${FAKE}/docker/containers" 1
}

test_update_keeps_websocket_url() {
  run runner --url https://cp.example.com --token abcdefghijklmnop1234 -y
  sed -i 's|^RUNNER_BACKEND_URL=.*|RUNNER_BACKEND_URL=wss://cp.example.com|' \
    /opt/opencuria/runner/.env
  run update
  expect_status 0
  expect_called "https://cp.example.com/api/v1/health/"
  [[ "$(env_of /opt/opencuria/runner/.env RUNNER_BACKEND_URL)" == wss://cp.example.com ]] ||
    fail "runner URL changed"
}

test_runner_rejected_token() {
  run runner --url https://cp.example.com --token abcdefghijklmnop1234 -y
  touch "${FAKE}/runner_rejected"
  run update
  expect_status 1
  expect_out "The control plane rejected the runner token"
}

test_runner_without_token_explains() {
  install_full
  rm -rf /opt/opencuria/runner
  run update
  expect_status 1
  expect_out "This runner has no token: create one under Settings > Runners"
}

test_server_only_install_and_docker_bootstrap() {
  rm -f "${BIN}/docker"
  run server --domain 203.0.113.7 --insecure-http --admin-email admin@example.com -y
  expect_status 0
  expect_out "Installing Docker"
  expect_out "Password:"
  [[ "$(env_of /opt/opencuria/.env PUBLIC_URL)" == http://203.0.113.7 ]] || fail "wrong PUBLIC_URL"
  grep -q -- "--no-runner" "${FAKE}/bootstrap" || fail "server-only bootstrap registered a runner"
  run_tty '1\n\n'
  expect_status 0
  expect_out "Control plane  http://203.0.113.7 (7 of 7 containers running)"
  expect_no_out "Runner "
}

test_fresh_install_refuses_busy_ports() {
  touch "${FAKE}/port_busy"
  run server --domain oc.example.com --admin-email admin@example.com -y
  expect_status 1
  expect_out "Port 80 is already in use"
}

test_custom_dir_is_found_from_the_unit() {
  run full --dir /srv/oc --domain oc.example.com --admin-email admin@example.com \
    --admin-password correct-horse -y
  expect_status 0
  run uninstall -y
  expect_status 0
  expect_out "Found the installation in /srv/oc"
  expect_no_path /srv/oc
}

test_plain_http_control_plane_needs_consent() {
  run server --admin-email admin@example.com -y
  expect_status 1
  expect_out "No domain: the control plane would serve plain HTTP"
  expect_out "pass --insecure-http to accept plain HTTP"
  run server --domain 203.0.113.7 --admin-email admin@example.com -y
  expect_status 1
  expect_out "203.0.113.7 gets no HTTPS certificate"
  expect_no_path /opt/opencuria/.env
  run_tty '2\n\nno\n'
  expect_status 1
  expect_out "Use plain HTTP anyway?"
  expect_no_path /opt/opencuria/.env
  run_tty '2\n\nyes\nadmin@example.com\n\n\n'
  expect_status 0
  [[ "$(env_of /opt/opencuria/.env PUBLIC_URL)" == http://* ]] || fail "no plain HTTP URL"
}

test_insecure_http_reaches_the_target_installer() {
  touch "${FAKE}/alt_source"
  run server --domain 203.0.113.7 --insecure-http --admin-email admin@example.com -y
  expect_status 0
  expect_out "--domain 203.0.113.7 --admin-email admin@example.com --insecure-http --yes"
}

test_runner_plain_http_url_needs_consent() {
  run runner --url http://cp.example.com --token abcdefghijklmnop1234 -y
  expect_status 1
  expect_out "The runner would send its token unencrypted to http://cp.example.com"
  expect_no_path /opt/opencuria/runner/.env
  run runner --url ws://cp.example.com:8000 --token abcdefghijklmnop1234 --insecure-http -y
  expect_status 0
  [[ "$(env_of /opt/opencuria/runner/.env RUNNER_ALLOW_INSECURE_BACKEND)" == true ]] ||
    fail "the runner does not allow the accepted plain HTTP URL"
  run update
  expect_status 0
  [[ "$(env_of /opt/opencuria/runner/.env RUNNER_ALLOW_INSECURE_BACKEND)" == true ]] ||
    fail "the update dropped the accepted plain HTTP URL"
  run runner --url https://cp.example.com --token abcdefghijklmnop1234 -y
  expect_status 0
  [[ "$(env_of /opt/opencuria/runner/.env RUNNER_ALLOW_INSECURE_BACKEND)" == false ]] ||
    fail "an https:// runner still allows plain HTTP"
}

test_invalid_arguments() {
  run --dir /
  expect_status 1
  expect_out "Invalid --dir"
  run update uninstall
  expect_status 1
  expect_out "Pass only one action"
}

# -- runner ------------------------------------------------------------------------

mapfile -t TESTS < <(declare -F | awk '{print $3}' | grep '^test_')
[[ $# -eq 0 ]] || TESTS=("$@")
for test in "${TESTS[@]}"; do
  CURRENT="${test}"
  reset_host
  : >"${FAKE}/calls"
  before="${FAILURES}"
  "${test}"
  if [[ "${FAILURES}" -eq "${before}" ]]; then printf '  ok   %s\n' "${test}"; fi
done
printf '\n%s tests, %s failures\n' "${#TESTS[@]}" "${FAILURES}"
[[ "${FAILURES}" -eq 0 ]]
