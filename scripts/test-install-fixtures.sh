# Sourced by test-install.sh: fixtures (installations, workspaces, push keys)
# and assertions on the installer's exit status, output, files and calls.
# Needs FAKE, BIN, INSTALLER and INSTALLER_PATH.
# shellcheck shell=bash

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

run() { # run ARGS...: no terminal, in a session and process group of its own
  set +e
  OUT="$(PATH="${INSTALLER_PATH}" TMPDIR="${INSTALL_TMP}" \
    setsid -w bash "${STARTER}" "${INSTALLER}" "$@" 2>&1 </dev/null)"
  STATUS=$?
  set -e
}

run_tty() { # run_tty INPUT ARGS...: answers INPUT on a terminal
  local input="$1"
  shift
  set +e
  OUT="$(printf '%b' "${input}" | PATH="${INSTALLER_PATH}" TMPDIR="${INSTALL_TMP}" \
    script -qec "bash ${STARTER} ${INSTALLER} $*" /dev/null 2>&1)"
  STATUS=$?
  set -e
}

out_value() { sed -n "s/^$1: //p" <<<"${OUT}" | tr -d '\r' | tail -n 1; } # out_value LABEL

# expect_replaced yes|no: the archive's installer ran as the process that started
# the bootstrap (exec), or as its child.
expect_replaced() {
  local started ran
  started="$(out_value 'bootstrap pid')" ran="$(out_value 'archive pid')"
  [[ -n "${started}" && -n "${ran}" ]] || { fail "no process IDs in the output"; return 0; }
  if [[ "$1" == yes ]]; then
    [[ "${ran}" == "${started}" ]] || fail "the archive's installer ran as a child (${ran} of ${started})"
  else
    [[ "${ran}" != "${started}" ]] || fail "the archive's installer replaced the bootstrap"
  fi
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

KEYS=/root/keys
APNS_KEY="${KEYS}/AuthKey_KEYID12345.p8"
FCM_KEY="${KEYS}/firebase.json"
PUSH_ENV=/opt/opencuria/push-proxy/.env
HANDLE_KEYS=/opt/opencuria/push-proxy/secrets/handle_keys

make_push_keys() { # provider keys as Apple and Google hand them out (shape only)
  mkdir -p "${KEYS}"
  printf -- '-----BEGIN PRIVATE KEY-----\nMIGTAgEA\n-----END PRIVATE KEY-----\n' >"${APNS_KEY}"
  printf '{"client_email": "push@app.iam.gserviceaccount.com", "private_key": "-----BEGIN"}\n' \
    >"${FCM_KEY}"
}

# A full installation with the push proxy for iOS next to the control plane.
install_full_with_proxy() {
  make_push_keys
  run full --proxy --domain opencuria.example.com --admin-email admin@example.com \
    --admin-password correct-horse --proxy-domain push.example.com \
    --apns-key "${APNS_KEY}" --apns-team-id TEAM123456 -y
  [[ "${STATUS}" -eq 0 ]] || { fail "fixture: full install with push proxy failed"; return 0; }
  : >"${FAKE}/calls"
}

expect_proxy_colocated() {
  [[ "$(env_of "${PUSH_ENV}" COMPOSE_FILE)" == compose.yml:compose.colocated.yml &&
    -z "$(env_of "${PUSH_ENV}" COMPOSE_PROFILES)" &&
    "$(env_of "${PUSH_ENV}" CONTROL_PLANE_NETWORK)" == opencuria_edge ]] ||
    fail "push proxy is not set up behind the control plane's HTTPS proxy"
  [[ "$(grep -cx 'push.example.com {' /opt/opencuria/Caddyfile)" -eq 1 ]] ||
    fail "the control plane's Caddy does not serve the push proxy (once)"
  grep -q 'reverse_proxy push-proxy:8080' /opt/opencuria/Caddyfile ||
    fail "the control plane's Caddy does not forward to the push proxy"
  expect_path "${FAKE}/docker/containers/opencuria_push_proxy"
  expect_no_path "${FAKE}/docker/containers/opencuria_push_caddy"
}
