# Sourced by test-install.sh: runner-only and server-only hosts, busy ports,
# custom directories, plain HTTP consent and invalid arguments.
# shellcheck shell=bash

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
  breaks backend
  run update
  expect_status 1
  expect_out "Cannot reach the control plane at https://cp.example.com"
  rm "${FAKE}/fail/backend"
  run_tty '1\n\n'
  expect_status 0
  expect_command /opt/opencuria/releases/1.43
  expect_no_out "Control plane URL"
  expect_out "Runner         /opt/opencuria/runner (service active, control plane https://cp.example.com)"
  run uninstall -y
  expect_status 0
  expect_out "delete it under Settings > Runners"
  expect_no_path "${COMMAND}"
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

test_runner_without_token_explains() {
  install_full
  rm -rf /opt/opencuria/{runner,runners}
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
  local port
  for port in 80 443; do
    echo "${port}" >"${FAKE}/port_busy"
    run server --domain oc.example.com --admin-email admin@example.com -y
    expect_status 1
    expect_out "Port ${port} is already in use"
  done
}

test_plain_http_leaves_port_443_to_others() {
  echo 443 >"${FAKE}/port_busy"
  run server --domain 203.0.113.7 --insecure-http --admin-email admin@example.com -y
  expect_status 0
  [[ "$(env_of /opt/opencuria/.env COMPOSE_FILE)" == compose.yml:compose.public.yml &&
    "$(fake_docker container port opencuria_gateway)" != *443* ]] || fail "the gateway holds port 443"
  run update
  expect_status 0
  # HTTPS comes with an address that has it, once the port is free.
  sed -i 's|^PUBLIC_URL=.*|PUBLIC_URL=https://oc.example.com|' /opt/opencuria/.env
  run update
  expect_status 1
  expect_out "Something else on this host listens on port 443, which the control plane needs."
  rm "${FAKE}/port_busy"
  run update
  expect_status 0
  [[ "$(env_of /opt/opencuria/.env COMPOSE_FILE)" == compose.yml:compose.public.yml:compose.https.yml &&
    "$(fake_docker container port opencuria_gateway)" == *443* ]] || fail "the gateway serves no HTTPS"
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
  run_tty '2\n\nyes\nadmin@example.com\n\n\n\n'
  expect_status 0
  [[ "$(env_of /opt/opencuria/.env PUBLIC_URL)" == http://* ]] || fail "no plain HTTP URL"
}

test_insecure_http_reaches_the_target_installer() {
  pointer main 1.60
  run server --domain 203.0.113.7 --insecure-http --admin-email admin@example.com -y
  expect_status 0
  expect_out "server --domain 203.0.113.7 --insecure-http --admin-email admin@example.com -y"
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
