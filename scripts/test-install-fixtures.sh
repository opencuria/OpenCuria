# Sourced by test-install.sh: fixtures (installations, workspaces, push keys)
# and assertions on the installer's exit status, output, files and calls.
# Needs FAKE, BIN, INSTALLER and INSTALLER_PATH.
# shellcheck shell=bash

OUT="" STATUS=0 FAILURES=0 CURRENT="" REPORT=""

reset_host() {
  local dir command
  # A process that a test left behind belongs to that test.
  { kill -KILL -1 || true; wait; } 2>/dev/null
  start_fake_docker
  for dir in "${SANDBOX_DIRS[@]}"; do
    [[ -f "${dir}/${MARKER}" ]] || { echo "Refusing to clean ${dir}: not a sandbox" >&2; exit 1; }
    find "${dir}" -mindepth 1 -maxdepth 1 ! -name "${MARKER}" -exec rm -rf {} +
  done
  mkdir -p /run/systemd/system /var/lib/docker "${FAKE}"/docker/{containers,volumes,networks,images} \
    "${FAKE}"/libvirt/{domains,networks} "${FAKE}"/{fail,pointers,runs,www}
  touch "${FAKE}/docker/up" "${FAKE}/libvirt/up"
  rm -f "${BIN}"/*
  for command in "${STUBS}"/*; do ln -s "${command}" "${BIN}/"; done
  printf '# libvirt network settings\n#firewall_backend = "nftables"\n' >/etc/libvirt/network.conf
  # Resources of other software must survive every update and uninstall.
  fake_docker add other_web nginx:latest "" ""
  touch "${FAKE}/docker/volumes/other_data"
  echo running >"${FAKE}/libvirt/domains/other-vm"
  echo active >"${FAKE}/libvirt/networks/default"
  pointer main 1.43
  pointer dev 1.45-dev.7
  echo 1.43 >"${FAKE}/control_plane" # the one of a host that only runs a runner
  : >"${FAKE}/calls"
}

fake_docker() { "${STUBS}/docker" "$@"; } # also the commands only tests know

pointer() { # pointer CHANNEL VERSION [STOPS] [WITHDRAWN]: the lists as JSON
  printf '{"schema": 1, "version": "%s", "stops": %s, "withdrawn": %s}\n' "$2" "${3:-[]}" \
    "${4:-[]}" >"${FAKE}/pointers/$1.json"
}

replace_command() { # replace_command NAME: the script on standard input, for this test
  rm -f "${BIN}/$1"
  { printf '#!/usr/bin/env bash\n' && cat; } >"${BIN}/$1"
  chmod +x "${BIN}/$1"
}

breaks() { # breaks WHAT [RELEASE...]: a file the stubs look at
  printf '%s\n' "${@:2}" >"${FAKE}/fail/$1"
}

# saved NAME FUNCTION: the host as FUNCTION leaves it; the second time from a copy.
saved() {
  local archive="${WORK}/saved/$1.tar" dirs=("${SANDBOX_DIRS[@]#/}")
  if [[ -f "${archive}" ]]; then
    tar -xpf "${archive}" -C / --exclude="${MARKER}"
  else
    "$2"
    [[ "${FAILURES}" -gt 0 ]] || tar -cpf "${archive}" -C / "${dirs[@]}"
  fi
  : >"${FAKE}/calls"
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

# expect_replaced: the installer of the release ran as the process that started the
# bootstrap (exec).
expect_replaced() {
  local started ran
  started="$(out_value 'bootstrap pid')" ran="$(out_value 'release pid')"
  [[ -n "${started}" && "${ran}" == "${started}" ]] ||
    fail "the installer of the release is not a replacement: ${ran:-nothing} of ${started}"
}

fail() { # printed at the end of the test: others run at the same time
  FAILURES=$((FAILURES + 1))
  REPORT+="  FAIL ${CURRENT}: $*"$'\n'"$(sed 's/^/      | /' <<<"${OUT}" | tail -n 40)"$'\n'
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
  n="$({ find "$1" -mindepth 1 -maxdepth 1 2>/dev/null || true; } | wc -l)"
  [[ "${n}" -eq "$2" ]] || fail "$1 holds ${n} entries, expected $2"
}
env_of() { sed -n "s/^$2=//p" "$1" | tail -n 1; }

expect_foreign_intact() {
  expect_path "${FAKE}/docker/containers/other_web"
  grep -rqsxF nginx:latest "${FAKE}/docker/images" || fail "the image of another program is gone"
  expect_path "${FAKE}/docker/volumes/other_data"
  expect_path "${FAKE}/libvirt/domains/other-vm"
  expect_path "${FAKE}/libvirt/networks/default"
}

# expect_serving RELEASE: exactly this release answers, the installation says so too, and
# nothing of an update is left.
expect_serving() {
  expect_settled "$1"
  [[ "$1" == unversioned ]] || expect_command "/opt/opencuria/releases/$1"
}

expect_settled() { # expect_settled RELEASE: it serves, and nothing of an update is left
  local serving active
  serving="$(fake_docker serving)"
  [[ "${serving}" == "$1" ]] || fail "${serving:-nothing} serves, expected $1"
  if [[ "$1" != unversioned ]]; then
    active="$(sed -n 's/.*"release": "\([^"]*\)".*/\1/p' /opt/opencuria/active.json)"
    [[ "${active}" == "$1" ]] || fail "active.json names ${active:-nothing}, expected $1"
  fi
  expect_no_path /opt/opencuria/update/journal.json
  expect_no_path /opt/opencuria/update/saved
  expect_no_path /opt/opencuria/update/reserve
  expect_no_path /etc/systemd/system/opencuria-update-resume.service
  expect_no_container '-(probe|migrate)$'
}

COMMAND=/usr/local/sbin/opencuria

expect_command() { # expect_command RELEASE_DIR: "opencuria" is the installer in there
  [[ "$(readlink "${COMMAND}")" == "$1/install.sh" && -x "${COMMAND}" ]] ||
    fail "the command opencuria leads to $(readlink "${COMMAND}" || echo nothing), expected $1"
}

run_command() { # run_command ARGS...: like run, with what the installation left on the host
  local installer="${INSTALLER}"
  INSTALLER="${COMMAND}"
  run "$@"
  INSTALLER="${installer}"
}

expect_container() { # expect_container NAME: exists and runs
  grep -qs '"running": true' "${FAKE}/docker/containers/$1" || fail "container $1 does not run"
}

expect_no_container() { # expect_no_container REGEX
  local found
  found="$(ls "${FAKE}/docker/containers" | grep -E -- "$1" || true)"
  [[ -z "${found}" ]] || fail "unexpected container ${found//$'\n'/ }"
}

watch_outages() { touch "${FAKE}/watch"; } # from here on something has to serve

expect_no_outage() {
  [[ ! -s "${FAKE}/outages" ]] || fail "nothing served after: $(head -n 3 "${FAKE}/outages")"
}

expect_fully_installed() {
  expect_path /opt/opencuria/.env
  expect_path /opt/opencuria/.bootstrapped
  expect_path /opt/opencuria/runner/.env
  expect_path /etc/systemd/system/opencuria-runner.service
  expect_path "${FAKE}/docker/volumes/opencuria_pgdata"
  [[ -n "$(fake_docker serving)" ]] || fail "the control plane does not serve"
  [[ "$(cat "${FAKE}/systemd/opencuria-runner" 2>/dev/null)" == active ]] ||
    fail "runner service is not active"
}

expect_uninstalled() {
  expect_no_path /opt/opencuria
  expect_no_path /var/lib/opencuria
  expect_no_path /var/lib/opencuria-runner
  expect_no_path /root/.local/share/opencuria
  expect_no_path /etc/systemd/system/opencuria-runner.service
  expect_no_path /etc/systemd/system/opencuria-update-resume.service
  expect_no_path "${COMMAND}"
  expect_count "${FAKE}/docker/containers" 1
  expect_count "${FAKE}/docker/volumes" 1
  expect_count "${FAKE}/docker/networks" 0
  expect_count "${FAKE}/libvirt/domains" 1
  expect_count "${FAKE}/libvirt/networks" 1
  if grep -rqs '^ghcr.io/opencuria/' "${FAKE}/docker/images"; then fail "OpenCuria images remain"; fi
  expect_foreign_intact
}

# A full installation with two workspaces, the way the runner leaves them.
install_full() { saved full make_full; }
make_full() {
  run full --domain opencuria.example.com --admin-email admin@example.com \
    --admin-password correct-horse -y
  [[ "${STATUS}" -eq 0 ]] || { fail "fixture: full install failed"; return 0; }
  add_workspace 1111 running
  add_workspace 2222 "shut off"
  mkdir -p /var/lib/opencuria-runner /root/.local/share/opencuria/ssh
  touch /var/lib/opencuria-runner/journal.sqlite3 /root/.local/share/opencuria/ssh/runner_key
}

# A control plane of version 1.43.
install_server() { saved server make_server; }
make_server() {
  run server --domain opencuria.example.com --admin-email admin@example.com \
    --admin-password correct-horse -y
  [[ "${STATUS}" -eq 0 ]] || fail "fixture: server install failed"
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
install_full_with_proxy() { saved full-with-proxy make_full_with_proxy; }
make_full_with_proxy() {
  make_push_keys
  run full --proxy --domain opencuria.example.com --admin-email admin@example.com \
    --admin-password correct-horse --proxy-domain push.example.com \
    --apns-key "${APNS_KEY}" --apns-team-id TEAM123456 -y
  [[ "${STATUS}" -eq 0 ]] || fail "fixture: full install with push proxy failed"
}

expect_proxy_colocated() {
  [[ "$(env_of "${PUSH_ENV}" COMPOSE_FILE)" == compose.yml:compose.colocated.yml &&
    -z "$(env_of "${PUSH_ENV}" COMPOSE_PROFILES)" &&
    "$(env_of "${PUSH_ENV}" CONTROL_PLANE_NETWORK)" == opencuria_edge ]] ||
    fail "push proxy is not set up behind the control plane's HTTPS proxy"
  [[ "$(grep -cx 'push.example.com {' /opt/opencuria/gateway/Caddyfile)" -eq 1 ]] ||
    fail "the control plane's Caddy does not serve the push proxy (once)"
  grep -q 'reverse_proxy push-proxy:8080' /opt/opencuria/gateway/Caddyfile ||
    fail "the control plane's Caddy does not forward to the push proxy"
  expect_path "${FAKE}/docker/containers/opencuria_push_proxy"
  expect_no_path "${FAKE}/docker/containers/opencuria_push_caddy"
}
